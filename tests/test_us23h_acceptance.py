import fcntl
import json
from base64 import urlsafe_b64encode
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

from elliottwaver.brief import build_brief
from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data import us_extended
from elliottwaver.data import us_session_access as access
from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation import us23h_acceptance as acceptance
from elliottwaver.evaluation.index_research import _fingerprint
from elliottwaver.evaluation.session_grid import calendar_slots
from elliottwaver.evaluation.us23h_acceptance import (
    ForwardSubject,
    US23HForwardPlan,
    US23HForwardSeal,
    _closed_grid,
    _grid,
    _maturity_rows,
    _same_ohlcv,
    capture_us23h_closure,
    reconcile_us23h_acceptance,
    seal_us23h_acceptance,
)
from elliottwaver.evaluation.us23h_support import US23H_TESTS
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    MarketDataBundle,
    NoTradeInterval,
    Provenance,
)
from elliottwaver.settlement import SettlementStore, support_matrix
from elliottwaver.util import canonical_json, digest, support_test_inputs_digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

ROOT = Path(__file__).resolve().parents[1]
START = date(2026, 12, 14)
END = date(2026, 12, 18)
PROFILE = "nyse-arca-23h-v1"
BUFFER = 20


def _write_test_wheel(wheel, files):
    record = "elliottwaver-1.0.1.dist-info/RECORD"
    with ZipFile(wheel, "w") as archive:
        lines = []
        for name, content in files:
            archive.writestr(name, content)
            hashed = urlsafe_b64encode(sha256(content).digest()).decode().rstrip("=")
            lines.append(f"{name},sha256={hashed},{len(content)}\n")
        archive.writestr(record, "".join(lines) + f"{record},,\n")


def test_support_matrix_links_exact_offline_and_install_receipts(registered, tmp_path):
    seal, _, wheel, _ = registered
    now = datetime.now(UTC)
    nodes = [f"{name}::test_registered_case" for name in US23H_TESTS]
    offline = tmp_path / "offline"
    attempt = offline / "attempt-0001"
    attempt.mkdir(parents=True)
    identity = {
        "package_sha256": seal.package_sha256,
        "test_inputs_sha256": support_test_inputs_digest(ROOT),
        "schema_version": "1.1",
        "markers": "not network",
        "pytest_version": pytest.__version__,
    }
    summary = {
        **identity,
        "complete": True,
        "passed": len(nodes),
        "total": len(nodes),
        "updated_at": now,
    }
    (offline / "suite.json").write_text(canonical_json({**identity, "nodes": nodes}))
    (offline / "summary.json").write_text(canonical_json(summary))
    (attempt / "batch.json").write_text(canonical_json(nodes))
    events = attempt / "events.jsonl"

    def write_events(registered_nodes):
        events.write_text("".join(canonical_json((n, "PASSED")) + "\n" for n in registered_nodes))

    write_events(nodes)
    receipt = tmp_path / "installed.json"
    installed = {
        "wheel_sha256": seal.wheel_sha256,
        "package_sha256": seal.package_sha256,
        "schema_version": "us23h-installed-wheel-v1",
        "completed_at": now,
        "isolated_install": True,
        "commands": {key: 0 for key in ("version", "pip_check", "doctor", "demo")},
    }
    receipt.write_text(canonical_json(installed))
    args = {
        "at": now,
        "us23h_offline_ledger": offline,
        "us23h_test_root": ROOT,
        "us23h_wheel": wheel,
        "us23h_install_receipt": receipt,
    }
    matrix = support_matrix(**args)["us23h"]
    assert matrix["full_offline_and_package"] == "OFFLINE_AND_INSTALL_RECEIPTS_LINKED"
    assert matrix["offline_suite"]["total"] == len(nodes)
    assert all(row["status"] == "PASS" for row in matrix["engineering"])
    assert matrix["account_and_forward"]["status"] == "NOT_LINKED"
    assert matrix["installed_candidate"]["wheel_sha256"] == seal.wheel_sha256

    receipt.write_text(canonical_json({**installed, "wheel_sha256": "0" * 64}))
    with pytest.raises(InputError, match="INSTALLED_WHEEL_RECEIPT_INVALID"):
        support_matrix(**args)
    receipt.write_text(canonical_json(installed))
    with (offline / "suite.lock").open("wb") as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        state = support_matrix(**args)["us23h"]
        assert state["offline_suite"] == {
            "status": "IN_PROGRESS",
            "completed_batch_snapshot": False,
        }
        assert state["full_offline_and_package"] == "PARTIAL"
    write_events(nodes[:-1])
    with pytest.raises(InputError, match="observed test outcomes disagree"):
        support_matrix(**args)
    (offline / "summary.json").write_text(
        canonical_json({**summary, "complete": False, "passed": len(nodes) - 1})
    )
    assert support_matrix(**args)["us23h"]["full_offline_and_package"] == "PARTIAL"
    with pytest.raises(InputError, match="identity differs"):
        support_matrix(**{**args, "at": now - timedelta(seconds=1)})


def test_support_matrix_separates_registered_shadow_from_an_earlier_capture(registered, tmp_path):
    original, settings, wheel, _ = registered
    candidate_start = original.sealed_at
    environment = _fingerprint()
    execution_seal = {
        "protocol_hash": "3" * 64,
        "environment": environment,
        "sealed_at": candidate_start - timedelta(seconds=1),
    }
    shadow_id = digest(execution_seal)
    seal_path = tmp_path / "shadow-seal.json"
    seal_path.write_text(canonical_json({**execution_seal, "seal_id": shadow_id}))
    prospective = original.plan.model_copy(update={"research_seal_ids": (shadow_id,)})
    registration = tmp_path / "registered-with-shadow.json"
    candidate = seal_us23h_acceptance(
        prospective, settings, wheel, registration, now=candidate_start, account_binding="a" * 64
    )
    published, audit = tmp_path / "published", tmp_path / "audit-with-shadow.json"
    published.mkdir()
    audited_at = candidate_start + timedelta(days=1)
    reconcile_us23h_acceptance(
        candidate,
        settings,
        report_directory=published,
        snapshots=SnapshotStore(tmp_path / "empty-cache"),
        capture_ids=(),
        output=audit,
        now=audited_at,
    )
    output = tmp_path / "shadow-result"
    output.mkdir()

    def write_report(capture_started):
        identity = {
            "environment": environment,
            "protocol_hash": "3" * 64,
            "seal_id": shadow_id,
            "data_cutoff": audited_at,
            "scored_split": "HOLDOUT",
            "tool_capture_started_at": capture_started,
            "reports": (),
        }
        reports = {
            "summary": {
                "experiment_id": digest(identity),
                "execution_version": "2.0",
                "mode": "SEALED_FORWARD",
                "status": "INSUFFICIENT_EVIDENCE",
                "scored_split": "HOLDOUT",
                "index": "SPY",
                "tool": "SPY",
                "signal_profile": PROFILE,
                "tool_profile": PROFILE,
                "tool_evidence": "NO_ELIGIBLE_RAW_QUOTE",
                "issuance_counts": {"MISSED": 1},
                "splits": {"HOLDOUT": {"reasons": ["INSUFFICIENT_MATURE_SAMPLE"]}},
            },
            "issuance_grid": [{"status": "MISSED"}],
            "books": {},
            "plans": [],
        }
        files = {}
        for item, payload in reports.items():
            name = f"{item}.json"
            body = canonical_json(payload).encode()
            (output / name).write_bytes(body)
            files[name] = sha256(body).hexdigest()
        (output / "manifest.json").write_text(canonical_json({**identity, "files": files}))

    opts = {
        "at": audited_at,
        "us23h_seal": registration,
        "us23h_audit": audit,
        "us23h_shadow_result": output,
        "us23h_shadow_seal": seal_path,
    }
    write_report(candidate_start + timedelta(minutes=1))
    assert (
        support_matrix(**opts)["us23h"]["research"]["execution_result"]["scope"]
        == "REGISTERED_FORWARD_RESULT"
    )
    write_report(candidate_start - timedelta(hours=1))
    assert (
        support_matrix(**opts)["us23h"]["research"]["execution_result"]["scope"]
        == "OTHER_FORWARD_RESULT"
    )


@pytest.fixture
def registered(tmp_path):
    instrument = route_symbol("SPY").model_copy(update={"us_equity_calendar": PROFILE})
    calendar = load_calendar(instrument, START, END)
    scope = ForwardSubject(
        symbol="SPY",
        instrument_id="alpaca:spy",
        access="DELAYED_SIP",
        calendar_version=calendar.version,
        nominal_delay_minutes=BUFFER,
    )
    plan = US23HForwardPlan(
        account_scope="offline-fixture", week_start=START, week_end=END, subjects=(scope,)
    )
    wheel = tmp_path / "test-package.whl"
    _write_test_wheel(
        wheel,
        (
            (path.relative_to(ROOT / "src").as_posix(), path.read_bytes())
            for path in (ROOT / "src/elliottwaver").rglob("*.py")
        ),
    )
    settings = Settings()
    deadline = calendar.session(START).open_at
    path = tmp_path / "forward-seal.json"
    seal = seal_us23h_acceptance(plan, settings, wheel, path, now=deadline - timedelta(minutes=10))
    return seal, settings, wheel, path


def _bar(slot, number, *, observed_at=None):
    close = 90 + abs(number % 22 - 11)
    return Bar(
        start_at=slot.start,
        end_at=slot.end,
        session_date=slot.day,
        available_at=slot.nominal_at,
        observed_at=observed_at or slot.nominal_at,
        open=close - 0.2,
        high=close + 0.4,
        low=close - 0.5,
        close=close,
        volume=10,
    )


def _bundle(scope, frame, bars, at, *, empty=(), session_days=None, account=None):
    calendar = load_calendar(scope.instrument(), bars[0].session_date, bars[-1].session_date)
    instrument = scope.instrument().model_copy(update={"identity_verified": True})
    return MarketDataBundle(
        instrument=instrument,
        timeframe=frame,
        as_of=at,
        bars=tuple(bars),
        raw_bars=tuple(bars),
        sessions=session_days or calendar.dates,
        no_trade_intervals=tuple(empty),
        expected_bar_starts=tuple(
            sorted([*(b.start_at for b in bars), *(x.start_at for x in empty)])
        )
        if frame.endswith("m")
        else (),
        provenance=Provenance(
            provider="alpaca",
            feed="sip",
            adjustment="provider_all",
            price_coordinate_id="test-only-generation",
            basis_date=bars[-1].session_date,
            session_profile=PROFILE,
            calendar_version=calendar.version,
            parser_version=EXTENDED_MINUTE_PARSER_VERSION,
            source_timeframe="1m",
            requested_start=bars[0].session_date,
            requested_end=bars[-1].session_date,
            nominal_session_delay_minutes=BUFFER,
            fetched_at=max(x.observed_at for x in (*bars, *empty)),
            provider_adjustment_generation="b" * 64,
            alpaca_account_binding=account,
        ),
    )


def test_forward_seal_precedes_prior_evening_and_freezes_version_and_6900_slots(
    registered, tmp_path
):
    seal, settings, wheel, output = registered
    scope = seal.plan.subjects[0]
    assert US23HForwardSeal.model_validate_json(output.read_bytes()) == seal
    minute_grid, frames = _grid(seal.plan, scope)
    assert tuple(map(len, (minute_grid, frames["15m"], frames["1d"], frames["1w"]))) == (
        6900,
        41,
        5,
        1,
    )
    assert minute_grid[0].start == datetime(2026, 12, 14, 2, tzinfo=UTC)
    assert minute_grid[-1].end == datetime(2026, 12, 19, 1, tzinfo=UTC)
    assert frames["1w"][0].sessions == tuple(START + timedelta(days=i) for i in range(5))
    with pytest.raises(InputError, match="before the first overnight"):
        seal_us23h_acceptance(
            seal.plan, settings, wheel, tmp_path / "late", now=minute_grid[0].start
        )
    with pytest.raises(InputError, match="receipt clock differs"):
        seal_us23h_acceptance(
            seal.plan,
            Settings(data={"delayed_access_buffer_minutes": 18}),
            wheel,
            tmp_path / "wrong",
            now=seal.sealed_at,
        )
    wrong = tmp_path / "wrong-package.whl"
    _write_test_wheel(wrong, (("elliottwaver/__init__.py", b"__version__ = '0.0.1'"),))
    with pytest.raises(InputError, match="exact analysis package"):
        seal_us23h_acceptance(
            seal.plan,
            settings,
            wrong,
            tmp_path / "wrong-wheel",
            now=seal.sealed_at,
        )


def test_forward_partial_receipts_keep_missing_late_conflict_and_pending_separate(
    registered, tmp_path
):
    seal, settings, _, path = registered
    scope = seal.plan.subjects[0]
    (first, second, third, fourth, *_), _ = _grid(seal.plan, scope)
    now = third.nominal_at + timedelta(minutes=7)
    store = SnapshotStore(tmp_path / "source")
    empty = NoTradeInterval(
        start_at=second.start,
        end_at=second.end,
        session_date=second.day,
        available_at=second.nominal_at,
        observed_at=second.nominal_at,
        receipt_sha256="e" * 64,
    )
    tape = _bundle(
        scope, "1m", (_bar(first, 0), _bar(third, 2, observed_at=now)), now, empty=(empty,)
    )
    competing = _bundle(scope, "1m", (_bar(first, 7),), now)
    first_capture = store.save(tape)
    competing_capture = store.save(competing)
    out = tmp_path / "audit.json"
    reports = tmp_path / "reports"
    reports.mkdir()
    audit = reconcile_us23h_acceptance(
        seal,
        settings,
        report_directory=reports,
        snapshots=store,
        capture_ids=(first_capture, competing_capture, first_capture),
        now=now,
        output=out,
    )
    subject = audit["subjects"][0]
    assert [row["state"] for row in subject["minute_grid"][:4]] == [
        "CONFLICT",
        "NO_ELIGIBLE_PRINT_ON_TIME",
        "LATE",
        "MISSING",
    ]
    assert subject["minute_grid"][3]["start_at"] == fourth.start
    assert sum(subject["issuance_counts"].values()) == 47
    assert subject["maturity_counts"] == {
        "5": {"AWAITING_ISSUANCE": 5},
        "20": {"AWAITING_ISSUANCE": 5},
    }
    product = support_matrix(at=now, us23h_seal=path, us23h_audit=out)
    supported = product["us23h"]
    assert supported["engineering"][0]["status"] == "UNVERIFIED"
    assert supported["account_and_forward"]["automatic_use"] == "NOT_GRANTED_BY_THIS_MATRIX"
    assert supported["account_and_forward"]["subjects"][0]["market_data"][0]["expected"] == 2100
    assert all(
        item["forward_23h_points"] == "NOT_CERTIFIED" for item in supported["original_indices"]
    )
    forged = json.loads(out.read_text())
    forged["subjects"][0]["minute_grid"].pop()
    forged.pop("audit_digest")
    tampered = tmp_path / "tampered-audit.json"
    tampered.write_text(canonical_json({**forged, "audit_digest": digest(forged)}))
    with pytest.raises(InputError, match="AUDIT_INVALID"):
        support_matrix(at=now, us23h_seal=path, us23h_audit=tampered)
    for state in ("PRICED_ON_TIME", "NO_ELIGIBLE_PRINT_ON_TIME"):
        accepted_shape = json.loads(out.read_text())
        accepted_shape.pop("audit_digest")
        missing = accepted_shape["subjects"][0]["minute_grid"][3]
        assert missing["state"] == "MISSING" and missing["received_at"] is None
        missing["state"] = state
        tampered.write_text(
            canonical_json({**accepted_shape, "audit_digest": digest(accepted_shape)})
        )
        with pytest.raises(InputError, match="AUDIT_INVALID.*minute lacks"):
            support_matrix(at=now, us23h_seal=path, us23h_audit=tampered)


def test_real_report_reader_rejects_late_or_missing_preserved_inputs(registered, tmp_path):
    seal, settings, _, _ = registered
    scope = seal.plan.subjects[0]
    _, grid = _grid(seal.plan, scope)
    target = grid["15m"][0]
    calendar = load_calendar(scope.instrument(), date(2026, 12, 7), START)
    slots = tuple(
        slot
        for slot in calendar_slots(calendar, date(2026, 12, 7), START, "15m", BUFFER)
        if slot.end <= target.end
    )
    analysis_at = target.nominal_at
    issued = analysis_at + timedelta(minutes=1)
    market = _bundle(scope, "15m", [_bar(slot, i) for i, slot in enumerate(slots)], analysis_at)
    store = SnapshotStore(tmp_path / "source")
    store.save(market)
    request = AnalysisRequest(
        symbol="SPY", timeframe="15m", as_of=analysis_at, evidence_as_of=analysis_at
    )
    run = build_brief(
        request,
        market,
        settings,
        include_weekly=False,
        check_windows=False,
        outlook_issued_at=issued,
    )
    store.save(run.prepared)
    run = replace(run, brief=run.brief.model_copy(update={"generated_at": issued}))
    directory = tmp_path / "reports"
    archive = publish_brief(run, directory, formats=(), clock=lambda: issued)
    wrong_instrument = market.model_copy(
        update={
            "instrument": market.instrument.model_copy(
                update={"instrument_id": "alpaca:other-spy"}
            ),
        }
    )
    with pytest.raises(DataError, match="SETTLEMENT_SOURCE_MISMATCH"):
        SettlementStore(tmp_path / "source").settle_brief(
            read_brief_report(archive)[0],
            archive,
            wrong_instrument,
        )
    out = tmp_path / "audit.json"
    first = reconcile_us23h_acceptance(
        seal,
        settings,
        report_directory=directory,
        snapshots=store,
        capture_ids=(),
        now=issued,
        output=out,
    )
    receipt = first["subjects"][0]["issuance_grid"][0]
    assert receipt["state"] == "VERIFIED_ON_TIME", (receipt, first["archive_rejections"])
    assert receipt["brief_digest"] and receipt["readable_at"] == issued
    missing = reconcile_us23h_acceptance(
        seal,
        settings,
        report_directory=directory,
        snapshots=SnapshotStore(tmp_path / "missing"),
        capture_ids=(),
        now=issued,
        output=tmp_path / "missing-input-audit.json",
    )
    assert missing["subjects"][0]["issuance_grid"][0]["state"] == "ISSUANCE_EVIDENCE_UNVERIFIED"
    late = analysis_at + timedelta(minutes=seal.plan.issue_grace_minutes + 1)
    completed_late = build_brief(
        request,
        market,
        settings,
        include_weekly=False,
        check_windows=False,
        outlook_issued_at=late,
    )
    completed_late = replace(
        completed_late, brief=completed_late.brief.model_copy(update={"generated_at": late})
    )
    late_dir = tmp_path / "late-reports"
    publish_brief(completed_late, late_dir, formats=(), clock=lambda: late)
    audited = reconcile_us23h_acceptance(
        seal,
        settings,
        report_directory=late_dir,
        snapshots=store,
        capture_ids=(),
        now=late,
        output=tmp_path / "late-audit.json",
    )
    assert audited["subjects"][0]["issuance_grid"][0]["state"] == "LATE"


def test_5_and_20_sessions_mature_only_with_actual_bars_and_exact_frozen_window(registered):
    seal, _, _, _ = registered
    scope = seal.plan.subjects[0]
    calendar = load_calendar(scope.instrument(), date(2026, 12, 7), END + timedelta(days=46))
    all_slots = tuple(
        calendar_slots(calendar, date(2026, 12, 7), END + timedelta(days=46), "1d", BUFFER)
    )
    anchor = next(slot for slot in all_slots if slot.day == START)
    i = all_slots.index(anchor)
    receipt = anchor.nominal_at + timedelta(minutes=2)
    brief = SimpleNamespace(
        brief_digest="fixture", outcome_dates=tuple(slot.day for slot in all_slots[i + 1 : i + 21])
    )
    issued = _bundle(
        scope, "1d", [_bar(slot, n) for n, slot in enumerate(all_slots[: i + 1])], anchor.nominal_at
    )
    scheduled = {("1d", anchor.day, anchor.start): (brief, receipt, issued, issued.bars[-1])}
    for size in (5, 20):
        maturity_slot = all_slots[i + size]
        before = _maturity_rows(
            seal, scope, (anchor,), scheduled, [], maturity_slot.nominal_at - timedelta(seconds=1)
        )
        assert next(row for row in before if row["horizon"] == size)["state"] == "AWAITING_MATURITY"
        not_received = _maturity_rows(
            seal, scope, (anchor,), scheduled, [], maturity_slot.nominal_at
        )
        assert (
            next(row for row in not_received if row["horizon"] == size)["state"]
            == "MATURE_BUT_NO_VERIFIED_OUTCOME"
        )
        recorded = _bundle(
            scope,
            "1d",
            [_bar(slot, n) for n, slot in enumerate(all_slots[: i + size + 1])],
            maturity_slot.nominal_at,
        )
        actual = _maturity_rows(
            seal,
            scope,
            (anchor,),
            scheduled,
            [(recorded.snapshot_id, recorded)],
            maturity_slot.nominal_at,
        )
        row = next(row for row in actual if row["horizon"] == size)
        assert row["state"] == "MATURE_WITH_VERIFIED_OUTCOME"
        assert (
            len(row["witness_ids"]) == size and row["witness_ids"][-1] == recorded.bars[-1].bar_id
        )
    wrong = issued.bars[0]
    assert _same_ohlcv(wrong, [wrong])
    assert not _same_ohlcv(wrong.model_copy(update={"volume": 11}), [wrong])


def test_cli_exposes_both_local_acceptance_commands():
    result = CliRunner().invoke(app, ["us23h", "--help"])
    assert result.exit_code == 0 and all(
        command in result.output for command in ("seal", "audit", "clock")
    )


def test_closure_receipts_and_week_ohlcv_verified_without_an_analysis_report(registered, tmp_path):
    seal, settings, _, path = registered
    scope = seal.plan.subjects[0]
    ticks, frames = _grid(seal.plan, scope)
    clock_dir = tmp_path / "clocks"
    closures = _closed_grid(frames["1d"])
    for _, _, start, _ in closures:
        row = capture_us23h_closure(seal, settings, "SPY", clock_dir, now=start)
        assert row["state"] == "CLOSED" and row["evidence_kind"] == "INSTALLED_CLI_CLOCK_ONLY"
    with pytest.raises(InputError, match="outside"):
        capture_us23h_closure(seal, settings, "SPY", clock_dir, now=ticks[0].start)
    store = SnapshotStore(tmp_path / "source")
    captured = []
    aggregate = []
    for day in frames["1d"]:
        bars = [_bar(slot, i) for i, slot in enumerate(ticks) if slot.day == day.day]
        captured.append(store.save(_bundle(scope, "1m", bars, day.nominal_at)))
        aggregate.append(
            Bar(
                start_at=day.start,
                end_at=day.end,
                session_date=day.day,
                available_at=day.nominal_at,
                observed_at=day.nominal_at,
                open=bars[0].open,
                high=max(row.high for row in bars),
                low=min(row.low for row in bars),
                close=bars[-1].close,
                volume=13800,
            )
        )
    final = frames["1w"][0]
    week = Bar(
        start_at=final.start,
        end_at=final.end,
        session_date=final.day,
        available_at=final.nominal_at,
        observed_at=final.nominal_at,
        open=aggregate[0].open,
        high=max(row.high for row in aggregate),
        low=min(row.low for row in aggregate),
        close=aggregate[-1].close,
        volume=69000,
    )
    captured.append(store.save(_bundle(scope, "1d", aggregate, final.nominal_at)))
    captured.append(store.save(_bundle(scope, "1w", [week], final.nominal_at)))
    reports = tmp_path / "reports"
    reports.mkdir()
    result = reconcile_us23h_acceptance(
        seal,
        settings,
        report_directory=reports,
        snapshots=store,
        capture_ids=captured,
        closure_receipts=clock_dir,
        now=closures[-1][-1],
        output=tmp_path / "audit.json",
    )["subjects"][0]
    assert result["daily_weekly_counts"] == {"VERIFIED": 6}
    assert result["daily_weekly_grid"][-1]["source_raw_bar_id"] == week.bar_id
    assert len(result["closure_grid"]) == 6 and {x["state"] for x in result["closure_grid"]} == {
        "CLOCK_CLOSED_VERIFIED"
    }
    assert result["issuance_counts"] == {"MISSED": 47} and not result["verified_maturity"]
    audit = tmp_path / "audit.json"
    supported = support_matrix(at=closures[-1][-1], us23h_seal=path, us23h_audit=audit)["us23h"][
        "account_and_forward"
    ]
    assert supported["status"] == "AUDIT_SUMMARY_ONLY"
    assert {r["state"] for r in supported["subjects"][0]["market_data"]} == {
        "MINUTE_RECEIPTS_REPORTED"
    }
    assert not supported["subjects"][0]["verified_maturity"]

    bad = json.loads(audit.read_text())
    bad.pop("audit_digest")
    subject = bad["subjects"][0]
    claimed_maturity = subject["maturity_grid"][0]
    claimed_maturity["state"] = "MATURE_WITH_VERIFIED_OUTCOME"
    audit.write_text(canonical_json({**bad, "audit_digest": digest(bad)}))
    with pytest.raises(InputError, match="mature outcome lacks"):
        support_matrix(at=closures[-1][-1], us23h_seal=path, us23h_audit=audit)

    issued = next(row for row in subject["issuance_grid"] if row["timeframe"] == "1d")
    issued.update(
        state="VERIFIED_ON_TIME",
        readable_at=issued["nominal_at"],
        brief_digest="b" * 64,
        source_snapshot_id="c" * 64,
    )
    claimed_maturity.update(
        brief_digest=issued["brief_digest"],
        outcome_snapshot_id="d" * 64,
        witness_ids=[f"{i:024x}" for i in range(5)],
        due_at=issued["nominal_at"],
        label_available_at=issued["nominal_at"],
    )
    audit.write_text(canonical_json({**bad, "audit_digest": digest(bad)}))
    with pytest.raises(InputError, match="outside its frozen holding window"):
        support_matrix(at=closures[-1][-1], us23h_seal=path, us23h_audit=audit)


def test_qualification_recomputes_bound_source_then_publication_pin_and_withdrawal(
    registered, tmp_path, monkeypatch
):
    unbound, original, wheel, _ = registered
    account = "c" * 64
    monkeypatch.setattr(acceptance, "current_alpaca_account", lambda: account)
    monkeypatch.setattr(access, "current_alpaca_account", lambda: account)
    settings = original.model_copy(
        update={"cache": original.cache.model_copy(update={"directory": tmp_path / "cache"})}
    )
    seal = seal_us23h_acceptance(
        unbound.plan,
        settings,
        wheel,
        tmp_path / "bound.json",
        now=unbound.sealed_at,
        account_binding=account,
    )
    scope = seal.plan.subjects[0]
    minutes, frames = _grid(seal.plan, scope)
    day = frames["1d"][0]
    bars = [_bar(slot, index) for index, slot in enumerate(minutes) if slot.day == day.day]
    minute = _bundle(scope, "1m", bars, day.nominal_at, account=account)
    raw_day = Bar(
        start_at=day.start,
        end_at=day.end,
        session_date=day.day,
        available_at=day.nominal_at,
        observed_at=day.nominal_at,
        open=bars[0].open,
        high=max(bar.high for bar in bars),
        low=min(bar.low for bar in bars),
        close=bars[-1].close,
        volume=13800,
    )
    daily = _bundle(scope, "1d", [raw_day], day.nominal_at, account=account)
    foreign = daily.model_copy(
        update={
            "provenance": daily.provenance.model_copy(update={"alpaca_account_binding": "d" * 64})
        }
    )
    store = SnapshotStore(settings.cache.directory)
    minute_id, daily_id, foreign_id = [
        store.save(snapshot) for snapshot in (minute, daily, foreign)
    ]
    reports = tmp_path / "reports"
    reports.mkdir()
    when = day.nominal_at + timedelta(minutes=seal.plan.issue_grace_minutes)

    def qualify(registration, ids):
        return acceptance.qualify_us23h_source(
            registration,
            settings,
            "SPY",
            report_directory=reports,
            snapshots=store,
            capture_ids=ids,
            output=tmp_path / "audit.json",
            now=when,
        )

    with pytest.raises(InputError, match="同一封存"):
        qualify(unbound, (minute_id, daily_id))
    with pytest.raises(DataError, match="NOT_QUALIFIED"):
        qualify(seal, (minute_id, foreign_id))
    assert access.access_ledger(store.root, "SPY") is None
    approved = qualify(seal, (minute_id, daily_id))
    assert approved.verified_day == day.day and approved.account_binding == account
    assert set(approved.witness_snapshot_ids) == {minute_id, daily_id}
    assert access.select_us_session(
        scope.instrument(), settings, "auto", None, now=when
    ).first_adoption
    with pytest.raises(DataError, match="SERIES_PAUSED"):
        with access.protect_us_publication(settings, foreign, live=True, automatic=True, now=when):
            pytest.fail("a cross-account snapshot must not enter publication")
    # Adoption is stamped after publication. Keep that second clock on the
    # fixture timeline as well, even when this test runs years later.
    published = when + timedelta(milliseconds=500)

    class PublicationClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return published.astimezone(tz)

    monkeypatch.setattr(access, "datetime", PublicationClock)
    with access.protect_us_publication(settings, daily, live=True, automatic=True, now=when):
        assert not access.access_ledger(store.root, "SPY").adopted
        lock = next((store.root / "us23h-access").glob("*.lock"))
        with lock.open("a+") as other_operation, pytest.raises(BlockingIOError):
            fcntl.flock(other_operation, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert access.access_ledger(store.root, "SPY").adopted
    assert access.access_ledger(store.root, "SPY").changes[-1].at == published
    revoked = when + timedelta(seconds=1)
    access.withdraw_series(store.root, "SPY", "test retained source continuity", now=revoked)
    with pytest.raises(DataError, match="SOURCE_WITHDRAWN"):
        with access.protect_us_publication(
            settings, daily, live=True, automatic=False, now=revoked
        ):
            pytest.fail("explicit live mode cannot bypass a withdrawal")
    with access.protect_us_publication(settings, daily, live=False, automatic=False, now=revoked):
        assert store.load(daily_id) == daily


def test_first_realtime_capture_is_seal_bound_before_qualification(
    registered, tmp_path, monkeypatch
):
    original, _, wheel, _ = registered
    account = "c" * 64
    monkeypatch.setattr(acceptance, "current_alpaca_account", lambda: account)
    monkeypatch.setattr(access, "current_alpaca_account", lambda: account)
    settings = Settings(
        cache={"directory": tmp_path / "cache"}, data={"us_realtime_sip_delay_minutes": 0}
    )
    scope = ForwardSubject.model_validate(
        original.plan.subjects[0].model_dump()
        | {"access": "REALTIME_SIP", "nominal_delay_minutes": 0}
    )
    seal_path = tmp_path / "realtime.json"
    seal = seal_us23h_acceptance(
        original.plan.model_copy(update={"subjects": (scope,)}),
        settings,
        wheel,
        seal_path,
        now=original.sealed_at,
        account_binding=account,
    )
    slots, frames = _grid(seal.plan, scope)
    close = frames["1d"][0]
    bars = [_bar(slot, i) for i, slot in enumerate(slots) if slot.day == close.day]
    aggregate = _bar(close, 0).model_copy(
        update={
            "open": bars[0].open,
            "high": max(b.high for b in bars),
            "low": min(b.low for b in bars),
            "close": bars[-1].close,
            "volume": 13800,
        }
    )

    class Provider:
        account_binding = account

        def with_extended_clock(self, clock, *, proof_account):
            assert proof_account == account and clock.access == "REALTIME_SIP"
            self.clock = clock
            return self

        def verify_instrument(self, instrument):
            assert instrument.instrument_id == "alpaca:spy" and instrument.identity_verified
            return instrument

    def fake_fetch(
        request, instrument, cache, key, calendar, sessions, final, provider, *, clock, refresh
    ):
        assert provider.clock == clock
        assert sessions[0].date == seal.plan.week_start
        assert sessions[-1].date == close.day and final == close.end
        source = _bundle(
            scope,
            request.timeframe,
            bars if request.timeframe == "1m" else [aggregate],
            request.as_of,
            account=account,
        )
        return source.model_copy(
            update={
                "provenance": source.provenance.model_copy(
                    update={"nominal_session_delay_minutes": 0, "us_sip_clock": clock}
                )
            }
        )

    monkeypatch.setattr(us_extended, "AlpacaProvider", lambda *args, **kwargs: Provider())
    monkeypatch.setattr(us_extended, "_fetch_windows", fake_fetch)
    when = close.nominal_at
    with pytest.raises(InputError, match="outside the registered"):
        acceptance.capture_us23h_source(seal, settings, "SPY", "1m", now=original.sealed_at)
    monkeypatch.setattr(acceptance, "current_alpaca_account", lambda: "d" * 64)
    with pytest.raises(InputError, match="registered environment"):
        acceptance.capture_us23h_source(seal, settings, "SPY", "1m", now=when)
    monkeypatch.setattr(acceptance, "current_alpaca_account", lambda: account)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz)

    monkeypatch.setattr(acceptance, "datetime", Clock)
    config = tmp_path / "capture.yaml"
    config.write_text(
        f"cache:\n  directory: {settings.cache.directory}\ndata:\n  us_realtime_sip_delay_minutes: 0\n"
    )
    captured = CliRunner().invoke(
        app, ["us23h", "capture", "SPY", "--seal", str(seal_path), "--config", str(config)]
    )
    assert captured.exit_code == 0, (captured.output, captured.exception)
    (minute_id,) = json.loads(captured.output)
    daily_id = acceptance.capture_us23h_source(seal, settings, "SPY", "1d", now=when)
    assert access.access_ledger(settings.cache.directory, "SPY") is None
    store = SnapshotStore(settings.cache.directory)
    with pytest.raises(DataError, match="SERIES_PAUSED"):
        with access.protect_us_publication(
            settings, store.load(daily_id), live=True, automatic=False, now=when
        ):
            pytest.fail("capture privileges entered publication")
    reports = tmp_path / "published"
    reports.mkdir()
    qualification = acceptance.qualify_us23h_source(
        seal,
        settings,
        "SPY",
        report_directory=reports,
        snapshots=store,
        capture_ids=(minute_id, daily_id),
        output=tmp_path / "audit.json",
        now=when + timedelta(minutes=seal.plan.issue_grace_minutes),
    )
    assert qualification.access == "REALTIME_SIP" and qualification.nominal_delay_minutes == 0
