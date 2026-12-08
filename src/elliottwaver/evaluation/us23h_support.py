"""Report distinct US 23-hour evidence classes rather than one support flag."""

import fcntl
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.us_index_series import US_INDEX_SERIES
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.us23h_acceptance import (
    US23HForwardSeal,
    _closed_grid,
    _grid,
    _wheel_identity,
)
from elliottwaver.evaluation.us23h_research_receipts import recognition_receipt, shadow_receipt
from elliottwaver.util import digest, package_source_digest, support_test_inputs_digest

US23H_TEST_GROUPS = {
    "T01": ("tests/test_us_equity_23h_calendar.py", "tests/test_us_native_vix.py"),
    "T02": ("tests/test_us_equity_23h_backfill.py", "tests/test_us_equity_23h_workflow.py"),
    "T03": ("tests/test_us_equity_23h_evidence.py", "tests/test_us_equity_23h_backfill.py"),
    "T04": ("tests/test_us_equity_23h_workflow.py", "tests/test_us_scoped_theory.py"),
    "T05": ("tests/test_index_plans.py", "tests/test_us_23h_market_context.py"),
    "T06": ("tests/test_us_index_reference.py", "tests/test_us_native_vix.py"),
    "T07": ("tests/test_us_23h_market_context.py",),
    "T08": (
        "tests/test_us_equity_23h_workflow.py",
        "tests/test_report_index.py",
        "tests/test_us_scoped_theory.py",
    ),
    "T09": ("tests/test_us_23h_market_context.py", "tests/test_settlement.py"),
    "T10": ("tests/test_us_shadow_tape.py", "tests/test_us_shadow_receipts.py"),
    "T11": ("tests/test_us_scoped_forecasts.py", "tests/test_us_scoped_theory.py"),
    "T12_OFFLINE": ("tests/test_us23h_acceptance.py", "tests/test_us23h_access.py"),
}
US23H_TESTS = tuple(sorted({path for names in US23H_TEST_GROUPS.values() for path in names}))


def _offline_receipt(directory: Path, test_root: Path | None, at: datetime) -> tuple[dict, dict]:
    lock_path = directory / "suite.lock"
    if not lock_path.exists():
        return _completed_offline_receipt(directory, test_root, at)
    try:
        with lock_path.open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                # The runner appends outcomes before publishing the batch summary.
                return {"status": "IN_PROGRESS", "completed_batch_snapshot": False}, {}
            return _completed_offline_receipt(directory, test_root, at)
    except OSError as exc:
        raise InputError(f"US23H_OFFLINE_LEDGER_INVALID: {exc}") from exc


def _completed_offline_receipt(
    directory: Path, test_root: Path | None, at: datetime
) -> tuple[dict, dict]:
    try:
        fingerprint = support_test_inputs_digest(test_root)
        suite = json.loads((directory / "suite.json").read_bytes())
        summary = json.loads((directory / "summary.json").read_bytes())
        nodes = suite.pop("nodes")
        if (
            not fingerprint
            or suite["package_sha256"] != package_source_digest()
            or suite["test_inputs_sha256"] != fingerprint
            or suite["schema_version"] != "1.1"
            or suite["markers"] != "not network"
            or any(summary.get(field) != value for field, value in suite.items())
            or _clock(summary["updated_at"]) > at
            or not isinstance(nodes, list)
            or not nodes
            or any(not isinstance(node, str) or not node.startswith("tests/") for node in nodes)
            or len(set(nodes)) != len(nodes)
        ):
            raise ValueError("suite or test-input identity differs")
        registered = set(nodes)
        outcomes = {}
        for run in sorted(directory.glob("attempt-*")):
            events = run / "events.jsonl"
            if not events.is_file():
                continue
            planned = json.loads((run / "batch.json").read_bytes())
            if not isinstance(planned, list) or not set(planned) <= registered:
                raise ValueError("batch contains an unregistered test")
            remaining = set(planned)
            for line in events.read_text().splitlines(keepends=True):
                if not line.endswith("\n"):
                    break
                node, state = json.loads(line)
                if (
                    node not in remaining
                    or state not in {"PASSED", "NOT_PASSED"}
                    or outcomes.get(node) == "PASSED"
                ):
                    raise ValueError("invalid or duplicate test outcome")
                remaining.remove(node)
                outcomes[node] = state
        passed = sum(outcomes.get(node) == "PASSED" for node in nodes)
        complete = summary["complete"] is True
        if summary["total"] != len(nodes) or summary["passed"] != passed:
            raise ValueError("offline summary and observed test outcomes disagree")
        if complete and passed != len(nodes):
            raise ValueError("offline summary claims incomplete suite passed")
        by_file = defaultdict(set)
        for node in nodes:
            by_file[node.partition("::")[0]].add(outcomes.get(node, "UNVERIFIED"))
        if not set(US23H_TESTS) <= by_file.keys():
            raise ValueError("registered suite omits an expected US 23-hour module")
        statuses = {
            name: "PASS" if states == {"PASSED"} else "UNVERIFIED"
            for name, states in by_file.items()
        }
        return {
            "status": "PASS" if complete else "IN_PROGRESS",
            "passed": passed,
            "total": len(nodes),
            "suite_digest": digest({**suite, "nodes": nodes}),
            "test_inputs_sha256": fingerprint,
        }, statuses
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise InputError(f"US23H_OFFLINE_LEDGER_INVALID: {exc}") from exc


def _installed_candidate(wheel: Path, receipt: Path, at: datetime) -> dict:
    artifact, source = _wheel_identity(wheel)
    try:
        payload = json.loads(receipt.read_bytes())
        if (
            source != package_source_digest()
            or payload["wheel_sha256"] != artifact
            or payload["package_sha256"] != source
            or payload["schema_version"] != "us23h-installed-wheel-v1"
            or _clock(payload["completed_at"]) > at
            or payload["isolated_install"] is not True
            or set(payload["commands"]) != {"version", "pip_check", "doctor", "demo"}
            or any(type(code) is not int or code != 0 for code in payload["commands"].values())
        ):
            raise ValueError("wheel or installed smoke evidence differs")
        return {"status": "SMOKE_PASSED", "wheel_sha256": artifact, "package_sha256": source}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise InputError(f"US23H_INSTALLED_WHEEL_RECEIPT_INVALID: {exc}") from exc


def _clock(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("audit clock is not timezone-aware")
    return parsed


def historical_effects_receipt(path, at):
    if path is None:
        return {"status": "NOT_LINKED"}
    try:
        payload = json.loads(Path(path).read_bytes())
        recorded = payload.pop("result_sha256")
        if (
            payload["schema_version"] != "us23h-historical-effects-v1"
            or payload["mode"] != "FROZEN_DATA_REPLAY"
            or payload["forecast_status"] != "NOT_AN_APPROVAL"
            or recorded != digest(payload)
            or _clock(payload["market_through"]) > at
        ):
            raise ValueError("historical evidence identity, mode or cutoff differs")
        return {
            "status": "HISTORICAL_NOT_APPROVAL",
            "result_sha256": recorded,
            "source_matches_current": payload["package_sha256"] == package_source_digest(),
            "market_through": payload["market_through"],
            "manifest_sha256": payload["manifest_sha256"],
            "coverage": payload["coverage"],
            "accuracy": payload["accuracy"],
            "accuracy_by_phase": payload["accuracy_by_phase"],
            "groups": payload["groups"],
            "opening_confirmation": payload["opening_confirmation"],
            "execution": payload["execution"],
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise InputError(f"US23H_HISTORICAL_RECEIPT_INVALID: {exc}") from exc


def _matches_slot(row, slot):
    return (
        row["session"] == str(slot.day)
        and _clock(row["start_at"]) == slot.start
        and _clock(row["end_at"]) == slot.end
        and _clock(row["nominal_at"]) == slot.nominal_at
        and row["phase"] == slot.phase
    )


def _witness_id(value, length=64):
    return (
        isinstance(value, str)
        and len(value) == length
        and all(char in "0123456789abcdef" for char in value)
    )


def _receipt_time(row, field, earliest, latest):
    return earliest <= _clock(row[field]) <= latest


def _checked_subjects(path: Path, seal: US23HForwardSeal, at: datetime) -> tuple[str, list]:
    try:
        payload = json.loads(path.read_bytes())
        checksum = payload.pop("audit_digest")
        clock = _clock(payload["audited_at"])
        if (
            digest(payload) != checksum
            or payload["schema_version"] != "us23h-forward-audit-v1"
            or payload["source_kind"] != "SEALED_LOCAL_ACTUAL_RECEIPTS"
            or payload["seal_id"] != seal.seal_id
            or payload["package_sha256"] != seal.package_sha256
            or seal.package_sha256 != package_source_digest()
            or payload["wheel_sha256"] != seal.wheel_sha256
            or payload["account_scope"] != seal.plan.account_scope
            or payload.get("account_bound", False) != (seal.account_binding is not None)
            or _clock(payload["sealed_at"]) != seal.sealed_at
            or not seal.sealed_at <= clock <= at
            or len(payload["subjects"]) != len(seal.plan.subjects)
        ):
            raise ValueError("audit identity, source version or as-of differs")
        summaries = []
        for scope, source in zip(seal.plan.subjects, payload["subjects"], strict=True):
            if source["scope"] != scope.model_dump(mode="json"):
                raise ValueError("audited source differs from the seal")
            minutes, scheduled = _grid(seal.plan, scope)
            bar_counts = defaultdict(Counter)
            day_counts = defaultdict(Counter)
            timely_bars = {"PRICED_ON_TIME", "NO_ELIGIBLE_PRINT_ON_TIME"}
            for row, slot in zip(source["minute_grid"], minutes, strict=True):
                state = row["state"]
                deadline = slot.nominal_at + timedelta(minutes=seal.plan.bar_receipt_grace_minutes)
                if not _matches_slot(row, slot) or _clock(row["readable_by"]) != deadline:
                    raise ValueError("minute denominator differs from the registered slot")
                if state in timely_bars and not (
                    _witness_id(row["snapshot_id"])
                    and _witness_id(row["source_witness"], 24 if state == "PRICED_ON_TIME" else 64)
                    and _receipt_time(row, "received_at", slot.end, min(clock, deadline))
                ):
                    raise ValueError("successful minute lacks a timely source witness")
                bar_counts[slot.phase][state] += 1
                day_counts[slot.day][state] += 1
            issued = Counter()
            verified_daily_issues = {}
            for (frame, slot), row in zip(
                ((frame, slot) for frame, cells in scheduled.items() for slot in cells),
                source["issuance_grid"],
                strict=True,
            ):
                deadline = slot.nominal_at + timedelta(minutes=seal.plan.issue_grace_minutes)
                if (
                    row["timeframe"] != frame
                    or not _matches_slot(row, slot)
                    or _clock(row["readable_by"]) != deadline
                ):
                    raise ValueError("issuance denominator differs from the registered slot")
                if row["state"] == "VERIFIED_ON_TIME":
                    if not (
                        _witness_id(row["brief_digest"])
                        and _witness_id(row["source_snapshot_id"])
                        and _receipt_time(row, "readable_at", slot.nominal_at, min(clock, deadline))
                    ):
                        raise ValueError("successful issuance lacks a timely report witness")
                    if frame == "1d":
                        verified_daily_issues[slot.day] = row
                issued[row["state"]] += 1
            closes = Counter()
            verified_days = set()
            for (frame, slot), row in zip(
                ((period, cell) for period in ("1d", "1w") for cell in scheduled[period]),
                source["daily_weekly_grid"],
                strict=True,
            ):
                if row["timeframe"] != frame or not _matches_slot(row, slot):
                    raise ValueError("daily/weekly denominator differs from the registered slot")
                if row["state"] == "VERIFIED":
                    if not (
                        slot.nominal_at + timedelta(minutes=seal.plan.issue_grace_minutes) <= clock
                        and _witness_id(row["source_raw_bar_id"], 24)
                        and _witness_id(row["aggregate_snapshot_id"])
                        and (
                            day_counts[slot.day]["PRICED_ON_TIME"] > 0
                            and set(day_counts[slot.day]) <= timely_bars
                            if frame == "1d"
                            else set(slot.sessions) <= verified_days
                        )
                    ):
                        raise ValueError(
                            "successful aggregate lacks verified constituent witnesses"
                        )
                    if frame == "1d":
                        verified_days.add(slot.day)
                if row.get("official_close_state") == "AVAILABLE" and not _witness_id(
                    row.get("official_close_receipt")
                ):
                    raise ValueError("official close lacks its receipt identity")
                closes[row["state"]] += 1
            maturity = defaultdict(Counter)
            future = None
            for (slot, horizon), row in zip(
                ((slot, h) for slot in scheduled["1d"] for h in (5, 20)),
                source["maturity_grid"],
                strict=True,
            ):
                if row["session"] != str(slot.day) or row["horizon"] != horizon:
                    raise ValueError("maturity denominator differs from the registered slot")
                if row["state"] == "MATURE_WITH_VERIFIED_OUTCOME":
                    issued_row = verified_daily_issues.get(slot.day)
                    ids = row["witness_ids"]
                    if not (
                        issued_row
                        and row["brief_digest"] == issued_row["brief_digest"]
                        and _witness_id(row["outcome_snapshot_id"])
                        and isinstance(ids, list)
                        and len(ids) == horizon
                        and all(_witness_id(witness, 24) for witness in ids)
                        and len(set(ids)) == horizon
                    ):
                        raise ValueError("mature outcome lacks issued report or outcome witnesses")
                    if future is None:
                        future = load_calendar(
                            scope.instrument(),
                            seal.plan.week_start,
                            seal.plan.week_end + timedelta(days=46),
                        ).sessions
                    readable = _clock(issued_row["readable_at"])
                    periods = [s for s in future if s.date > slot.day and s.open_at >= readable]
                    if len(periods) < horizon:
                        raise ValueError("mature outcome is outside the registered calendar")
                    due = periods[horizon - 1].close_at + timedelta(
                        minutes=scope.nominal_delay_minutes
                    )
                    if _clock(row["due_at"]) != due or not _receipt_time(
                        row, "label_available_at", due, clock
                    ):
                        raise ValueError("mature outcome is outside its frozen holding window")
                maturity[str(horizon)][row["state"]] += 1
            closed = Counter()
            for (reason, day, start, end), row in zip(
                _closed_grid(scheduled["1d"]), source["closure_grid"], strict=True
            ):
                if (row["reason"], row["date"], _clock(row["start_at"]), _clock(row["end_at"])) != (
                    reason,
                    str(day),
                    start,
                    end,
                ):
                    raise ValueError("closure clock denominator differs from the registered window")
                if row["state"] == "CLOCK_CLOSED_VERIFIED" and (
                    clock < start
                    or not row["witness_ids"]
                    or not all(_witness_id(witness) for witness in row["witness_ids"])
                ):
                    raise ValueError("verified closure lacks a clock witness")
                closed[row["state"]] += 1
            summaries.append(
                {
                    "scope": source["scope"],
                    "market_data": [
                        {
                            "phase": phase,
                            "expected": sum(states.values()),
                            "counts": dict(states),
                            "state": "MINUTE_RECEIPTS_REPORTED"
                            if (
                                states["PRICED_ON_TIME"]
                                and set(states) <= {"PRICED_ON_TIME", "NO_ELIGIBLE_PRINT_ON_TIME"}
                            )
                            else "INSUFFICIENT_RECEIPTS",
                        }
                        for phase, states in bar_counts.items()
                    ],
                    "issuance_counts": dict(issued),
                    "day_week_counts": dict(closes),
                    "closure_clock_counts": dict(closed),
                    "official_close_receipts": sum(
                        row.get("official_close_state") == "AVAILABLE"
                        for row in source["daily_weekly_grid"]
                    ),
                    "maturity_counts": {frame: dict(states) for frame, states in maturity.items()},
                    "reported_maturity": all(
                        states["MATURE_WITH_VERIFIED_OUTCOME"]
                        >= seal.plan.minimum_maturity_receipts
                        for states in maturity.values()
                    ),
                    "verified_maturity": False,
                    "unexpected_minutes": len(source["unexpected_minutes"]),
                }
            )
        return checksum, summaries
    except (OSError, KeyError, ValueError, TypeError, AttributeError, DataError) as exc:
        raise InputError(f"US23H_ACCEPTANCE_AUDIT_INVALID: {exc}") from exc


def us23h_support(
    at: datetime,
    tests: dict,
    forecasts: list,
    *,
    seal_path=None,
    audit_path=None,
    offline_path=None,
    test_root=None,
    wheel_path=None,
    install_receipt=None,
    shadow_result=None,
    shadow_seal=None,
    recognition_result=None,
    historical_result=None,
) -> dict:
    if bool(seal_path) != bool(audit_path):
        raise InputError("provide both --us23h-seal and --us23h-audit")
    if bool(wheel_path) != bool(install_receipt):
        raise InputError("provide both --us23h-wheel and --us23h-install-receipt")
    if shadow_seal and not shadow_result:
        raise InputError("--us23h-shadow-seal requires --us23h-shadow-result")
    offline, collected = (
        _offline_receipt(offline_path, test_root, at)
        if offline_path
        else ({"status": "NOT_LINKED"}, {})
    )
    installed = (
        _installed_candidate(wheel_path, install_receipt, at)
        if wheel_path
        else {"status": "NOT_LINKED"}
    )
    rows = []
    for item, names in US23H_TEST_GROUPS.items():
        supported = {
            name: "PASS" if collected.get(name) == "PASS" else tests.get(name, "UNVERIFIED")
            for name in names
        }
        state = (
            "FAIL"
            if "FAIL" in supported.values()
            else "PASS"
            if all(x == "PASS" for x in supported.values())
            else "UNVERIFIED"
        )
        rows.append(
            {
                "gate": item,
                "evidence_kind": "OFFLINE_TEST_RECEIPTS",
                "status": state,
                "tests": supported,
            }
        )
    audit_identity, seal, seal_id, subjects = None, None, None, []
    bound = None
    if seal_path:
        try:
            seal = US23HForwardSeal.model_validate_json(seal_path.read_bytes())
        except (OSError, ValueError) as exc:
            raise InputError(f"US23H_ACCEPTANCE_SEAL_INVALID: {exc}") from exc
        seal_id = seal.seal_id
        bound = seal.account_binding is not None
        audit_identity, subjects = _checked_subjects(audit_path, seal, at)
    validation = "NOT_LINKED"
    if offline_path or wheel_path:
        validation = "PARTIAL"
    if offline["status"] == "PASS" and installed["status"] == "SMOKE_PASSED":
        validation = "OFFLINE_AND_INSTALL_RECEIPTS_LINKED"
    shadow = shadow_receipt(shadow_result, shadow_seal, seal, at) if shadow_result else None
    recognition = recognition_receipt(recognition_result, seal) if recognition_result else None
    return {
        "schema_version": "us23h-support-v1",
        "engineering": rows,
        "full_offline_and_package": validation,
        "offline_suite": offline,
        "installed_candidate": installed,
        "historical_effects": historical_effects_receipt(historical_result, at),
        "account_and_forward": {
            "status": "AUDIT_SUMMARY_ONLY" if seal_id else "NOT_LINKED",
            "seal_id": seal_id,
            "audit_digest": audit_identity,
            "credential_bound": bound,
            "subjects": subjects,
            "automatic_use": "NOT_GRANTED_BY_THIS_MATRIX",
        },
        "original_indices": [
            {
                "symbol": symbol,
                "publisher": item.publisher,
                "kind": "NATIVE_INDEX_POINTS",
                "extended_source": "VIX_SPOT_PROFILE" if symbol == "VIX" else "NOT_CERTIFIED",
                "forward_23h_points": "NOT_CERTIFIED",
                "independent_reference": item.reference_etf,
                "reference_is_not_index": True,
            }
            for symbol, item in US_INDEX_SERIES.items()
        ],
        "research": {
            "execution": (
                "RESULT_LINKED_NOT_APPROVAL"
                if shadow
                else "REQUIRES_ITS_OWN_SEALED_QUOTE_AND_TRADE_EVIDENCE"
            ),
            "execution_result": shadow,
            "independent_recognition": recognition["state"] if recognition else "NOT_LINKED",
            "recognition_result": recognition,
            "applied_price_event_models": [
                {
                    "event_id": row["event_id"],
                    "signal_phase": row["signal_phase"],
                    "approvals": row["applicable_models"],
                }
                for row in forecasts
                if row["session_profile"] and row["applicable_model"]
            ],
        },
    }
