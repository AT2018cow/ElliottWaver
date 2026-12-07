import json
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from typer.testing import CliRunner

from elliottwaver.brief import build_brief
from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.data.scoped_forecast_calendar import forecast_phases, forecast_signal_phase
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.events import EVENT_SPECS
from elliottwaver.evaluation.features import event_feature_order
from elliottwaver.forecast import ModelRegistry, validate_model
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.service import engine_rules_version
from elliottwaver.settlement import support_matrix
from elliottwaver.util import digest
from elliottwaver.visualization.brief_formatter import brief_markdown, read_brief_report
from scripts import train_forecasts as training

ET = ZoneInfo("America/New_York")
MONDAY = date(2026, 12, 7)
TUESDAY = date(2026, 12, 8)
PROFILE = "nyse-arca-23h-v1"
EVENT = "ADVANCE_FIRST_15M_5B_V1"


def stamp(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


def decision():
    return {
        "symbol": "SPY",
        "market": "US",
        "asset_type": "EQUITY",
        "timeframe": "15m",
        "feed": "sip",
        "adjustment": "provider_all",
        "decision_date": str(MONDAY),
        "session_scope": {
            "profile": "nyse-arca-23h-v1",
            "instrument_id": "alpaca:spy",
            "nominal_delay_minutes": 20,
        },
        "decision_at": stamp(6, 21, 35).isoformat(),
        "last_bar_end_at": stamp(6, 21, 15).isoformat(),
    }


def test_scoped_overnight_label_belongs_to_trade_date_and_split_boundary_is_the_real_open():
    current = decision()
    start = stamp(6, 21, 45)
    starts = tuple(start + timedelta(minutes=15 * slot) for slot in range(5))
    ends = tuple(at + timedelta(minutes=15) for at in starts)
    event = {
        "event_id": "ADVANCE_FIRST_15M_5B_V1",
        "horizon": 5,
        "outlook_version": "1.1",
        "slot": "PRIMARY",
        "due_date": str(MONDAY),
        "due_at": ends[-1].isoformat(),
        "period_starts": [at.isoformat() for at in starts],
        "period_ends": [at.isoformat() for at in ends],
        "label_available_at": (ends[-1] + timedelta(minutes=20)).isoformat(),
    }
    times = training._intraday_times(event, current)
    row = {"decision": current, "decision_date": MONDAY, "due_date": MONDAY, **times}
    assert training._split_rows([row], {"train": (MONDAY, MONDAY)})["train"] == [row]
    # Tuesday's first open is Monday at 21:00, not Tuesday at midnight.
    late = {**row, "label_available_at": stamp(7, 21)}
    assert training._split_rows([late], {"train": (MONDAY, MONDAY)})["train"] == []


def test_forecast_cohort_scope_excludes_legacy_and_other_instrument_work(tmp_path):
    scoped = decision()
    legacy = {key: value for key, value in scoped.items() if key != "session_scope"}
    key = training._cohort_key(scoped)
    assert training._cohort_key(legacy) != key
    event = "ADVANCE_FIRST_15M_5B_V1"
    windows = {name: (MONDAY, TUESDAY) for name in ("train", "calibration", "test")}
    manifest = {
        "protocol_sha256": "a",
        "engine_version": "fixture",
        "config_hash": "b",
        "files": {"decisions.jsonl": "c", "events.parquet": "d"},
    }
    summary = training._train_cohort(
        {"grid": {"cadence": "EVERY_BAR"}, "events": [event]},
        windows,
        manifest,
        key,
        [],
        tmp_path,
        symbols=["SPY"],
        outlook_slot="PRIMARY",
        instrument_ids={"SPY": "alpaca:spy"},
    )
    assert summary["models"][event]["status"] == "INSUFFICIENT_EVIDENCE"
    assert summary["scope"]["session_profile"] == "nyse-arca-23h-v1"
    assert training._scope_matches(scoped, summary) and not training._scope_matches(legacy, summary)
    assert not training._scope_matches(scoped, {"scope": {"symbols": ["SPY"]}})
    for field, value in (("instrument_id", "alpaca:reused-ticker"), ("nominal_delay_minutes", 0)):
        changed = {**scoped, "session_scope": {**scoped["session_scope"], field: value}}
        assert not training._scope_matches(changed, summary)


def test_scoped_holdout_seal_cannot_start_after_sunday_night_open():
    scope = decision()["session_scope"]
    candidate = {
        "scope": {
            "session_profile": scope["profile"],
            "nominal_delay_minutes": 20,
            "instrument_ids": {"SPY": "alpaca:spy"},
        }
    }
    protocol = {
        "grid": {"start": str(MONDAY), "end": str(TUESDAY)},
        "samples": [{"symbol": "SPY", "session_scope": scope}],
    }
    assert training._holdout_starts_after(candidate, protocol, stamp(6, 20, 59))
    assert not training._holdout_starts_after(candidate, protocol, stamp(6, 21))
    assert not training._holdout_starts_after({"scope": {}}, protocol, stamp(6, 20))


def test_registry_does_not_lend_research_scope_to_a_different_profile_or_listing():
    profile = "nyse-arca-23h-v1"
    model = {
        "scope": {
            "session_profile": profile,
            "instrument_ids": {"SPY": "alpaca:spy"},
            "nominal_delay_minutes": 20,
            "symbols": ["SPY"],
        }
    }
    scope = dict(
        symbol="SPY", session_profile=profile, instrument_id="alpaca:spy", nominal_delay_minutes=20
    )
    assert not ModelRegistry._compatible(model, symbol="SPY")
    assert not ModelRegistry._compatible({"scope": {}}, **scope)
    assert ModelRegistry._compatible(model, **scope)
    assert not ModelRegistry._compatible(model, **{**scope, "instrument_id": "alpaca:new-id"})
    assert not ModelRegistry._compatible(model, **{**scope, "nominal_delay_minutes": 0})


def test_forecast_phase_uses_the_bar_not_its_receipt_and_verifies_week_endpoints():
    opened, closed = stamp(7, 3, 45), stamp(7, 4)
    assert forecast_signal_phase("SPY", PROFILE, "15m", MONDAY, opened, closed) == "OVERNIGHT"
    assert (
        forecast_signal_phase("SPY", PROFILE, "15m", MONDAY, opened, closed + timedelta(minutes=5))
        is None
    )
    assert (
        forecast_signal_phase("SPY", PROFILE, "15m", MONDAY, closed, stamp(7, 4, 15))
        == "PRE_MARKET"
    )
    friday = date(2026, 12, 11)
    assert (
        forecast_signal_phase("SPY", PROFILE, "1w", friday, stamp(6, 21), stamp(11, 20)) == "WEEK"
    )
    assert forecast_signal_phase("SPY", PROFILE, "1w", friday, stamp(7, 4), stamp(11, 20)) is None


def test_native_vix_keeps_within_symbol_sample_gates_without_requiring_proxy_symbols():
    protocol = {"events": [EVENT], "release": {"min_test_rows": 1, "min_test_dates": 1}}
    native = training._release(protocol, session_profile="cboe-vix-spot-v6")
    assert (native["min_test_symbols"], native["min_test_rows"], native["min_test_dates"]) == (
        1,
        50,
        10,
    )
    assert training._release(protocol, session_profile=PROFILE)["min_test_symbols"] == 5
    assert training._release(protocol)["min_test_symbols"] == 5


def test_freeze_explicitly_selects_one_session_profile_and_delay(
    tmp_path, monkeypatch, approved_model
):
    protocol = {
        "grid": {"end": "2026-12-28"},
        "splits": {"test": {"end": "2026-12-28"}},
        "samples": [{"symbol": "SPY"}],
    }
    legacy = approved_model()
    scoped = _scoped_model(approved_model, "CLOSE_BAND_5D_V1", "SESSION")
    monkeypatch.setattr(training, "_load_protocol", lambda _: protocol)

    def train(_protocol, _decisions, root, **_kwargs):
        cohorts = {}
        for name, model in (("regular", legacy), ("extended", scoped)):
            directory = root / name
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "model.json").write_text(json.dumps(model))
            cohorts[name] = {"scope": model["scope"]}
        return {"cohorts": cohorts}

    monkeypatch.setattr(training, "train", train)
    paths = (tmp_path / "protocol.json", tmp_path / "decisions", tmp_path / "candidate.json")
    with pytest.raises(ValueError, match="Select one cohort"):
        training.freeze(*paths)
    candidate = training.freeze(*paths, session_profile=PROFILE, nominal_delay_minutes=20)
    assert candidate["scope"]["session_profile"] == PROFILE
    assert "session_profile" not in training.freeze(*paths, session_profile="regular")["scope"]
    with pytest.raises(ValueError, match="Select one cohort"):
        training.freeze(*paths, session_profile=PROFILE, nominal_delay_minutes=15)


def test_phase_holdout_scores_calibration_independently_and_rejects_forged_phase():
    trade_days = [date(2026, 12, n) for n in (*range(7, 12), *range(14, 19))]
    rows = []
    for day in trade_days:
        for n in range(10):
            opened = stamp(day.day - 1, 21) + timedelta(minutes=n * 15)
            signal = dict(
                decision(),
                decision_date=str(day),
                grid_phase="OVERNIGHT",
                grid_slot_start_at=opened.isoformat(),
                grid_slot_end_at=(opened + timedelta(minutes=15)).isoformat(),
            )
            rows.append(
                dict(symbol="SPY", decision_date=day, due_date=day, decision=signal, y=int(n < 8))
            )
        opened = stamp(day.day, 9, 30)
        signal = dict(
            signal,
            grid_phase="REGULAR",
            grid_slot_start_at=opened.isoformat(),
            grid_slot_end_at=(opened + timedelta(minutes=15)).isoformat(),
        )
        rows.append(dict(symbol="SPY", decision_date=day, due_date=day, decision=signal, y=0))
    probabilities = np.tile([0.2, 0.8], (len(rows), 1))
    baselines = {
        name: np.tile([0.5, 0.5], (len(rows), 1)) for name in ("frequency", "momentum", "price")
    }
    release = {**training.DEFAULT_RELEASE, "bootstrap_repetitions": 100}
    scope = {"session_profile": PROFILE, "symbols": ["SPY", "QQQ"]}

    def score():
        return training._phase_holdout(
            EVENT, rows, ["NO", "YES"], probabilities, baselines, release, "EVERY_BAR", scope
        )

    summary = score()
    assert summary["SPY"]["OVERNIGHT"]["eligible"]
    assert summary["SPY"]["OVERNIGHT"]["test_rows"] == 100
    assert summary["SPY"]["REGULAR"]["test_rows"] == 10
    assert not any(
        summary["SPY"][phase]["eligible"] for phase in ("PRE_MARKET", "REGULAR", "POST_MARKET")
    )
    assert all(row["test_rows"] == 0 and not row["eligible"] for row in summary["QQQ"].values())
    rows[0]["decision"]["grid_phase"] = "POST_MARKET"
    with pytest.raises(ValueError, match="registered signal phase"):
        score()


def _scoped_source(timeframe):
    instrument = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h")
    instrument = instrument.model_copy(
        update={"instrument_id": "alpaca:spy", "identity_verified": True}
    )
    calendar = load_calendar(instrument, date(2027, 1, 4), date(2028, 4, 14))
    sessions = [row for row in calendar.sessions if row.date >= date(2027, 1, 4)]
    demo = demo_bundle("SPY", timeframe=timeframe)
    slots = (
        [(row.date, row.open_at, row.close_at) for row in sessions]
        if timeframe == "1d"
        else [
            (row.date, opened, closed)
            for row in sessions
            for opened, closed in intraday_windows(row, 15)
        ][17:]
    )
    bars = tuple(
        bar.model_copy(
            update={
                "session_date": day,
                "start_at": opened,
                "end_at": closed,
                "available_at": closed + timedelta(minutes=20),
                "observed_at": closed + timedelta(minutes=20),
            }
        )
        for bar, (day, opened, closed) in zip(demo.bars, slots[: len(demo.bars)], strict=True)
    )
    provenance = demo.provenance.model_copy(
        update={
            "provider": "alpaca",
            "feed": "sip",
            "adjustment": "provider_all",
            "basis_date": bars[-1].session_date,
            "session_profile": PROFILE,
            "calendar_version": calendar.version,
            "fetched_at": bars[-1].usable_at,
            "requested_start": bars[0].session_date,
            "requested_end": bars[-1].session_date,
            "nominal_session_delay_minutes": 20,
            "source_timeframe": "1m",
        }
    )
    return MarketDataBundle(
        instrument=instrument,
        timeframe=timeframe,
        as_of=bars[-1].usable_at,
        bars=bars,
        raw_bars=bars,
        sessions=calendar.dates,
        provenance=provenance,
        expected_bar_starts=tuple(bar.start_at for bar in bars),
    )


def _scoped_model(approved_model, event, phase, *, local_bin=(0, 1)):
    model = approved_model(engine=engine_rules_version(Settings()))
    spec = EVENT_SPECS[event]
    symbols = ("SPY", "QQQ", "DIA", "IWM", "VTI")
    model["scope"].update(
        session_profile=PROFILE,
        instrument_ids={name: f"alpaca:{name.lower()}" for name in symbols},
        nominal_delay_minutes=20,
        symbols=list(symbols),
        feed=["sip"],
        adjustment=["provider_all"],
        timeframes=[spec.timeframe],
    )
    if spec.outlook:
        model.update(feature_version="5")
        model["scope"].update(outlook_version="1.1", outlook_slot="PRIMARY")
    model.update(
        frozen_candidate_id="c" * 64,
        holdout_source_sha256="a" * 64,
        data_status="SEALED_FORWARD_HOLDOUT",
        study_mode="DECISION_TIME",
        operational_allowed=True,
        frozen_at="2026-12-06T23:00:00+00:00",
        holdout_cutoff_at="2026-12-30T02:00:00+00:00",
        actual_span={"label_available_at": "2026-12-30T01:00:00+00:00"},
        expires_at="2028-12-31T00:00:00+00:00",
        forward_evidence={
            "seal_id": "b" * 64,
            "receipt_sha256": "d" * 64,
            "receipt_count": 100,
            "sealed_at": "2026-12-07T01:45:00+00:00",
        },
    )
    model["splits"]["test"] = {"start": "2026-12-07", "end": "2026-12-24"}
    entry = model["models"].pop("CLOSE_BAND_5D_V1")
    template = entry["support_bins"]["UP"][0]
    classes = ["NO", "YES"] if spec.outlook else ["UP", "RANGE", "DOWN"]
    features = event_feature_order(event, model["feature_version"])
    entry.update(
        feature_order=features,
        classes=classes,
        event_contract=spec.horizon_contract,
        mean=[0.0] * len(features),
        scale=[1.0] * len(features),
        weights=[[0.0] * len(classes) for _ in features],
        intercept=[0.0] * len(classes),
        support_bins={name: [dict(template)] for name in classes},
        test_rows=250,
        phase_holdout={
            symbol: {
                stage: {
                    "eligible": False,
                    "test_rows": 50 if stage == phase else 0,
                    "test_dates": 10 if stage == phase else 0,
                }
                for stage in forecast_phases(PROFILE, spec.timeframe)
            }
            for symbol in symbols
        },
    )
    entry["phase_holdout"]["SPY"][phase] = dict(
        eligible=True,
        test_rows=50,
        test_dates=10,
        reasons=[],
        supported_coverage=1.0,
        improvement=deepcopy(entry["improvement"]),
        support_bins={
            name: [dict(template, low=local_bin[0], high=local_bin[1])] for name in classes
        },
    )
    model["models"][event] = entry
    _redigest(model)
    return model


def _redigest(model):
    model["model_id"] = digest({key: value for key, value in model.items() if key != "model_id"})


def test_scoped_daily_probability_runs_through_cli_archive_and_support_matrix(
    tmp_path, monkeypatch, approved_model
):
    monkeypatch.chdir(tmp_path)
    source = _scoped_source("1d")
    model = _scoped_model(approved_model, "CLOSE_BAND_5D_V1", "SESSION")
    model_path = tmp_path / "candidate.json"
    model_path.write_text(json.dumps(model))
    registry = ModelRegistry(tmp_path / "models")
    # Holdout's exact timestamp, not its written date or final grid label, controls promotion.
    with pytest.raises(ValueError, match="completed holdout"):
        registry.register(model_path, approved_at="2026-12-30T01:30:00+00:00")
    registry.register(model_path, approved_at="2026-12-30T02:01:00+00:00")
    identity = SnapshotStore(Settings().cache.directory).save(source)
    result = CliRunner().invoke(
        app,
        [
            "brief",
            "SPY",
            "--snapshot",
            identity,
            "--offline",
            "--json",
            "--format",
            "json",
            "--no-weekly",
            "--no-window-check",
            "--model-registry",
            str(registry.root),
        ],
    )
    assert result.exit_code == 0, result.output
    (path,) = tuple((tmp_path / "reports").glob("**/brief.json"))
    brief, _ = read_brief_report(path.parent)
    (forecast,) = brief.forecasts
    assert forecast.status == "APPROVED" and forecast.signal_phase == "SESSION"
    assert forecast.probabilities == pytest.approx({"UP": 1 / 3, "RANGE": 1 / 3, "DOWN": 1 / 3})
    assert "全时段日线信号" in brief_markdown(brief)
    matrix = support_matrix(registry=registry, brief=brief, at=brief.as_of)
    (matched,) = [row for row in matrix["rows"] if row["applicable_model"]]
    assert matched["signal_phase"] == "SESSION" and matched["session_profile"] == PROFILE


def test_scoped_intraday_brief_shows_only_eligible_phase_and_bins(approved_model):
    source = _scoped_source("15m")
    bar = source.bars[184]
    phase = forecast_signal_phase("SPY", PROFILE, "15m", bar.session_date, bar.start_at, bar.end_at)
    assert phase == "OVERNIGHT"
    wrong_phase = next(name for name in forecast_phases(PROFILE, "15m") if name != phase)
    request = AnalysisRequest(
        symbol="SPY",
        timeframe="15m",
        as_of=bar.usable_at,
        mode="FROZEN_DATA_REPLAY",
        allow_gaps=True,
    )

    def brief(model):
        return build_brief(
            request, source, Settings(), check_windows=False, include_weekly=False, model=model
        ).brief

    approved = _scoped_model(approved_model, EVENT, phase)
    (positive,) = brief(approved).forecasts
    assert positive.status == "APPROVED", positive.reason
    assert positive.signal_phase == phase and positive.sample_count == 50
    assert positive.probabilities == pytest.approx({"NO": 0.5, "YES": 0.5})
    (ineligible,) = brief(_scoped_model(approved_model, EVENT, wrong_phase)).forecasts
    assert ineligible.status == "INSUFFICIENT_EVIDENCE" and ineligible.probabilities is None
    (no_bin,) = brief(_scoped_model(approved_model, EVENT, phase, local_bin=(0.6, 0.9))).forecasts
    assert no_bin.status == "UNSUPPORTED_BIN" and no_bin.probabilities is None
    expired = deepcopy(approved)
    expired["expires_at"] = bar.usable_at.astimezone(UTC).isoformat()
    _redigest(expired)
    assert brief(expired).forecasts == ()
    tampered = deepcopy(approved)
    tampered["models"][EVENT]["phase_holdout"]["SPY"][phase]["improvement"]["price"]["brier_ci"] = [
        -1,
        1,
    ]
    with pytest.raises(ValueError, match="does not clear zero"):
        validate_model(tampered, operational=True)
