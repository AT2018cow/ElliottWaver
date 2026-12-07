"""Approved forecast-model loading and brief inference."""

from __future__ import annotations

import fcntl
import json
import math
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np

from elliottwaver.data.scoped_forecast_calendar import (
    SCOPED_FORECAST_PHASES,
    forecast_phases,
    forecast_session_window,
    forecast_signal_phase,
)
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.calibration import predict
from elliottwaver.evaluation.events import EVENT_SPECS
from elliottwaver.evaluation.features import (
    CLASSICAL_FEATURE_VERSION,
    FEATURE_VERSION,
    INTRADAY_FEATURE_VERSIONS,
    SUPPORTED_FEATURE_VERSIONS,
    candidate_features,
    decision_features,
    event_feature_order,
    feature_vector,
    feature_version_matches_engine,
    intraday_outlook_features,
    is_classical_engine,
    needs_index_holdout,
    outlook_features,
)
from elliottwaver.schemas.brief import BriefForecast, ForecastMarketEvidence
from elliottwaver.schemas.outlook import BriefOutlook
from elliottwaver.util import atomic_write, digest

CLOSE_EVENTS = {key for key, spec in EVENT_SPECS.items() if spec.scope == "SYMBOL"}
CANDIDATE_EVENTS = {key for key, spec in EVENT_SPECS.items() if spec.scope == "CARD"}


def event_horizon(event_id: str) -> int:
    return EVENT_SPECS[event_id].horizon


def _horizon_unit(event_id: str) -> str:
    return EVENT_SPECS[event_id].unit


def _finite(values) -> bool:
    try:
        return all(type(value) in (int, float) and math.isfinite(value) for value in values)
    except OverflowError:
        return False


def _validate_bins(support, classes, event_id, *, release=None) -> None:
    if not isinstance(support, dict) or set(support) != set(classes):
        raise ValueError(f"MODEL_INVALID: support_bins class mismatch for {event_id}")
    for class_name, bins in support.items():
        if not isinstance(bins, list):
            raise ValueError(f"MODEL_INVALID: support_bins for {class_name} must be a list")
        if release and not bins:
            raise ValueError(f"MODEL_INVALID: empty support for {event_id}")
        for item in bins:
            if not isinstance(item, dict) or not (
                0.0 <= float(item["low"]) < float(item["high"]) <= 1.0
            ):
                raise ValueError(f"MODEL_INVALID: invalid support bin for {event_id}")
            if release:
                ci = item.get("calibration_gap_ci")
                if (
                    item.get("count", 0) < release["min_bin_count"]
                    or item.get("dates", 0) < release["min_bin_dates"]
                    or item.get("occupied_blocks", 0) < 2
                    or not isinstance(ci, list)
                    or len(ci) != 2
                    or not -release["reliability_tolerance"]
                    <= ci[0]
                    <= ci[1]
                    <= release["reliability_tolerance"]
                ):
                    raise ValueError(f"MODEL_INVALID: unverified support bin for {event_id}")


def _validate_improvement(entry, event_id, release):
    if entry.get("reasons") != []:
        raise ValueError(f"MODEL_INVALID: APPROVED model has gate reasons for {event_id}")
    improvement = entry.get("improvement")
    if not isinstance(improvement, dict):
        raise ValueError(f"MODEL_INVALID: missing gate improvement for {event_id}")
    for baseline_name in ("frequency", "momentum", "price"):
        baseline = improvement.get(baseline_name)
        if not isinstance(baseline, dict):
            raise ValueError(f"MODEL_INVALID: missing {baseline_name} baseline for {event_id}")
        for key in ("brier_ci", "log_loss_ci"):
            interval = baseline.get(key)
            if (
                not isinstance(interval, list)
                or len(interval) != 2
                or not _finite(interval)
                or not 0 < interval[0] <= interval[1]
            ):
                raise ValueError(
                    f"MODEL_INVALID: {baseline_name} {key} does not clear zero for {event_id}"
                )
    coverage = entry.get("supported_coverage", 0)
    if (
        not _finite([coverage])
        or not float(release.get("min_supported_coverage", 0)) <= coverage <= 1
    ):
        raise ValueError(f"MODEL_INVALID: supported coverage below gate for {event_id}")


def _validate_phase_holdout(entry, event_id, classes, scope, release):
    data = entry.get("phase_holdout")
    phases = set(forecast_phases(scope["session_profile"], EVENT_SPECS[event_id].timeframe))
    if not isinstance(data, dict) or set(data) != set(scope["symbols"]):
        raise ValueError(f"MODEL_INVALID: incomplete symbol/phase holdout for {event_id}")
    eligible = False
    total_rows = 0
    counted_symbols = set()
    for symbol, entries in data.items():
        if not isinstance(entries, dict) or set(entries) != phases:
            raise ValueError(f"MODEL_INVALID: incomplete phase holdout for {symbol}/{event_id}")
        for phase, evidence in entries.items():
            subject = f"{event_id} ({symbol}/{phase})"
            if (
                not isinstance(evidence, dict)
                or type(evidence.get("eligible")) is not bool
                or type(evidence.get("test_dates")) is not int
                or type(evidence.get("test_rows")) is not int
                or not 0 <= evidence["test_dates"] <= evidence["test_rows"] <= entry["test_rows"]
                or evidence["test_dates"] > entry["test_dates"]
            ):
                raise ValueError(f"MODEL_INVALID: invalid phase evidence for {subject}")
            if evidence["test_rows"]:
                total_rows += evidence["test_rows"]
                counted_symbols.add(symbol)
            if not evidence["eligible"]:
                continue
            if (
                evidence["test_rows"] < release["min_test_rows"]
                or evidence["test_dates"] < release["min_test_dates"]
            ):
                raise ValueError(f"MODEL_INVALID: phase sample below gate for {subject}")
            _validate_bins(evidence.get("support_bins"), classes, subject, release=release)
            if any(
                sum(item["count"] for item in bins) > evidence["test_rows"]
                or any(item["dates"] > evidence["test_dates"] for item in bins)
                for bins in evidence["support_bins"].values()
            ):
                raise ValueError(f"MODEL_INVALID: bin counts exceed phase evidence for {subject}")
            _validate_improvement(evidence, subject, release)
            eligible = True
    if total_rows != entry["test_rows"] or len(counted_symbols) != entry["test_symbols"]:
        raise ValueError(
            f"MODEL_INVALID: scoped and pooled holdout denominators differ for {event_id}"
        )
    if not eligible:
        raise ValueError(f"MODEL_INVALID: no eligible symbol/phase holdout for {event_id}")


def validate_model(model: dict, *, operational: bool = False) -> dict:
    _model_expiry(model)
    label_available_at = _last_holdout_receipt(model)
    version = str(model.get("feature_version", FEATURE_VERSION))
    classical = version == CLASSICAL_FEATURE_VERSION
    if not feature_version_matches_engine(version, model.get("engine_version")):
        raise ValueError("MODEL_INVALID: feature version does not match the engine")
    models = model.get("models")
    if not isinstance(models, dict) or not models:
        raise ValueError("MODEL_INVALID: models must be a non-empty mapping")
    symbols = (model.get("scope") or {}).get("symbols")
    if symbols is not None and (
        not isinstance(symbols, list)
        or not symbols
        or not all(isinstance(symbol, str) and symbol for symbol in symbols)
        or len(set(symbols)) != len(symbols)
    ):
        raise ValueError("MODEL_INVALID: invalid scoped symbols")
    scope = model.get("scope") or {}
    profile = scope.get("session_profile")
    instrument_ids = scope.get("instrument_ids")
    delay = scope.get("nominal_delay_minutes")
    if profile is not None and (
        profile not in SCOPED_FORECAST_PHASES
        or not isinstance(instrument_ids, dict)
        or not symbols
        or set(symbols) != set(instrument_ids)
        or any(not isinstance(value, str) or not value for value in instrument_ids.values())
        or type(delay) is not int
        or not 0 <= delay <= 120
        or scope.get("markets") != ["US"]
        or scope.get("asset_types") != (["INDEX"] if profile == "cboe-vix-spot-v6" else ["EQUITY"])
        or (profile == "cboe-vix-spot-v6" and symbols != ["VIX"])
    ):
        raise ValueError("MODEL_INVALID: incomplete US session-profile scope")
    new_outlook_events = {
        event_id for event_id in models if event_id in EVENT_SPECS and EVENT_SPECS[event_id].outlook
    }
    new_close_event = "CLOSE_BAND_2W_V1" in models
    if new_outlook_events or new_close_event:
        if len(models) != 1:
            raise ValueError("MODEL_INVALID: a new outlook model must contain exactly one event")
        if scope.get("outlook_version") not in {"1.0", "1.1"}:
            raise ValueError("MODEL_INVALID: new outlook model requires outlook_version 1.0/1.1")
        if new_close_event:
            if scope.get("outlook_slot") != "SYMBOL":
                raise ValueError("MODEL_INVALID: close event requires outlook_slot SYMBOL")
        elif scope.get("outlook_slot") not in {"PRIMARY", "ALTERNATE_1", "ALTERNATE_2"}:
            raise ValueError("MODEL_INVALID: new outlook model requires a card outlook_slot")
    release = model.get("release")
    if operational and model.get("operational_allowed") is False:
        raise ValueError("MODEL_INVALID: retrospective score is not operational")
    if operational and any(
        entry.get("status") == "APPROVED" for entry in models.values() if isinstance(entry, dict)
    ):
        scope = model.get("scope") or {}
        if (
            model.get("feature_version") not in SUPPORTED_FEATURE_VERSIONS
            or model.get("schema_version") != "1.2"
            or not release
            or not all(
                model.get(key)
                for key in (
                    "splits",
                    "engine_version",
                    "config_hash",
                    "protocol_sha256",
                    "decisions_sha256",
                    "events_sha256",
                )
            )
            or not all(
                isinstance(scope.get(key), list) and len(scope[key]) == 1
                for key in ("markets", "asset_types", "timeframes", "feed", "adjustment")
            )
        ):
            raise ValueError(
                "MODEL_INVALID: missing current release evidence or single-cohort scope"
            )
        if new_outlook_events or new_close_event or classical or profile is not None:
            source = model.get("holdout_source_sha256")
            evidence = model.get("forward_evidence") or {}
            if (
                not isinstance(scope.get("symbols"), list)
                or not scope["symbols"]
                or not model.get("frozen_candidate_id")
                or not isinstance(source, str)
                or len(source) != 64
                or any(character not in "0123456789abcdef" for character in source)
                or model.get("data_status") != "SEALED_FORWARD_HOLDOUT"
                or model.get("study_mode") != "DECISION_TIME"
                or model.get("operational_allowed") is not True
                or not isinstance(evidence, dict)
                or not all(
                    isinstance(evidence.get(key), str)
                    and len(evidence[key]) == 64
                    and all(character in "0123456789abcdef" for character in evidence[key])
                    for key in ("seal_id", "receipt_sha256")
                )
                or not isinstance(evidence.get("receipt_count"), int)
                or evidence["receipt_count"] <= 0
            ):
                raise ValueError("MODEL_INVALID: new outlook model lacks frozen holdout provenance")
            try:
                frozen_at = _parse_time(model["frozen_at"])
                sealed_at = _parse_time(evidence["sealed_at"])
                test_start = date.fromisoformat(model["splits"]["test"]["start"])
                if profile is not None:
                    test_end = date.fromisoformat(model["splits"]["test"]["end"])
                    starts = [
                        forecast_session_window(symbol, profile, test_start, test_end)[0]
                        for symbol in symbols
                    ]
                    before_grid = all(start is not None and sealed_at < start for start in starts)
                else:
                    before_grid = sealed_at.date() < test_start
            except (DataError, InputError, KeyError, TypeError, ValueError) as exc:
                raise ValueError("MODEL_INVALID: invalid frozen holdout provenance dates") from exc
            if frozen_at > sealed_at or not before_grid:
                raise ValueError("MODEL_INVALID: holdout was not sealed before the test")
            if profile is not None and (
                label_available_at is None
                or not sealed_at < label_available_at <= _scoped_holdout_cutoff(model)
            ):
                raise ValueError("MODEL_INVALID: scoped holdout label is outside its exact cutoff")
    for event_id, entry in models.items():
        spec = EVENT_SPECS.get(event_id)
        if spec is None:
            raise ValueError(f"MODEL_INVALID: unknown event {event_id}")
        if not isinstance(entry, dict):
            raise ValueError(f"MODEL_INVALID: {event_id} entry must be an object")
        status = entry.get("status")
        if status not in {
            "APPROVED",
            "INSUFFICIENT_EVIDENCE",
            "OUT_OF_SCOPE",
            "MODEL_INVALID",
        }:
            raise ValueError(f"MODEL_INVALID: unsupported status for {event_id}")
        expected_timeframe = scope.get("timeframes")
        contract = entry.get("event_contract")
        if (
            expected_timeframe
            and spec.timeframe not in expected_timeframe
            and (contract is not None or spec.unit == "BARS" or profile is not None)
        ):
            raise ValueError(f"MODEL_INVALID: wrong timeframe for {event_id}")
        if contract is not None and contract != spec.horizon_contract:
            raise ValueError(f"MODEL_INVALID: wrong event horizon for {event_id}")
        if spec.unit == "BARS" and (
            scope.get("outlook_version") != spec.outlook_version
            or (version in INTRADAY_FEATURE_VERSIONS and contract is None)
        ):
            raise ValueError(f"MODEL_INVALID: missing matching intraday event scope for {event_id}")
        if status != "APPROVED":
            continue
        if operational and profile is not None and not entry.get("phase_holdout"):
            raise ValueError(f"MODEL_INVALID: missing session-phase holdout for {event_id}")
        if operational and spec.unit == "BARS" and version in INTRADAY_FEATURE_VERSIONS:
            if not all(
                entry.get(key, 0) >= value
                for key, value in (
                    ("test_rows", 50),
                    ("test_dates", 10),
                    ("test_symbols", 1 if profile == "cboe-vix-spot-v6" else 5),
                )
            ):
                raise ValueError(
                    f"MODEL_INVALID: minimum intraday holdout evidence not met for {event_id}"
                )
        if (
            operational
            and label_available_at is None
            and (classical or (spec.unit == "BARS" and version in INTRADAY_FEATURE_VERSIONS))
        ):
            raise ValueError(f"MODEL_INVALID: missing last holdout label timestamp for {event_id}")
        feature_order = entry.get("feature_order")
        classes = entry.get("classes")
        mean = entry.get("mean")
        scale = entry.get("scale")
        weights = entry.get("weights")
        intercept = entry.get("intercept")
        if not isinstance(feature_order, list) or not isinstance(classes, list):
            raise ValueError(f"MODEL_INVALID: missing feature_order/classes for {event_id}")
        if event_id not in CLOSE_EVENTS | CANDIDATE_EVENTS:
            raise ValueError(f"MODEL_INVALID: unknown event {event_id}")
        if operational and feature_order != event_feature_order(event_id, version):
            raise ValueError(f"MODEL_INVALID: feature order mismatch for {event_id}")
        if len(classes) not in {2, 3}:
            raise ValueError(f"MODEL_INVALID: unsupported class count for {event_id}")
        if event_id in CLOSE_EVENTS and classes != ["UP", "RANGE", "DOWN"]:
            raise ValueError(f"MODEL_INVALID: class set mismatch for {event_id}")
        if event_id in CANDIDATE_EVENTS and classes != ["NO", "YES"]:
            raise ValueError(f"MODEL_INVALID: class set mismatch for {event_id}")
        if not isinstance(mean, list) or len(mean) != len(feature_order):
            raise ValueError(f"MODEL_INVALID: mean dimension mismatch for {event_id}")
        if not isinstance(scale, list) or len(scale) != len(feature_order):
            raise ValueError(f"MODEL_INVALID: scale dimension mismatch for {event_id}")
        if (
            not isinstance(weights, list)
            or len(weights) != len(feature_order)
            or any(not isinstance(row, list) or len(row) != len(classes) for row in weights)
        ):
            raise ValueError(f"MODEL_INVALID: weight dimension mismatch for {event_id}")
        if not isinstance(intercept, list) or len(intercept) != len(classes):
            raise ValueError(f"MODEL_INVALID: intercept dimension mismatch for {event_id}")
        values = list(mean) + list(scale) + list(intercept)
        for row in weights:
            values.extend(row)
        if not _finite(values):
            raise ValueError(f"MODEL_INVALID: non-finite parameter for {event_id}")
        if any(float(value) <= 0 for value in scale):
            raise ValueError(f"MODEL_INVALID: non-positive scale for {event_id}")
        if (
            not _finite([entry.get("temperature", 1.0)])
            or float(entry.get("temperature", 1.0)) <= 0
        ):
            raise ValueError(f"MODEL_INVALID: non-positive temperature for {event_id}")
        support = entry.get("support_bins")
        if support is not None:
            _validate_bins(support, classes, event_id, release=release if operational else None)
        if (
            operational
            and profile is None
            and scope.get("asset_types") == ["INDEX"]
            and needs_index_holdout(version, event_id)
        ):
            local = entry.get("index_holdout")
            if not isinstance(local, dict) or not scope.get("symbols"):
                raise ValueError(
                    f"MODEL_INVALID: missing index-specific holdout evidence for {event_id}"
                )
            for symbol in scope["symbols"]:
                evidence = local.get(symbol)
                if not isinstance(evidence, dict) or evidence.get("eligible") is not True:
                    raise ValueError(
                        f"MODEL_INVALID: missing index-specific holdout evidence for {event_id}"
                    )
                _validate_bins(
                    evidence.get("support_bins"),
                    classes,
                    f"{event_id} ({symbol})",
                    release=release,
                )
        if release:
            _validate_improvement(entry, event_id, release)
            if operational:
                for key, gate in (
                    ("test_rows", "min_test_rows"),
                    ("test_dates", "min_test_dates"),
                    ("test_symbols", "min_test_symbols"),
                ):
                    if entry.get(key, 0) < release[gate]:
                        raise ValueError(f"MODEL_INVALID: {key} below gate for {event_id}")
                if profile is not None:
                    _validate_phase_holdout(entry, event_id, classes, scope, release)
            if not entry.get("support_bins"):
                raise ValueError(f"MODEL_INVALID: missing support_bins for {event_id}")
    return model


def load_model(path: Path, *, operational: bool = False) -> dict:
    model = json.loads(path.read_text())
    if not isinstance(model, dict):
        raise ValueError("MODEL_INVALID: the model file must contain an object")
    recorded = model.get("model_id")
    if recorded != digest({key: value for key, value in model.items() if key != "model_id"}):
        raise ValueError("MODEL_INVALID: model_id does not match content")
    return validate_model(model, operational=operational)


def _parse_time(value) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _model_expiry(model: dict) -> datetime | None:
    value = model.get("expires_at")
    if value is None:
        return None
    try:
        expiry = datetime.fromisoformat(value)
        if expiry.utcoffset() is None:
            raise ValueError("missing timezone")
    except (TypeError, ValueError) as exc:
        raise ValueError("MODEL_INVALID: invalid model expiration time") from exc
    return expiry.astimezone(UTC)


def _last_holdout_receipt(model: dict) -> datetime | None:
    span = model.get("actual_span") or {}
    if not isinstance(span, dict):
        raise ValueError("MODEL_INVALID: invalid holdout span")
    value = span.get("label_available_at")
    if value is None:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.utcoffset() is None:
            raise ValueError("missing timezone")
    except (TypeError, ValueError) as exc:
        raise ValueError("MODEL_INVALID: invalid last holdout label timestamp") from exc
    return timestamp.astimezone(UTC)


def _scoped_holdout_cutoff(model: dict) -> datetime:
    try:
        cutoff = datetime.fromisoformat(model["holdout_cutoff_at"])
        if cutoff.utcoffset() is None:
            raise ValueError("missing timezone")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("MODEL_INVALID: missing exact scoped holdout cutoff") from exc
    return cutoff.astimezone(UTC)


def validate_approval_time(model: dict, value) -> datetime:
    approved_at = _parse_time(value)
    try:
        holdout_end = date.fromisoformat(model["splits"]["test"]["end"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("MODEL_INVALID: missing valid holdout end") from exc
    if (
        approved_at <= _scoped_holdout_cutoff(model)
        if (model.get("scope") or {}).get("session_profile")
        else approved_at.date() <= holdout_end
    ):
        raise ValueError("MODEL_INVALID: approval precedes the completed holdout")
    received_at = _last_holdout_receipt(model)
    if received_at is not None and approved_at < received_at:
        raise ValueError("MODEL_INVALID: approval precedes the last holdout label receipt")
    expiry = _model_expiry(model)
    if expiry is not None and approved_at >= expiry:
        raise ValueError("MODEL_INVALID: approval is at or beyond model expiration")
    return approved_at


def _iso_time(value) -> str:
    return _parse_time(value or datetime.now(UTC)).isoformat()


class ModelRegistry:
    """Approved model registry with current/previous fallback."""

    def __init__(self, root: Path):
        self.root = root
        self.path = root / "registry.json"

    def _read(self) -> dict:
        if not self.path.exists():
            return {"schema_version": "1.0", "scopes": {}}
        return json.loads(self.path.read_text())

    def _write(self, value: dict) -> None:
        atomic_write(self.path, json.dumps(value, indent=2, ensure_ascii=False) + "\n")

    @contextmanager
    def _lock(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / "registry.lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    @staticmethod
    def _seed_history(entry: dict) -> list[dict]:
        if "history" in entry:
            return list(entry["history"])
        history = []
        previous = entry.get("previous")
        current = entry.get("current")
        if previous:
            history.append(
                {
                    "model_id": previous["model_id"],
                    "path": previous["path"],
                    "action": "APPROVED",
                    "at": previous.get("registered_at", datetime.now(UTC).isoformat()),
                }
            )
        if current:
            history.append(
                {
                    "model_id": current["model_id"],
                    "path": current["path"],
                    "action": "APPROVED",
                    "at": current.get("registered_at", datetime.now(UTC).isoformat()),
                }
            )
        withdrawn_at = current.get("registered_at") if current else datetime.now(UTC).isoformat()
        for model_id in entry.get("withdrawn", []):
            record = next(
                (item for item in (previous, current) if item and item["model_id"] == model_id),
                None,
            )
            history.append(
                {
                    "model_id": model_id,
                    "path": record["path"] if record else "",
                    "action": "WITHDRAWN",
                    "at": withdrawn_at,
                }
            )
        return history

    def register(self, model_path: Path, scope: str = "default", *, approved_at=None) -> dict:
        model = load_model(model_path, operational=True)
        if not any(entry.get("status") == "APPROVED" for entry in model["models"].values()):
            raise ValueError("MODEL_INVALID: no APPROVED event")
        with self._lock():
            registry = self._read()
            entries = registry.setdefault("scopes", {})
            entry = entries.setdefault(scope, {})
            entry["history"] = self._seed_history(entry)
            previous = entry.get("current")
            at = validate_approval_time(model, approved_at or datetime.now(UTC)).isoformat()
            entry["current"] = {
                "model_id": model["model_id"],
                "path": str(model_path.resolve()),
                "registered_at": at,
            }
            entry["previous"] = previous
            entry["withdrawn"] = [
                item for item in entry.get("withdrawn", []) if item != model["model_id"]
            ]
            entry["history"].append(
                {
                    "model_id": model["model_id"],
                    "path": str(model_path.resolve()),
                    "action": "APPROVED",
                    "at": at,
                }
            )
            registry["schema_version"] = "1.1"
            self._write(registry)
            return entry

    def withdraw(self, model_id: str, scope: str = "default", *, withdrawn_at=None) -> dict:
        with self._lock():
            registry = self._read()
            entry = registry.get("scopes", {}).get(scope)
            if entry is None:
                raise ValueError("MODEL_NOT_FOUND")
            entry["history"] = self._seed_history(entry)
            at = _iso_time(withdrawn_at)
            path = ""
            for event in reversed(entry["history"]):
                if event["model_id"] == model_id and event["action"] == "APPROVED":
                    path = event.get("path", "")
                    break
            withdrawn = list(entry.get("withdrawn", []))
            if model_id not in withdrawn:
                withdrawn.append(model_id)
            if (entry.get("current") or {}).get("model_id") == model_id:
                entry["current"] = entry.get("previous")
                entry["previous"] = None
            entry["withdrawn"] = withdrawn
            entry["history"].append(
                {
                    "model_id": model_id,
                    "path": path,
                    "action": "WITHDRAWN",
                    "at": at,
                }
            )
            registry["schema_version"] = "1.1"
            self._write(registry)
            return entry

    def timeline(self, scope: str = "default") -> list[dict]:
        entry = self._read().get("scopes", {}).get(scope)
        if entry is None:
            return []
        return sorted(self._seed_history(entry), key=lambda event: _parse_time(event["at"]))

    @staticmethod
    def _compatible(
        model: dict,
        *,
        engine_version: str | None = None,
        config_hash: str | None = None,
        timeframe: str | None = None,
        asset_type: str | None = None,
        feed: str | None = None,
        adjustment: str | None = None,
        market: str | None = None,
        symbol: str | None = None,
        outlook_version: str | None = None,
        outlook_slot: str | None = None,
        session_profile: str | None = None,
        instrument_id: str | None = None,
        nominal_delay_minutes: int | None = None,
    ) -> bool:
        if engine_version:
            if not feature_version_matches_engine(
                str(model.get("feature_version", FEATURE_VERSION)), engine_version
            ):
                return False
            if model.get("engine_version") and model["engine_version"] != engine_version:
                return False
        if config_hash and model.get("config_hash") and model["config_hash"] != config_hash:
            return False
        scope_info = model.get("scope") or {}
        if scope_info.get("session_profile") != session_profile:
            return False
        if session_profile is not None and (
            instrument_id is None
            or (scope_info.get("instrument_ids") or {}).get(symbol) != instrument_id
            or scope_info.get("nominal_delay_minutes") != nominal_delay_minutes
        ):
            return False
        if symbol and scope_info.get("symbols") and symbol not in scope_info["symbols"]:
            return False
        if market and scope_info.get("markets") and market not in scope_info["markets"]:
            return False
        if timeframe and scope_info.get("timeframes") and timeframe not in scope_info["timeframes"]:
            return False
        if (
            asset_type
            and scope_info.get("asset_types")
            and asset_type not in scope_info["asset_types"]
        ):
            return False
        if feed and scope_info.get("feed") and feed not in scope_info["feed"]:
            return False
        if (
            adjustment
            and scope_info.get("adjustment")
            and adjustment not in scope_info["adjustment"]
        ):
            return False
        if (
            outlook_version
            and scope_info.get("outlook_version")
            and scope_info["outlook_version"] != outlook_version
        ):
            return False
        if outlook_slot and scope_info.get("outlook_slot") not in {None, outlook_slot}:
            return False
        return True

    def _load_record(self, record: dict, *, when: datetime, **filters) -> dict | None:
        try:
            model = load_model(Path(record["path"]), operational=True)
            if (model.get("scope") or {}).get("session_profile"):
                validate_approval_time(model, record["at"])
        except (OSError, ValueError, TypeError, KeyError):
            return None
        expiry = _model_expiry(model)
        last_label = _last_holdout_receipt(model)
        if (
            model.get("model_id") != record.get("model_id")
            or (expiry and when >= expiry)
            or (last_label and _parse_time(record["at"]) < last_label)
        ):
            return None
        return model if self._compatible(model, **filters) else None

    def active_at(self, at, scope: str = "default", **filters) -> dict | None:
        """Return the latest model approved and not withdrawn at ``at``."""
        when = _parse_time(at)
        entry = self._read().get("scopes", {}).get(scope)
        if entry is None:
            return None
        events = self._seed_history(entry)
        active: dict[str, dict] = {}
        for event in sorted(events, key=lambda item: _parse_time(item["at"])):
            event_at = _parse_time(event["at"])
            if event_at > when:
                break
            if event["action"] == "APPROVED":
                active[event["model_id"]] = event
            else:
                active.pop(event["model_id"], None)
        candidates = sorted(
            active.values(), key=lambda event: _parse_time(event["at"]), reverse=True
        )
        for event in candidates:
            model = self._load_record(event, when=when, **filters)
            if model is not None:
                return {
                    "model": model,
                    "model_id": model["model_id"],
                    "approved_at": event["at"],
                    "path": event.get("path"),
                }
        return None

    def active_models_at(self, at, scope: str = "default", **filters) -> list[dict]:
        """Return every model approved and not withdrawn at ``at``, newest first."""
        when = _parse_time(at)
        entry = self._read().get("scopes", {}).get(scope)
        if entry is None:
            return []
        events = self._seed_history(entry)
        active: dict[str, dict] = {}
        for event in sorted(events, key=lambda item: _parse_time(item["at"])):
            event_at = _parse_time(event["at"])
            if event_at > when:
                break
            if event["action"] == "APPROVED":
                active[event["model_id"]] = event
            else:
                active.pop(event["model_id"], None)
        candidates = sorted(
            active.values(), key=lambda event: _parse_time(event["at"]), reverse=True
        )
        result = []
        seen = set()
        for event in candidates:
            model = self._load_record(event, when=when, **filters)
            if model is None or model.get("model_id") in seen:
                continue
            seen.add(model["model_id"])
            result.append(
                {
                    "model": model,
                    "model_id": model["model_id"],
                    "approved_at": event["at"],
                    "path": event.get("path"),
                }
            )
        return result

    def load_at(self, at, scope: str = "default", **filters) -> dict | None:
        active = self.active_at(at, scope, **filters)
        return None if active is None else active["model"]

    def load(self, scope: str = "default", **filters) -> dict | None:
        return self.load_at(datetime.now(UTC), scope, **filters)

    def active_event_at(
        self,
        at,
        event_id: str,
        outlook_slot: str | None = None,
        scope: str = "default",
        **filters,
    ) -> dict | None:
        """Return the latest active model that contains ``event_id`` and slot."""
        when = _parse_time(at)
        entry = self._read().get("scopes", {}).get(scope)
        if entry is None:
            return None
        events = self._seed_history(entry)
        active: dict[str, dict] = {}
        for event in sorted(events, key=lambda item: _parse_time(item["at"])):
            event_at = _parse_time(event["at"])
            if event_at > when:
                break
            if event["action"] == "APPROVED":
                active[event["model_id"]] = event
            else:
                active.pop(event["model_id"], None)
        candidates = sorted(
            active.values(), key=lambda event: _parse_time(event["at"]), reverse=True
        )
        for event in candidates:
            model = self._load_record(event, when=when, **filters)
            if model is None or event_id not in (model.get("models") or {}):
                continue
            model_scope = model.get("scope") or {}
            model_slot = model_scope.get("outlook_slot")
            spec = EVENT_SPECS.get(event_id)
            if spec is None or (
                filters.get("timeframe") and spec.timeframe != filters["timeframe"]
            ):
                continue
            if outlook_slot is not None and model_slot not in {None, outlook_slot}:
                continue
            return {
                "model": model,
                "model_id": model["model_id"],
                "approved_at": event["at"],
                "path": event.get("path"),
                "event_id": event_id,
                "outlook_slot": model_slot,
                "entry": model["models"][event_id],
            }
        return None

    def load_event_at(self, at, event_id: str, outlook_slot: str | None = None, **filters):
        active = self.active_event_at(at, event_id, outlook_slot, **filters)
        return None if active is None else active["model"]


def _bin_supported(value: float, supported: list[dict]) -> bool:
    for item in supported:
        if item["low"] <= value < item["high"] or (item["high"] == 1.0 and value == 1.0):
            return True
    return False


def _index_bins_supported(entry: dict, symbol: str, probabilities: dict[str, float]) -> bool:
    evidence = (entry.get("index_holdout") or {}).get(symbol, {})
    support = evidence.get("support_bins") or {}
    return evidence.get("eligible") is True and all(
        _bin_supported(value, support.get(name, [])) for name, value in probabilities.items()
    )


def forecast_market_evidence(prepared) -> ForecastMarketEvidence | None:
    instrument = prepared.instrument
    profile = instrument.scoped_us_calendar
    delay = prepared.provenance.nominal_session_delay_minutes
    if profile is None or delay is None:
        return None
    bar, raw = prepared.bars[-1], prepared.raw_bars[-1]
    if (
        not bar.is_final
        or not raw.is_final
        or (bar.start_at, bar.end_at, bar.session_date)
        != (raw.start_at, raw.end_at, raw.session_date)
    ):
        return None
    phase = forecast_signal_phase(
        instrument.canonical_symbol,
        profile,
        prepared.timeframe,
        bar.session_date,
        bar.start_at,
        bar.end_at,
    )
    if phase is None:
        return None
    return ForecastMarketEvidence(
        instrument_id=instrument.instrument_id,
        nominal_delay_minutes=delay,
        signal_phase=phase,
        signal_start_at=bar.start_at,
    )


def _phase_evidence(entry: dict, symbol: str, phase: str) -> dict:
    return (entry.get("phase_holdout") or {}).get(symbol, {}).get(phase, {})


def phase_bins_supported(entry: dict, symbol: str, phase: str, probabilities: dict) -> bool:
    evidence = _phase_evidence(entry, symbol, phase)
    support = evidence.get("support_bins") or {}
    pooled = entry.get("support_bins") or {}
    return (
        evidence.get("eligible") is True
        and set(probabilities) == set(entry["classes"])
        and all(
            _bin_supported(value, support.get(name, []))
            and _bin_supported(value, pooled.get(name, []))
            for name, value in probabilities.items()
        )
    )


def forecasts_for_brief(
    result,
    prepared,
    indicators,
    model: dict | None = None,
    *,
    models: tuple[dict, ...] | list[dict] | None = None,
    qualified=None,
    weekly=None,
    candidate_ids: set[str] | None = None,
    outlook: BriefOutlook | None = None,
    wave_relations=(),
    window_state: str | None = None,
    cross_timeframe=None,
    engine_version: str | None = None,
    issued_at: datetime | None = None,
) -> tuple[BriefForecast, ...]:
    instrument = getattr(result, "instrument", None)
    profile = getattr(instrument, "scoped_us_calendar", None)
    market = forecast_market_evidence(prepared) if profile else None
    if profile and market is None:
        return ()
    scoped_filters = (
        dict(
            session_profile=profile,
            instrument_id=market.instrument_id,
            nominal_delay_minutes=market.nominal_delay_minutes,
        )
        if market
        else {}
    )
    symbol = instrument.canonical_symbol
    model_at = max(prepared.as_of, issued_at) if issued_at is not None else prepared.as_of
    result_engine = getattr(result, "engine_version", None)
    classical = is_classical_engine(result_engine)
    if classical and engine_version is None:
        engine_version = result_engine.removesuffix("/classical_v1").rsplit("/", 1)[0]
    model_list = list(models) if models is not None else ([model] if model is not None else [])
    model_list = [
        item
        for item in model_list
        if item is not None
        and feature_version_matches_engine(
            str(item.get("feature_version", FEATURE_VERSION)), result_engine or engine_version
        )
        and ((expiry := _model_expiry(item)) is None or model_at < expiry)
        and ModelRegistry._compatible(item, symbol=symbol, **scoped_filters)
        and (
            (not profile and not classical and not result.timeframe.endswith("m"))
            or ModelRegistry._compatible(
                item,
                timeframe=result.timeframe,
                engine_version=engine_version,
                config_hash=result.config_hash,
                asset_type=result.instrument.asset_type,
                market=result.instrument.market,
                feed=prepared.provenance.feed,
                adjustment=prepared.provenance.adjustment,
                symbol=symbol,
                **scoped_filters,
            )
        )
    ]
    if market is not None:
        model_list = [
            item
            for item in model_list
            if validate_model(item, operational=True) and _scoped_holdout_cutoff(item) < model_at
        ]
    if not model_list:
        return ()
    scenarios = result.scenarios if qualified is None else qualified
    decision = decision_features(result, prepared, indicators, qualified=scenarios, weekly=weekly)
    atr = float(indicators.atr[-1])
    selections: dict[tuple[str, str | None], tuple[dict, dict]] = {}
    for candidate_model in model_list:
        for event_id, entry in candidate_model["models"].items():
            spec = EVENT_SPECS.get(event_id)
            if spec is None or spec.timeframe != result.timeframe:
                continue
            model_scope = candidate_model.get("scope") or {}
            if spec.unit == "BARS" and (
                outlook is None
                or (outlook.version, outlook.horizon, outlook.horizon_unit)
                != (spec.outlook_version, spec.horizon, spec.unit)
                or model_scope.get("outlook_version") != outlook.version
            ):
                continue
            slot = model_scope.get("outlook_slot") if spec.outlook else None
            selections.setdefault((event_id, slot), (candidate_model, entry))
            if market is not None and (
                entry.get("status") == "APPROVED"
                and _phase_evidence(entry, symbol, market.signal_phase).get("eligible") is True
                and _phase_evidence(selections[event_id, slot][1], symbol, market.signal_phase).get(
                    "eligible"
                )
                is not True
            ):
                selections[event_id, slot] = candidate_model, entry

    forecasts = []
    for (event_id, model_slot), (active_model, entry) in selections.items():
        version = str(active_model.get("feature_version", FEATURE_VERSION))
        scope = active_model.get("scope")
        model_id = active_model.get("model_id")
        model_expires_at = _model_expiry(active_model)
        calibration_end = ((active_model.get("splits") or {}).get("calibration") or {}).get("end")
        phase = market.signal_phase if market else None
        local = _phase_evidence(entry, symbol, phase) if phase else None
        samples = local.get("test_rows") if local is not None else entry.get("test_rows")
        status = entry["status"]
        reason = entry.get("reason") or ", ".join(entry.get("reasons", [])) or None
        if status == "APPROVED" and local is not None and local.get("eligible") is not True:
            status = "INSUFFICIENT_EVIDENCE"
            reason = "该标的在信号栏所属交易阶段的留出证据不足"
        if EVENT_SPECS[event_id].outlook:
            slot = model_slot
            case = next(
                (
                    item
                    for item in (outlook.cases if outlook is not None else ())
                    if item.slot == slot
                ),
                None,
            )
            if case is None:
                forecasts.append(
                    BriefForecast(
                        event_id=event_id,
                        horizon_sessions=event_horizon(event_id),
                        horizon_unit=_horizon_unit(event_id),
                        model_id=model_id,
                        model_expires_at=model_expires_at,
                        status="UNDEFINED_EVENT",
                        reason="OUTLOOK_UNAVAILABLE: 没有匹配的推演卡片",
                        outlook_version=outlook.version if outlook is not None else None,
                        outlook_slot=slot,
                        scope=scope,
                        signal_phase=phase,
                    )
                )
                continue
            scenario = next(
                (item for item in scenarios if item.scenario_id == case.scenario_id),
                None,
            )
            attrs = dict(
                event_id=event_id,
                horizon_sessions=event_horizon(event_id),
                horizon_unit=_horizon_unit(event_id),
                model_id=model_id,
                model_expires_at=model_expires_at,
                scenario_id=case.scenario_id,
                outlook_version=outlook.version if outlook is not None else None,
                outlook_slot=case.slot,
                sample_count=samples,
                calibration_end=calibration_end,
                scope=scope,
                signal_phase=phase,
            )
            if status != "APPROVED":
                forecasts.append(BriefForecast(**attrs, status=status, reason=reason))
                continue
            event_state = next((item for item in case.events if item.event_id == event_id), None)
            if event_state is None or event_state.state != "DEFINED":
                forecasts.append(
                    BriefForecast(
                        **attrs,
                        status="UNDEFINED_EVENT",
                        reason=(event_state.reason if event_state is not None else "事件未定义")
                        or "事件未定义",
                    )
                )
                continue
            if (
                scenario is None
                or result.status not in {"OK", "UNCLEAR"}
                or not math.isfinite(atr)
                or atr <= 0
            ):
                forecasts.append(
                    BriefForecast(
                        **attrs, status="INSUFFICIENT_EVIDENCE", reason="决策输入不足或搜索未完成"
                    )
                )
                continue
            candidate = candidate_features(
                scenario,
                prepared.bars[-1].close,
                atr,
                rank=("PRIMARY", "ALTERNATE_1", "ALTERNATE_2").index(case.slot) + 1,
                feature_version=version,
            )
            candidate.update(
                outlook_features(
                    case,
                    scenario,
                    prepared.bars[-1].close,
                    atr,
                    wave_relations=wave_relations,
                    window_state=window_state,
                )
            )
            if version in INTRADAY_FEATURE_VERSIONS and EVENT_SPECS[event_id].unit == "BARS":
                candidate.update(
                    intraday_outlook_features(
                        case,
                        prepared.bars[-1].close,
                        atr,
                        prepared,
                        result.price_coordinate_id,
                        cross_timeframe.model_dump(mode="json")
                        if cross_timeframe is not None
                        else None,
                    )
                )
            vector = feature_vector(entry["feature_order"], decision, candidate)
            normal = (np.asarray([vector]) - np.asarray(entry["mean"])) / np.asarray(entry["scale"])
            weights = np.asarray(entry["weights"]).reshape(len(vector), len(entry["classes"]))
            probabilities = predict(
                normal, weights, np.asarray(entry["intercept"]), entry.get("temperature", 1.0)
            )[0]
            if not np.isfinite(probabilities).all():
                forecasts.append(
                    BriefForecast(**attrs, status="MODEL_INVALID", reason="模型返回非有限值")
                )
                continue
            probability_map = dict(zip(entry["classes"], map(float, probabilities), strict=True))
            support = entry.get("support_bins")
            if support is not None and any(
                not _bin_supported(value, support.get(name, []))
                for name, value in probability_map.items()
            ):
                forecasts.append(
                    BriefForecast(
                        **attrs, status="UNSUPPORTED_BIN", reason="概率落入未获支持的档位"
                    )
                )
                continue
            if (
                phase is not None
                and not phase_bins_supported(entry, symbol, phase, probability_map)
            ) or (
                phase is None
                and result.instrument.asset_type == "INDEX"
                and needs_index_holdout(version, event_id)
                and not _index_bins_supported(
                    entry, result.instrument.canonical_symbol, probability_map
                )
            ):
                forecasts.append(
                    BriefForecast(
                        **attrs,
                        status="UNSUPPORTED_BIN",
                        reason="概率落入该标的当前阶段未获支持的档位"
                        if phase
                        else "概率落入该指数未获支持的档位",
                    )
                )
                continue
            forecasts.append(
                BriefForecast(**attrs, status="APPROVED", probabilities=probability_map)
            )
            continue

        candidates = event_id in CANDIDATE_EVENTS
        targets = (
            [
                (rank, scenario)
                for rank, scenario in enumerate(scenarios, 1)
                if candidate_ids is None or scenario.scenario_id in candidate_ids
            ]
            if candidates
            else [(0, None)]
        )
        for rank, scenario in targets or [(0, None)]:
            attrs = dict(
                event_id=event_id,
                horizon_sessions=event_horizon(event_id),
                horizon_unit=_horizon_unit(event_id),
                model_id=model_id,
                model_expires_at=model_expires_at,
                scenario_id=scenario.scenario_id if scenario else None,
                sample_count=samples,
                calibration_end=calibration_end,
                scope=scope,
                signal_phase=phase,
            )
            if event_id == "CLOSE_BAND_2W_V1":
                attrs.update({"outlook_version": "1.0", "outlook_slot": "SYMBOL"})
            if status != "APPROVED":
                forecasts.append(BriefForecast(**attrs, status=status, reason=reason))
                continue
            if result.status not in {"OK", "UNCLEAR"} or not math.isfinite(atr) or atr <= 0:
                forecasts.append(
                    BriefForecast(
                        **attrs, status="INSUFFICIENT_EVIDENCE", reason="决策输入不足或搜索未完成"
                    )
                )
                continue
            if candidates and (
                scenario is None
                or not any(c.kind == "INVALIDATION" for c in scenario.conditions)
                or (
                    not any(c.kind == "CONFIRMATION" for c in scenario.conditions)
                    if event_id.startswith("CONFIRM_")
                    else not scenario.target_zones
                )
            ):
                forecasts.append(
                    BriefForecast(
                        **attrs, status="UNDEFINED_EVENT", reason="缺少定义事件所需的条件"
                    )
                )
                continue
            candidate = (
                candidate_features(
                    scenario, prepared.bars[-1].close, atr, rank=rank, feature_version=version
                )
                if scenario
                else None
            )
            vector = feature_vector(entry["feature_order"], decision, candidate)
            normal = (np.asarray([vector]) - np.asarray(entry["mean"])) / np.asarray(entry["scale"])
            weights = np.asarray(entry["weights"]).reshape(len(vector), len(entry["classes"]))
            probabilities = predict(
                normal, weights, np.asarray(entry["intercept"]), entry.get("temperature", 1.0)
            )[0]
            if not np.isfinite(probabilities).all():
                forecasts.append(
                    BriefForecast(**attrs, status="MODEL_INVALID", reason="模型返回非有限值")
                )
                continue
            probability_map = dict(zip(entry["classes"], map(float, probabilities), strict=True))
            support = entry.get("support_bins")
            if support is not None and any(
                not _bin_supported(value, support.get(name, []))
                for name, value in probability_map.items()
            ):
                forecasts.append(
                    BriefForecast(
                        **attrs, status="UNSUPPORTED_BIN", reason="概率落入未获支持的档位"
                    )
                )
                continue
            if (
                phase is not None
                and not phase_bins_supported(entry, symbol, phase, probability_map)
            ) or (
                phase is None
                and result.instrument.asset_type == "INDEX"
                and needs_index_holdout(version, event_id)
                and not _index_bins_supported(
                    entry, result.instrument.canonical_symbol, probability_map
                )
            ):
                forecasts.append(
                    BriefForecast(
                        **attrs,
                        status="UNSUPPORTED_BIN",
                        reason="概率落入该标的当前阶段未获支持的档位"
                        if phase
                        else "概率落入该指数未获支持的档位",
                    )
                )
                continue
            forecasts.append(
                BriefForecast(**attrs, status="APPROVED", probabilities=probability_map)
            )
    return tuple(forecasts)
