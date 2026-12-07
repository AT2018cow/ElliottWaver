import csv
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from elliottwaver.budget_reading import BudgetSessionScope, budget_cache_path
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import InputError
from elliottwaver.evaluation.theory_blind import (
    export_review_packet,
    import_scoped_reviews,
    validate_review_submission,
)
from elliottwaver.evaluation.theory_grid import (
    TheoryGridProtocol,
    freeze_theory_grid,
    load_theory_grid,
    read_sealed_grid,
)
from elliottwaver.label_models import case_features, predict_label_probabilities, train_label_models
from elliottwaver.schemas.market import Bar, MarketDataBundle, NoTradeInterval, Provenance
from elliottwaver.settlement import support_matrix
from elliottwaver.util import canonical_json, package_source_digest
from scripts import compare_search_usability as budget
from scripts import replay_frozen_wave_theory as replay
from scripts import verify_wave_theory_prefix as prefix
from scripts.label_wave_cases import score_labels

ROOT = Path(__file__).resolve().parents[1]
PROFILE = "nyse-arca-23h-v1"
FIRST = date(2026, 12, 7)
LAST = date(2026, 12, 24)
DELAY = timedelta(minutes=20)
WINDOWS = {
    "development": (FIRST, date(2026, 12, 18)),
    "calibration": (date(2026, 12, 21), date(2026, 12, 22)),
    "holdout": (date(2026, 12, 23), LAST),
}


def _source(frame, *, gapped=True):
    instrument = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h").model_copy(
        update={"instrument_id": "alpaca:spy", "identity_verified": True}
    )
    calendar = load_calendar(instrument, FIRST, LAST)
    records = [
        (session, (a, b))
        for session in calendar.sessions
        if FIRST <= session.date <= LAST
        for a, b in (
            ((session.open_at, session.close_at),)
            if frame == "1d"
            else intraday_windows(session, 60)
        )
    ]
    bars, empty, missing = [], [], []
    by_phase = {phase.phase: phase for phase in calendar.session(FIRST).phases}
    for i, (session, (start, end)) in enumerate(records):
        available = end + DELAY
        if (
            frame == "60m"
            and session.date in {FIRST, date(2026, 12, 11)}
            and (start == session.open_at + timedelta(hours=1))
        ):
            available += timedelta(minutes=65)
        if frame == "60m" and start == by_phase["POST_MARKET"].open_at + timedelta(hours=1):
            empty.append(
                NoTradeInterval(
                    start_at=start,
                    end_at=end,
                    session_date=session.date,
                    available_at=available,
                    observed_at=available,
                    receipt_sha256="b" * 64,
                )
            )
            continue
        if gapped and frame == "60m" and start == by_phase["REGULAR"].open_at + timedelta(hours=5):
            missing.append(start)
            continue
        price = 100 + abs(i % 13 - 6)
        bars.append(
            Bar(
                start_at=start,
                end_at=end,
                session_date=session.date,
                available_at=available,
                observed_at=available,
                open=price,
                high=price + 0.5,
                low=price - 0.5,
                close=price,
                volume=100,
            )
        )
    end_at = bars[-1].usable_at
    return MarketDataBundle(
        instrument=instrument,
        timeframe=frame,
        as_of=end_at,
        bars=tuple(bars),
        raw_bars=tuple(bars),
        sessions=calendar.dates,
        expected_bar_starts=tuple(a for _, (a, _) in records),
        no_trade_intervals=tuple(empty),
        provenance=Provenance(
            provider="alpaca",
            feed="sip",
            adjustment="provider_all",
            price_coordinate_id="scoped-offline-fixture",
            basis_date=LAST,
            session_profile=PROFILE,
            calendar_version=calendar.version,
            source_timeframe="1m",
            fetched_at=end_at,
            requested_start=FIRST,
            requested_end=LAST,
            nominal_session_delay_minutes=20,
        ),
    ), missing


@pytest.fixture
def frozen(tmp_path, request):
    base = load_theory_grid(ROOT / "docs/protocols/elliott-wave-history-v1.yaml").model_dump(
        mode="python"
    )
    sources = {}
    samples = []
    for frame, key in (("60m", "extended-intraday"), ("1d", "extended-daily")):
        source, _ = _source(frame, gapped=getattr(request, "param", True))
        sources[key] = source
        samples.append(
            {
                "key": key,
                "symbol": "SPY",
                "asset_type": "EQUITY",
                "timeframe": frame,
                "feed": "sip",
                "adjustment": "provider_all",
                "root": "market",
                "snapshot_id": SnapshotStore(tmp_path / "market").save(source),
                "session_scope": {
                    "profile": PROFILE,
                    "instrument_id": "alpaca:spy",
                    "calendar_version": source.provenance.calendar_version,
                    "nominal_delay_minutes": 20,
                },
            }
        )
    base.update(
        protocol_version="2",
        decision_windows={"daily": WINDOWS, "intraday": WINDOWS},
        blind_cases_per_sample=1,
        samples=samples,
    )
    base["baseline"]["lookback_bars"] = 4
    base["performance"].update(min_cases=1, min_prefix_bars=2)
    protocol = TheoryGridProtocol.model_validate(base)
    grid = freeze_theory_grid(protocol, tmp_path)
    path = tmp_path / "grid.json"
    path.write_text(canonical_json(grid))
    return protocol, read_sealed_grid(path, protocol), sources


def test_registered_slots_separate_night_pending_empty_missing_and_full_week(frozen, tmp_path):
    protocol, grid, sources = frozen
    rows = {row["key"]: row for row in grid["slots"]}
    night = rows["extended-intraday/60m/2026-12-07/overnight_open_2"]
    assert (night["phase"], night["status"], night["available_bars"]) == ("OVERNIGHT", "PRESENT", 2)
    assert datetime.fromisoformat(night["start"]) == datetime(2026, 12, 7, 3, tzinfo=UTC)
    signal, later = sources["extended-intraday"].raw_bars[1:3]
    assert signal.usable_at > later.usable_at and night["signal_bar_id"] == signal.bar_id
    empty = rows["extended-intraday/60m/2026-12-07/post_market_open_2"]
    assert empty["status"] == "VERIFIED_NO_TRADE" and "signal_bar_id" not in empty
    assert empty["verified_empty_in_window"] == 1
    gone = rows["extended-intraday/60m/2026-12-07/regular_close_minus_1"]
    assert gone["status"] == "MISSING" and gone["missing_in_window"] == 1
    week = rows["extended-daily/1w/2026-12-11/week_close"]
    assert week["status"] == "PRESENT" and week["constituent_sessions"] == [
        f"2026-12-{i:02}" for i in range(7, 12)
    ]
    assert week["signal_bar_id"] == sources["extended-daily"].raw_bars[4].bar_id
    assert sum(row["slots"] for row in grid["phase_coverage"]) == len(grid["slots"])
    assert len(replay._performance_keys(protocol, grid)) == 2

    changed = protocol.model_dump(mode="python")
    changed["samples"][0]["session_scope"]["calendar_version"] = PROFILE + "/wrong"
    with pytest.raises(ValueError, match="registered calendar differs"):
        freeze_theory_grid(TheoryGridProtocol.model_validate(changed), tmp_path)
    duplicate = protocol.model_dump(mode="python")
    duplicate["samples"] += ({**duplicate["samples"][0], "key": "duplicate"},)
    with pytest.raises(ValueError, match="duplicate theory sample cohort"):
        TheoryGridProtocol.model_validate(duplicate)


def test_scoped_packet_hides_identity_keeps_phase_and_uses_stable_case_key_across_exports(
    frozen, tmp_path
):
    protocol, grid, sources = frozen
    keys = (
        "extended-intraday/60m/2026-12-07/overnight_open_2",
        "extended-daily/1w/2026-12-18/week_close",
    )
    private = []
    submissions = []
    for name in ("first", "second"):
        packet = tmp_path / name
        receipt = export_review_packet(protocol, grid, tmp_path, packet, day_use=keys)
        private.append(receipt["cases"])
        for case_id, case in receipt["cases"].items():
            series = case["slot"].split("/")[0]
            public = packet / "review" / "data" / f"{case_id}.csv"
            content = public.read_text()
            assert not any(
                token in content for token in ("SPY", "2026-12", "alpaca", "snapshot", "rank")
            )
            rows = list(csv.DictReader(content.splitlines()))
            assert rows[-1]["exchange_phase"] == case["signal_phase"]
            if series == "extended-intraday":
                assert len(rows) == 2 and float(rows[-1]["close"]) == sources[series].bars[1].close
            else:
                assert len(rows) == 2 and float(rows[-1]["close"]) == sources[series].bars[9].close
        labels = json.loads((packet / "review/labels-template.json").read_text())
        labels["reviewer"] = f"synthetic-{name}"
        for row in labels["cases"]:
            row.update(status="ABSTAIN", uncertainty="fixture")
        night = next(
            row
            for row in labels["cases"]
            if receipt["cases"][row["case_id"]]["signal_phase"] == "OVERNIGHT"
        )
        night.update(
            status="REVIEWED",
            counts=[
                {
                    "role": "PRIMARY",
                    "pattern": "IMPULSE",
                    "degree": "MINOR",
                    "stage": "DEVELOPING",
                    "endpoints": [
                        {"bar": 1, "side": "LOW", "label": "0"},
                        {"bar": 2, "side": "HIGH", "label": "1"},
                    ],
                }
            ],
        )
        file = tmp_path / f"{name}.json"
        file.write_text(json.dumps(labels))
        submissions.append((packet, file))
        assert len(validate_review_submission(packet, file)["case_results"]) == 2
    assert private[0].keys().isdisjoint(private[1])
    for rows in private:
        assert {row["signal_phase"] for row in rows.values()} == {"OVERNIGHT", "WEEK"}
    assert {row["frozen_case_key"] for row in private[0].values()} == {
        row["frozen_case_key"] for row in private[1].values()
    }
    dataset = tmp_path / "imported"
    report = import_scoped_reviews([*submissions, submissions[0]], dataset)
    assert (report["case_count"], report["rating_count"]) == (2, 4)
    assert len(report["receipts"]) == 2
    research = support_matrix(us23h_recognition_result=dataset)["us23h"]["research"]
    witness = research["recognition_result"]
    assert research["independent_recognition"] == "LABELS_RECORDED_NOT_SCORED"
    assert (witness["cases"], witness["ratings"], witness["paired_cases"]) == (2, 4, 2)
    assert {cohort["phase"] for cohort in witness["coverage"]} == {"OVERNIGHT", "WEEK"}
    assert witness["registered_candidate_seal_ids"] == []
    assert witness["operational_approval"] == "NOT_GRANTED"
    cases = json.loads((dataset / "cases.json").read_text())["cases"]
    labels = json.loads((dataset / "labels.json").read_text())["labels"]
    labels_file = dataset / "labels.json"
    original_labels = labels_file.read_bytes()
    labels_file.write_bytes(original_labels + b" ")
    with pytest.raises(InputError, match="digest differs for labels.json"):
        support_matrix(us23h_recognition_result=dataset)
    labels_file.write_bytes(original_labels)
    assert all(
        case["split"] == "train" and case["session_scope"]["profile"] == PROFILE for case in cases
    )
    assert len([row for row in labels if row["selected_patterns"] == ["IMPULSE"]]) == 2
    assert all(
        len(row["raw_endpoint_witnesses"][0]["raw_bar_ids"]) == 2
        for row in labels
        if not row["abstain"]
    )
    agreement = score_labels(
        dataset / "labels.json", tmp_path / "agreement.json", dataset / "cases.json"
    )
    assert agreement["pooled_status"] == "DESCRIPTIVE_ONLY"
    assert {group["scope"]["signal_phase"] for group in agreement["by_scope"]} == {
        "OVERNIGHT",
        "WEEK",
    }
    trained = train_label_models(
        dataset / "cases.json", dataset / "labels.json", tmp_path / "recognition"
    )
    assert len(trained["cohorts"]) == 2
    assert all(
        entry["status"] == "INSUFFICIENT_EVIDENCE"
        for group in trained["cohorts"].values()
        for entry in group["models"].values()
    )
    night_case = next(case for case in cases if case["signal_phase"] == "OVERNIGHT")
    scope = next(
        group["scope"]
        for group in trained["cohorts"].values()
        if group["scope"]["signal_phase"] == "OVERNIGHT"
    )
    width = len(case_features(night_case, scoped=True))
    gated_model = {
        "scope": scope,
        "models": {
            "IMPULSE": {
                "status": "APPROVED",
                "mean": [0.0] * width,
                "scale": [1.0] * width,
                "intercept": 0.0,
                "weights": [0.0] * width,
                "support_bins": [{"occupied_blocks": 2, "low": 0.4, "high": 0.6}],
            }
        },
    }
    rerouted = {**night_case, "signal_phase": "REGULAR"}
    first, second = predict_label_probabilities([night_case, rerouted], gated_model)
    assert first["probabilities"] == {"IMPULSE": 0.5} and second["probabilities"] == {}
    edited = json.loads(submissions[0][1].read_text())
    changed = next(row for row in edited["cases"] if row["status"] == "REVIEWED")
    changed.update(status="ABSTAIN", counts=[])
    alternate = tmp_path / "conflicting.json"
    alternate.write_text(json.dumps(edited))
    with pytest.raises(ValueError, match="conflicting labels"):
        import_scoped_reviews(
            [submissions[0], (submissions[0][0], alternate)], tmp_path / "conflict"
        )


def test_theory_worker_replays_scoped_signal_not_later_usable_bar(frozen, tmp_path):
    protocol, grid, _ = frozen
    key = "extended-intraday/60m/2026-12-11/overnight_open_2"
    slot = next(row for row in grid["slots"] if row["key"] == key)
    sample = protocol.samples[0].model_dump(mode="json")
    sample["root"] = str(tmp_path / "market")
    config = tmp_path / "classical.yaml"
    config.write_text("analysis:\n  engine_profile: classical_v1\n")
    cell = {
        "slot": slot,
        "sample": sample,
        "checkout": str(ROOT),
        "config": str(config),
        "expect_hash": None,
        "rounds": 1,
        "warm_up": False,
        "analysis_only": True,
        "formats": [],
        "scope_calendar_window": [str(FIRST), str(LAST)],
    }
    outcome = replay.run_worker(cell, import_path=ROOT / "src", timeout_s=15, root=ROOT)
    assert outcome["outcome"] == "RECORDED", outcome
    assert outcome["signal_phase"] == "OVERNIGHT"
    assert outcome["rounds"][0]["signal_bar_id"] == slot["signal_bar_id"]
    assert outcome["session_scope"] == slot["session_scope"]
    forged = {**slot, "phase": "POST_MARKET"}
    negative = replay.run_worker(
        {**cell, "slot": forged}, import_path=ROOT / "src", timeout_s=15, root=ROOT
    )
    assert negative["outcome"] == "WORKER_FAILED" and "does not match" in negative["detail"]


@pytest.mark.parametrize("frozen", (True, False), indirect=True, ids=("historical-gap", "complete"))
def test_scoped_physical_prefix_and_budget_use_the_same_original_signal(
    frozen, tmp_path, monkeypatch
):
    protocol, grid, sources = frozen
    monkeypatch.chdir(tmp_path)
    spec = tmp_path / "protocol.json"
    spec.write_text(protocol.model_dump_json())
    key = "extended-intraday/60m/2026-12-11/overnight_open_2"
    proof = prefix.scoped_run(spec, tmp_path / "grid.json", key, tmp_path / "physical-proof")
    slot = next(row for row in grid["slots"] if row["key"] == key)
    assert proof["equivalent_summary"] and proof["added_later_rows"] > 1
    assert proof["final_source_bar_id"] == slot["signal_bar_id"]
    assert proof["signal_phase"] == "OVERNIGHT"
    has_gap = len(sources["extended-intraday"].expected_bar_starts) > (
        len(sources["extended-intraday"].bars)
        + len(sources["extended-intraday"].no_trade_intervals)
    )
    assert (proof["status"] == "INSUFFICIENT_DATA") is has_gap

    source = protocol.samples[0]
    scope = source.session_scope
    registration = budget.Cell.model_validate(
        {
            "id": "night",
            "reason": "scoped offline boundary",
            "cohort": "synthetic",
            "entrypoint": "analyze",
            "source": {
                "root": str(tmp_path / source.root),
                "snapshot_id": source.snapshot_id,
                "symbol": source.symbol,
                "feed": source.feed,
                "adjustment": source.adjustment,
                "timeframe": source.timeframe,
                "session_scope": scope,
            },
            "request": {
                "symbol": source.symbol,
                "timeframe": "60m",
                "mode": "FROZEN_DATA_REPLAY",
                "as_of": slot["cutoff"],
                "bar_end_at": slot["end"],
            },
            "prepared_start": slot["start"],
            "signal_bar_id": slot["signal_bar_id"],
            "signal_phase": "OVERNIGHT",
        }
    )
    task = {
        **registration.model_dump(mode="json", exclude={"source", "id", "reason", "cohort"}),
        "purpose": "search_usability_v1",
        "sample": registration.source.model_dump(mode="json"),
        "config_values": Settings(analysis={"engine_profile": "classical_v1"}).model_dump(
            mode="json"
        ),
        "change": None,
        "expect_source_hash": package_source_digest(),
        "checkpoint_prefix": replay.CHECKPOINT_PREFIX,
    }
    checked = replay.run_worker(task, import_path=ROOT / "src", timeout_s=20, root=ROOT)
    assert checked["outcome"] == "RECORDED", checked
    assert checked["prepared"]["last_raw_id"] == slot["signal_bar_id"]
    assert checked["prepared"]["signal_phase"] == "OVERNIGHT"
    wrong = replay.run_worker(
        {**task, "signal_phase": "REGULAR"}, import_path=ROOT / "src", timeout_s=20, root=ROOT
    )
    assert wrong["outcome"] == "WORKER_FAILED" and "exchange phase" in wrong["detail"]
    series = (tmp_path, "SPY", "sip", "provider_all")
    binding = BudgetSessionScope(
        profile=PROFILE, instrument_id="alpaca:spy", nominal_delay_minutes=20
    )
    assert budget_cache_path(*series) != budget_cache_path(*series, session_scope=binding)
    assert budget_cache_path(*series, session_scope=binding) != budget_cache_path(
        *series, session_scope=binding.model_copy(update={"nominal_delay_minutes": 0})
    )
