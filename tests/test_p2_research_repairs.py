import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest
from test_index_context import daily, trigger_fixture  # noqa: F401
from test_outlook_condition_audit import issued_path  # noqa: F401
from test_settlement import _run_and_publish

from elliottwaver.brief import build_brief
from elliottwaver.config import IndexGuidanceConfig, Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.decisions import evaluate_protocol, merge_evaluations
from elliottwaver.evaluation.index_research import _check_intraday_witness
from elliottwaver.evaluation.outcomes import close_band, live_legacy_window
from elliottwaver.forecast import ModelRegistry
from elliottwaver.index_intraday import build_intraday_tracking, intraday_transition_id
from elliottwaver.label_models import train_label_models
from elliottwaver.schemas.index_context import IndexContext
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle
from elliottwaver.settlement import SettlementStore
from elliottwaver.util import canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_issuance
from scripts.label_wave_cases import score_labels
from scripts.review_wave_cases import run


def test_review_scores_and_training_align_reviewer_identity(tmp_path):
    root = tmp_path
    fixed, permuted, cases = [], [], []
    for i in range(53):
        case_id = f"case-{i:02}"
        cases.append({"case_id": case_id, "split": "train"})
        voting = (True, True) if i < 21 else (False, False) if i < 42 else (True, False)
        record = [
            {
                "case_id": case_id,
                "annotator_id": annotator,
                "split": "train",
                "abstain": False,
                "selected_patterns": ["IMPULSE"] if yes else [],
            }
            for annotator, yes in zip(("A", "B"), voting, strict=True)
        ]
        fixed.extend(record)
        permuted.extend(reversed(record) if 42 <= i < 47 else record)
    cases_path = root / "cases.json"
    cases_path.write_text(json.dumps({"cases": cases}))
    assert sorted(map(json.dumps, fixed)) == sorted(map(json.dumps, permuted))
    values = []
    for key, rows in (("fixed", fixed), ("permuted", permuted)):
        labels = root / f"{key}.json"
        labels.write_text(json.dumps({"labels": rows}))
        public = score_labels(labels, root / f"{key}-score.json", cases_path)["patterns"]["IMPULSE"]
        train = train_label_models(cases_path, labels, root / key)["models"]["IMPULSE"]
        gate = train["label_gate"]
        assert train["status"] == "INSUFFICIENT_EVIDENCE"  # no calibration/test rows by design
        assert public["double_valid_cases"] == gate["double_valid_cases"] == 53
        assert public["raw_agreement"] == 42 / 53
        assert public["cohen_kappa"] == gate["cohen_kappa"]
        assert public["gate"]["status"] == gate["status"]
        values.append(gate["status"])
    assert values == ["PASS", "PASS"]


def test_review_does_not_pass_component_extrema_as_wicks(tmp_path):
    root = tmp_path
    base = demo_bundle("AAPL")
    bounds = ((100, 101), (104, 110), (104, 109), (108, 121), (115, 120), (117, 126))
    data = tuple(
        bar.model_copy(
            update={"low": low, "high": high, "open": (low + high) / 2, "close": (low + high) / 2}
        )
        for bar, (low, high) in zip(base.bars[-6:], bounds, strict=True)
    )
    cache = root / "cache"
    store = SnapshotStore(cache)
    observed = {}
    for range_type in ("OHLC", "COMPONENT_EXTREMA"):
        pairs = (
            *base.bars[:-6],
            *(bar.model_copy(update={"range_source": range_type}) for bar in data),
        )
        source = MarketDataBundle.model_validate(
            base.model_dump() | {"bars": pairs, "raw_bars": pairs}
        )
        source_id = store.save(source)
        assert all(bar.range_source == range_type for bar in store.load(source_id).bars[-6:])
        case = {
            "case_id": f"impulse-{range_type}",
            "symbol": "AAPL",
            "timeframe": "1d",
            "decision_date": data[-1].session_date.isoformat(),
            "source_snapshot_id": source_id,
            "endpoints": [
                {
                    "date": bar.session_date.isoformat(),
                    "kind": "LOW" if i % 2 == 0 else "HIGH",
                    "price": bar.low if i % 2 == 0 else bar.high,
                }
                for i, bar in enumerate(data)
            ],
        }
        cases = root / f"{range_type}-cases.json"
        cases.write_text(json.dumps({"cases": [case]}))
        report = run(cases, cache, root / f"{range_type}-review.json")
        row = report["reviews"][0]
        observed[range_type] = row["status"]
        if range_type == "OHLC":
            assert row["templates"]["IMPULSE"]["status"] == "PASS"
        else:
            assert not row["templates"]
    assert observed == {"OHLC": "PASS", "COMPONENT_EXTREMA": "PENDING"}


def test_settlement_older_snapshot_cannot_supersede_revision(tmp_path):
    root = tmp_path
    bundle, run, path, _ = _run_and_publish(root)
    store = SettlementStore(root / "settle")
    store.register_brief(run.brief, path)

    def settle(source):
        result = store.settle_brief(run.brief, path, source)
        return next(x for x in result if x["event_id"] == "CLOSE_BAND_5D_V1")

    old = settle(bundle)
    session = run.brief.outcome_dates[4]
    idx = next(i for i, bar in enumerate(bundle.bars) if bar.session_date == session)
    b = bundle.bars[idx]
    x = b.close * (2.0 if old["latest"]["outcome"] == "DOWN" else 0.5)
    correction = Bar.model_validate(
        b.model_dump() | {"close": x, "low": min(x, b.low), "high": max(x, b.high)}
    )
    source = MarketDataBundle.model_validate(
        bundle.model_dump()
        | {
            "bars": (*bundle.bars[:idx], correction, *bundle.bars[idx + 1 :]),
            "raw_bars": (*bundle.raw_bars[:idx], correction, *bundle.raw_bars[idx + 1 :]),
            "as_of": bundle.as_of + timedelta(minutes=10),
            "provenance": bundle.provenance.model_copy(
                update={
                    "fetched_at": bundle.provenance.fetched_at + timedelta(minutes=10),
                }
            ),
        }
    )
    new = settle(source)
    repeated = settle(source)
    reverted = settle(bundle)
    assert old["latest_revision"] == 1
    assert new["latest_revision"] == repeated["latest_revision"] == 2
    assert new["latest"]["outcome"] != old["latest"]["outcome"]
    assert reverted["latest_revision"] == 2
    assert reverted["initial"] == old["initial"]
    assert reverted["latest"]["settlement_snapshot_id"] == source.snapshot_id


def test_overlapping_evaluations_cannot_silently_choose_a_model(tmp_path, approved_model):
    root = tmp_path
    bundle = demo_bundle("AAPL")
    cache = root / "cache"
    snapshot = SnapshotStore(cache).save(bundle)
    day = bundle.bars[-10].session_date.isoformat()
    protocol = {
        "protocol_version": "1",
        "protocol_id": "one-cell-merge-audit",
        "cache_root": str(cache),
        "samples": [
            {
                "symbol": "AAPL",
                "asset_type": "EQUITY",
                "source_timeframe": "1d",
                "snapshot_id": snapshot,
            }
        ],
        "grid": {"start": day, "end": day, "cadence": "EVERY_SESSION"},
        "events": ["CLOSE_BAND_5D_V1"],
    }
    path = root / "protocol.json"
    path.write_text(json.dumps(protocol))
    model = approved_model()
    candidate_path = root / "model.json"
    candidate_path.write_text(json.dumps(model))
    registry = root / "registry"
    ModelRegistry(registry).register(candidate_path, approved_at=datetime(2024, 6, 1, tzinfo=UTC))
    plain, calibrated = root / "plain", root / "calibrated"
    evaluate_protocol(path, plain)
    evaluate_protocol(path, calibrated, model_registry=registry)

    def decision(directory):
        return json.loads((directory / "decisions.jsonl").read_text())

    before, after = decision(plain), decision(calibrated)
    assert before["decision_id"] == after["decision_id"]
    assert before["model_id"] is None and after["model_id"] == model["model_id"]
    left, right = root / "left", root / "right"
    for a, b in ((plain, calibrated), (calibrated, plain)):
        with pytest.raises(InputError, match="Conflicting evaluation decision"):
            merge_evaluations(path, [a, b], left)
    merge_evaluations(path, [calibrated, calibrated], right)
    assert decision(right)["model_id"] == model["model_id"]


def test_etf_evidence_recomputes_frozen_witness_from_prices(tmp_path, daily):  # noqa: F811
    run = daily
    child, brief, origins = trigger_fixture(run)
    parent = run.brief
    plan = parent.index_guidance.tracks[0].plan
    tracking = build_intraday_tracking(brief, child, parent, origins, IndexGuidanceConfig())
    scan = brief.model_copy(
        update=dict(
            input_snapshot_id=child.snapshot_id,
            last_bar_id=child.bars[-1].bar_id,
            index_context=IndexContext(
                as_of=child.as_of, main_snapshot_id=child.snapshot_id, intraday=tracking
            ),
        )
    )
    track = tracking.tracks[0]
    original = next(item for item in track.variants if item.method == "CLOSE")
    candidate = child.raw_bars[4]
    assert track.selected_method == "CLOSE" and original.status == "TRIGGERED"
    assert original.raw_bar_id == child.raw_bars[5].bar_id
    assert candidate.close < plan.trigger.price < child.raw_bars[5].close

    def rebind(bar_id):
        return track.model_copy(
            update={
                "variants": tuple(
                    item.model_copy(
                        update={
                            "raw_bar_id": bar_id,
                            "bar_end_at": candidate.end_at,
                            "observable_at": candidate.observed_at,
                            "price": candidate.close,
                            "transition_id": intraday_transition_id(
                                plan, item.method, item.status, bar_id, identity=digest(plan)
                            ),
                        }
                    )
                    if item.method == "CLOSE"
                    else item
                    for item in track.variants
                )
            }
        )

    store = SnapshotStore(tmp_path)
    store.save(run.prepared)
    store.save(child)

    def check(item, live):
        return _check_intraday_witness(
            plan, parent, plan.issued_at, scan, child.as_of, item, store, live=live
        )

    for live in (False, True):
        preserved = check(track, live)
        assert preserved.snapshot_id == child.snapshot_id
        assert preserved.raw_bars[5] == child.raw_bars[5]
        with pytest.raises(InputError, match="frozen method"):
            check(rebind(candidate.bar_id), live)
        with pytest.raises(InputError, match="preserved bar"):
            check(rebind("missing"), live)


def test_legacy_and_typed_settlements_require_verifiable_price_window(tmp_path, issued_path):  # noqa: F811
    root = tmp_path
    source_for, rows, initial, options, split = issued_path
    old = source_for(rows[:split])
    actual = rows[split]
    now = old.as_of

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    request = AnalysisRequest(symbol="SPX", as_of=old.as_of, evidence_as_of=old.as_of, mode="LIVE")
    with patch("elliottwaver.brief.datetime", Clock):
        live = build_brief(
            request,
            old,
            Settings(**options),
            include_weekly=False,
            check_windows=False,
        )

    expected = live.brief.outlook.periods[0]
    assert expected.end_at == actual.end_at
    price = Bar.model_validate(
        actual.model_dump() | {"open": 120, "close": 120, "high": 121, "low": 98}
    )
    scope = live.brief.outlook.cases[0].scenario_id
    typed_id, legacy_id = "OUTLOOK_TARGET_FIRST_5D_V1", "TARGET_FIRST_20D_V1"

    path = publish_brief(live, root, formats=(), clock=lambda: now)

    def evaluate(tag, new_source, delivered_at):
        nonlocal now
        now = delivered_at
        database = SettlementStore(root / tag)
        database.register_brief(live.brief, path)
        with patch("elliottwaver.settlement.datetime", Clock):
            recorded = database.settle_brief(live.brief, path, new_source)
        return {row["event_id"]: row["latest"] for row in recorded if row["scope"] == scope}

    good = source_for((*rows[:split], price))
    control = evaluate("full", good, expected.end_at)
    assert control[typed_id]["outcome"] == "AMBIGUOUS_SAME_BAR"
    assert control[legacy_id]["outcome"] == "INVALIDATED_FIRST"

    retrospective = good.model_copy(
        update={"provenance": good.provenance.model_copy(update={"frozen_source": True})}
    )
    with pytest.raises(DataError, match="SETTLEMENT_SOURCE_RETROSPECTIVE"):
        evaluate("retrospective", retrospective, expected.end_at)
    assert all(not row["revisions"] for row in SettlementStore(root / "retrospective").rows())

    without_wick = Bar.model_validate(price.model_dump() | {"range_source": "COMPONENT_EXTREMA"})
    missing = source_for((*rows[:split], without_wick))
    wrong_range = evaluate("bad-wick", missing, expected.end_at)

    late = expected.end_at + timedelta(minutes=3)
    delayed = MarketDataBundle.model_validate(
        good.model_dump()
        | {
            "raw_bars": (*good.raw_bars[:-1], price.model_copy(update={"observed_at": late})),
        }
    )
    wrong_clock = evaluate("pending-receipt", delayed, expected.end_at + timedelta(minutes=1))
    matured = evaluate("real-receipt", delayed, late)
    assert wrong_range[typed_id]["outcome"] == "INCOMPLETE_DATA"
    assert wrong_clock[typed_id]["outcome"] == "RIGHT_CENSORED"
    assert wrong_range[legacy_id]["outcome"] == "INCOMPLETE_DATA"
    assert wrong_clock[legacy_id]["outcome"] == "RIGHT_CENSORED"
    assert matured[typed_id]["outcome"] == "AMBIGUOUS_SAME_BAR"
    assert matured[legacy_id]["outcome"] == "INVALIDATED_FIRST"

    early = actual.start_at + timedelta(hours=2)
    short = Bar.model_validate(
        price.model_dump()
        | {
            "end_at": early,
            "observed_at": early,
            "available_at": early,
        }
    )
    invalid = source_for((*rows[:split], short))
    aggregate = evaluate("short", invalid, expected.end_at)
    assert aggregate[typed_id]["outcome"] == "INCOMPLETE_DATA"
    assert aggregate[typed_id]["bar_id"] is None
    assert aggregate[legacy_id]["outcome"] == "INCOMPLETE_DATA"


def test_endpoint_batch_reports_omitted_and_nontrading_sessions_per_case(tmp_path):
    root = tmp_path
    source = demo_bundle("AAPL")
    real_days = set(
        load_calendar(
            source.instrument, source.bars[-25].session_date, source.bars[-1].session_date
        ).dates
    )
    seven = tuple(bar for bar in source.bars if bar.session_date in real_days)[-7:]
    limits = [(100, 101), (104, 110), (105, 108), (104, 109), (108, 121), (115, 120), (117, 126)]
    base = tuple(
        bar.model_copy(
            update={"low": lo, "high": hi, "open": (lo + hi) / 2, "close": (lo + hi) / 2}
        )
        for bar, (lo, hi) in zip(seven, limits, strict=True)
    )
    endpoints = [bar for i, bar in enumerate(base) if i != 2]
    days = tuple(bar.session_date for bar in base)
    adverse = (*base[:2], base[2].model_copy(update={"high": 112}), *base[3:])
    variants = {
        "good": (base, days),
        "adverse": (adverse, days),
        "missing_declared": (tuple(endpoints), days),
        "missing_undeclared": (tuple(endpoints), tuple(bar.session_date for bar in endpoints)),
    }
    cache = root / "cache"
    store = SnapshotStore(cache)
    cases = []
    for key, (bars, sessions) in variants.items():
        bundle = MarketDataBundle.model_validate(
            source.model_dump()
            | {
                "bars": bars,
                "raw_bars": bars,
                "sessions": sessions,
                "as_of": bars[-1].usable_at,
                "provenance": source.provenance.model_copy(
                    update={"basis_date": bars[-1].session_date}
                ),
            }
        )
        cases.append(
            {
                "case_id": key,
                "timeframe": "1d",
                "symbol": "AAPL",
                "decision_date": str(days[-1]),
                "source_snapshot_id": store.save(bundle),
                "endpoints": [
                    {
                        "date": str(b.session_date),
                        "kind": "LOW" if i % 2 == 0 else "HIGH",
                        "price": b.low if i % 2 == 0 else b.high,
                    }
                    for i, b in enumerate(endpoints)
                ],
            }
        )
    holiday_days = (date(2024, 1, 12), date(2024, 1, 15), date(2024, 1, 16))
    holiday_bars = tuple(bar for bar in source.bars if bar.session_date in holiday_days)
    holiday_snapshot = MarketDataBundle.model_validate(
        source.model_dump()
        | {
            "bars": holiday_bars,
            "raw_bars": holiday_bars,
            "sessions": holiday_days,
            "as_of": holiday_bars[-1].usable_at,
            "provenance": source.provenance.model_copy(update={"basis_date": holiday_days[-1]}),
        }
    )
    cases.append(
        {
            "case_id": "extra_holiday",
            "timeframe": "1d",
            "symbol": "AAPL",
            "decision_date": str(holiday_days[-1]),
            "source_snapshot_id": store.save(holiday_snapshot),
            "endpoints": [
                {"date": str(holiday_days[0]), "kind": "LOW", "price": holiday_bars[0].low},
                {"date": str(holiday_days[-1]), "kind": "HIGH", "price": holiday_bars[-1].high},
            ],
        }
    )
    (root / "cases.json").write_text(canonical_json({"cases": cases}))
    report = run(root / "cases.json", cache, root / "report.json")
    results = {
        row["case_id"]: (row["status"], row["templates"].get("IMPULSE", {}).get("status"))
        for row in report["reviews"]
    }
    assert results == {
        "good": ("PASS", "PASS"),
        "adverse": ("FAIL", None),
        "missing_declared": ("PENDING", None),
        "missing_undeclared": ("PENDING", None),
        "extra_holiday": ("PENDING", None),
    }


def test_live_legacy_settlement_cannot_look_before_publication(tmp_path, issued_path):  # noqa: F811
    root = tmp_path
    source_for, rows, _, options, split = issued_path
    prefix = source_for(rows[:split])
    pre_issuance = Bar.model_validate(
        rows[split].model_dump() | {"open": 120, "close": 120, "high": 121, "low": 98}
    )
    readable = pre_issuance.end_at + timedelta(minutes=4)
    now = readable

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    req = AnalysisRequest(symbol="SPX", as_of=prefix.as_of, evidence_as_of=prefix.as_of)
    with patch("elliottwaver.brief.datetime", Clock):
        run = build_brief(
            req,
            prefix,
            Settings(**options),
            include_weekly=False,
            check_windows=False,
            outlook_issued_at=readable,
        )
    assert run.brief.outlook.periods[0].start_at > readable
    report = publish_brief(run, root, formats=(), clock=lambda: readable)
    assert read_issuance(report, run.brief) == readable
    source = source_for((*rows[:split], pre_issuance))
    db = SettlementStore(root / "db")
    db.register_brief(run.brief, report)
    now = readable + timedelta(minutes=1)
    with patch("elliottwaver.settlement.datetime", Clock):
        outcomes = db.settle_brief(run.brief, report, source)
    selected = {
        row["event_id"]: (
            row["latest"]["outcome"],
            row["latest"]["session"],
            row["latest"]["status"],
        )
        for row in outcomes
        if row["scope"] == run.brief.outlook.cases[0].scenario_id
    }
    assert selected["OUTLOOK_TARGET_FIRST_5D_V1"][0] == "RIGHT_CENSORED"
    assert selected["TARGET_FIRST_20D_V1"] == (
        "INCOMPLETE_DATA",
        str(pre_issuance.session_date),
        "INCOMPLETE_DATA",
    )


def test_live_legacy_close_requires_exact_session_and_receipt():
    base = demo_bundle("AAPL")
    decision, original = base.bars[-3:-1]
    session = load_calendar(base.instrument, decision.session_date, original.session_date).session(
        original.session_date
    )
    quote = original.model_copy(
        update={
            "open": 110,
            "close": 110,
            "high": 110,
            "low": 110,
            "range_source": "CLOSE_ONLY",
            "observed_at": session.close_at,
        }
    )
    receipt = session.close_at + timedelta(seconds=7)
    raw = quote.model_copy(update={"observed_at": receipt})
    source = base.model_copy(
        update={
            "bars": (quote,),
            "raw_bars": (raw,),
            "as_of": session.close_at,
            "provenance": base.provenance.model_copy(update={"basis_date": original.session_date}),
        }
    )
    for readable, cutoff, expected in (
        (None, receipt, "RIGHT_CENSORED"),
        (session.open_at, receipt - timedelta(microseconds=1), "RIGHT_CENSORED"),
        (session.open_at, receipt, "UP"),
        (session.open_at + timedelta(microseconds=1), receipt, "INCOMPLETE_DATA"),
    ):
        window = live_legacy_window(
            source,
            decision.session_date,
            1,
            readable_at=readable,
            issuance_dates=(original.session_date,),
            outcome_as_of=cutoff,
        )
        assert close_band(window, 100, 5, 1).status == expected
        if expected == "UP":
            assert window.close_bar(1).usable_at == receipt
