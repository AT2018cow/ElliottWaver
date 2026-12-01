import json
from datetime import date, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
import test_hierarchical_engine as fixture
from conftest import make_bar
from test_engine import _triangle_child_fixture

from elliottwaver.brief import build_brief
from elliottwaver.config import SearchConfig, Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import SINA_AUCTION_PROFILE, background_bundle, intraday_windows
from elliottwaver.data.quality import missing_intervals, proof_gap_times
from elliottwaver.data.resample import weekly_bars
from elliottwaver.data.router import route_symbol
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.engine.hierarchical import has_verified_structure
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.intraday_link import _intraday_rows
from elliottwaver.engine.matcher import search
from elliottwaver.engine.period_evidence import period_price_proof
from elliottwaver.engine.span_selector import select_anchor_details
from elliottwaver.engine.subwaves import certify_subwaves
from elliottwaver.engine.timeframe_link import link_timeframes
from elliottwaver.engine.zigzag import ZigZagResult, extract
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle, Provenance
from elliottwaver.schemas.wave import ScoreBreakdown, WaveLabel, WaveScenario, WaveStructure
from elliottwaver.service import AnalysisService, prepare_bundle


def test_cross_period_sources_match_verified_assets():
    def WithAsset(bundle, asset):
        return MarketDataBundle.model_validate(
            bundle.model_copy(
                update={
                    "instrument": bundle.instrument.model_copy(
                        update={
                            "instrument_id": "alpaca:" + asset,
                            "identity_verified": True,
                        }
                    ),
                    "provenance": bundle.provenance.model_copy(
                        update={"provider": "alpaca", "asset_id": asset}
                    ),
                }
            )
        )

    def run(weekly_asset, daily_asset):
        def exact(dctx, daily, wctx, weekly, **kwargs):
            return link_timeframes(
                dctx, WithAsset(daily, daily_asset), wctx, WithAsset(weekly, weekly_asset), **kwargs
            )

        with patch.object(fixture, "link_timeframes", side_effect=exact):
            relations = fixture._link_contexts(classical=True, depth=0)
        return [
            (x.status, x.relation, x.relative_degree.levels if x.relative_degree else None)
            for x in relations
            if x.parent_wave_label == "1" and x.daily_scenario_id
        ]

    same = run("asset-a", "asset-a")
    different = run("asset-a", "asset-b")
    assert ("VERIFIED", "EXACT_LEG", 1) in same
    assert not any(value[0] == "VERIFIED" for value in different)


def test_macro_anchor_receipt_and_weekly_anchor_isolation():
    source = demo_bundle("AAPL")
    original = tuple(b.model_copy(update={"observed_at": b.usable_at}) for b in source.bars)
    source = MarketDataBundle.model_validate(
        source.model_copy(update={"bars": original, "raw_bars": original})
    )
    settings = Settings(
        analysis={"engine_profile": "classical_v1", "macro_scale": 0.35, "min_anchor_bars": 6},
        search={"max_expansions": 300},
    )
    market = source.as_of
    week = weekly_bars(original, source.sessions)
    zz = extract(week, calculate(week).atr, 0.35, source.instrument.tick_size)
    req = AnalysisRequest(symbol="AAPL", as_of=market, evidence_as_of=market)
    baseline = select_anchor_details(prepare_bundle(req, source), req, settings.analysis)[0]
    anchor = next(a for a in reversed(baseline) if a.origin.startswith("MACRO"))
    pivot = next(
        p
        for p in zz.confirmed
        if anchor.confirmed_at == p.confirmed_at
        and week[p.index].start_at <= anchor.at < week[p.index].end_at
    )
    conf_bar = next(b for b in week if b.bar_id == pivot.confirmed_bar_id)
    i = next(i for i, b in enumerate(original) if b.end_at == conf_bar.end_at)
    original = original[: i + 1]
    market = original[-1].usable_at
    source = MarketDataBundle.model_validate(
        source.model_copy(
            update={
                "bars": original,
                "raw_bars": original,
                "as_of": market,
                "provenance": source.provenance.model_copy(
                    update={
                        "basis_date": original[-1].session_date,
                        "requested_end": original[-1].session_date,
                    }
                ),
            }
        )
    )
    req = AnalysisRequest(symbol="AAPL", as_of=market, evidence_as_of=market)
    assert anchor in select_anchor_details(prepare_bundle(req, source), req, settings.analysis)[0]
    late = market + timedelta(minutes=8)
    delayed = (
        *original[:i],
        original[i].model_copy(update={"observed_at": late}),
        *original[i + 1 :],
    )
    delayed_source = MarketDataBundle.model_validate(
        source.model_copy(update={"raw_bars": delayed})
    )
    early = prepare_bundle(req, delayed_source)
    assert original[i].start_at not in {b.start_at for b in early.raw_bars}
    assert not any(
        a.at == anchor.at and a.confirmed_at == anchor.confirmed_at
        for a in select_anchor_details(early, req, settings.analysis)[0]
    )
    later_req = req.model_copy(update={"evidence_as_of": late})
    later = AnalysisService(settings).analyze_with_context(
        later_req, prepare_bundle(later_req, delayed_source)
    )
    confirmed = next(a for a in later.anchors if a.at == anchor.at and a.origin == anchor.origin)
    assert confirmed.confirmed_at == late
    assert conf_bar.usable_at < late

    long_week = demo_bundle("AAPL", timeframe="1w")
    long_days = long_week.daily_context
    source = MarketDataBundle(
        instrument=long_week.instrument,
        as_of=long_days[-1].usable_at,
        bars=long_days,
        raw_bars=long_days,
        sessions=long_week.sessions,
        provenance=long_week.provenance.model_copy(
            update={"basis_date": long_days[-1].session_date}
        ),
    )
    anchor_bar = next(
        b for b in long_days[-60:] if b.start_at not in {w.start_at for w in long_week.bars}
    )
    req_none = AnalysisRequest(symbol="AAPL", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    req_date = req_none.model_copy(update={"anchor": anchor_bar.session_date})
    req_time = req_none.model_copy(update={"anchor_at": anchor_bar.start_at})
    for selected in (req_date, req_time):
        main = build_brief(selected, source, settings, include_weekly=False, check_windows=False)
        combined = build_brief(selected, source, settings, include_weekly=True, check_windows=False)
        assert combined.brief.weekly is not None
        assert combined.result.result_digest == main.result.result_digest


def test_subwave_depth_is_witnessed_and_validated():
    bars, parent, inner, _ = _triangle_child_fixture("five_zigzags")
    first = certify_subwaves(parent, [ZigZagResult(inner, None)], [2.4], 1, bars)
    second = certify_subwaves(parent, [ZigZagResult(inner, None)], [2.4], 2, bars)
    assert {e.pattern for e in first.evidence} == {"ZIGZAG_ABC"}
    assert (first.fit, second.fit, first.status, second.status) == (
        1.0,
        0.0,
        "VERIFIED",
        "UNVERIFIED",
    )
    assert first.depth == second.depth == 1
    assert all(row.depth == 1 for row in second.evidence)

    source = demo_bundle("AAPL")
    settings = Settings(
        analysis={"engine_profile": "classical_v1", "top_k": 20}, search={"max_expansions": 2000}
    )
    result = AnalysisService(settings).analyze_bundle(
        AnalysisRequest(symbol="AAPL", as_of=source.as_of, mode="FROZEN_DATA_REPLAY"), source
    )
    candidate = next(
        row
        for row in result.scenarios
        if row.pattern_type == "IMPULSE"
        and row.stage == "COMPLETE"
        and row.structure.status == "PENDING"
        and len(row.structure.nodes) == 1
    )
    tree = candidate.structure
    assert not has_verified_structure(tree, 2, classical=True)
    # Simulate a faulty producer assigning the wrong summarizing status. Nothing
    # about the raw structure/evidence is replaced or added.
    payload = tree.model_dump(mode="json")
    for entry in (payload, payload["nodes"][0]):
        entry.update(status="VERIFIED", requested_depth=2, verified_depth=2)
    assert not has_verified_structure(
        tree.model_copy(update={"verified_depth": 2, "status": "VERIFIED"}), 2, classical=True
    )
    with pytest.raises(ValueError, match="Verified wave depth"):
        WaveStructure.model_validate_json(json.dumps(payload))


def test_only_registered_sina_auction_slots_can_be_empty():
    inst = route_symbol("600519.SH")
    day = date(2024, 6, 3)
    cal = load_calendar(inst, day, day)
    session = cal.session(day)
    bars = tuple(
        Bar(
            start_at=a,
            end_at=b,
            session_date=day,
            observed_at=b,
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.0,
            volume=1.0,
        )
        for a, b in intraday_windows(session, 1, auction_sparse=True)
    )
    meta = Provenance(
        provider="sina",
        feed="sina",
        adjustment="none",
        price_coordinate_id="fixture",
        basis_date=day,
        session_profile=SINA_AUCTION_PROFILE,
        calendar_version=cal.version,
        fetched_at=session.close_at,
        requested_start=day,
        requested_end=day,
    )
    child = MarketDataBundle(
        instrument=inst,
        as_of=session.close_at,
        timeframe="1m",
        bars=bars,
        raw_bars=bars,
        sessions=(day,),
        provenance=meta,
        expected_bar_starts=tuple(b.start_at for b in bars),
    )
    parent = background_bundle(child, "5m", as_of=child.as_of)
    assert len(child.bars) == 238 and len(parent.bars) == 48
    assert not missing_intervals(child) and not missing_intervals(parent)
    row = _intraday_rows(parent, child)
    assert row(len(parent.bars) - 2) and row(len(parent.bars) - 1)
    idx = len(parent.bars) - 1
    parent_tail = parent.bars[idx]
    correct_group = tuple(
        i for i, b in enumerate(bars) if parent_tail.start_at <= b.start_at < parent_tail.end_at
    )
    slots = [
        bars[i].start_at.astimezone(ZoneInfo(inst.timezone)).strftime("%H:%M")
        for i in correct_group
    ]
    assert slots == ["14:55", "14:56", "14:59"] and parent_tail.volume == 3
    good = period_price_proof(
        parent,
        child,
        idx,
        correct_group,
        aligned=child.bars,
        scale=1.0,
        as_of=child.as_of,
        live=True,
    )
    bad = period_price_proof(
        parent, child, idx, row(idx), aligned=child.bars, scale=1.0, as_of=child.as_of, live=True
    )
    assert good == (None, session.close_at) and bad == good

    missing = tuple(bar for i, bar in enumerate(bars) if i != correct_group[1])
    short = child.model_copy(update={"bars": missing, "raw_bars": missing})
    assert not _intraday_rows(parent, short)(idx)
    other = child.model_copy(update={"provenance": meta.model_copy(update={"feed": "not-sina"})})
    assert not _intraday_rows(parent, other)(idx)


def test_diagonal_overlap_disclaims_missing_wicks():
    tape = [110, 100, 150, 128, 135, 140, 146, 157, 166, 161, 154, 151, 151.5, 171, 155]
    full = tuple(make_bar(i, x, low=149 if i == 10 else None) for i, x in enumerate(tape))
    rows = full[:10] + full[11:]
    base = demo_bundle("AAPL")
    bundle = MarketDataBundle(
        instrument=base.instrument,
        bars=rows,
        raw_bars=rows,
        as_of=rows[-1].usable_at,
        sessions=tuple(bar.session_date for bar in full),
        provenance=base.provenance.model_copy(update={"basis_date": rows[-1].session_date}),
    )
    assert missing_intervals(bundle) == (full[10].session_date,)
    zig = extract(rows, (1.0,) * len(rows), 1)
    candidates, work = search(
        rows,
        (zig,),
        (rows[1].start_at,),
        SearchConfig(max_expansions=10_000, beam_width=2),
        exact_anchor=True,
        advanced=True,
        classical_as_of=bundle.as_of,
        evidence_bars=rows,
        gaps=proof_gap_times(bundle),
    )
    candidate = next(
        c
        for c in candidates
        if c.stage == "COMPLETE"
        and c.template.name == "DIAGONAL"
        and tuple(p.price for p in c.points) == (100, 150, 128, 166, 151, 171)
    )
    assert not work.truncated
    rules = {rule.rule_id: rule.status for rule in candidate.rules}
    assert (rules["SEGMENT_EXTREMA_4"], rules["W4_NO_FULL_RETRACE"]) == ("PENDING", "PENDING")
    scenario = WaveScenario(
        scenario_id=candidate.key,
        name="synthetic",
        pattern_type=candidate.template.name,
        pattern_direction="UP",
        stage=candidate.stage,
        next_leg_bias="UNKNOWN",
        completed_waves=tuple(
            WaveLabel(label=label, pivot=p)
            for label, p in zip(candidate.template.labels, candidate.points, strict=True)
        ),
        developing_tip=candidate.tip,
        rules=candidate.rules,
        score=ScoreBreakdown(quality_score=0, fit_score=0, coverage=0, evidence=()),
    )
    g = build_classical_guidance(scenario, bundle, as_of=bundle.as_of)
    values = [(r.method, r.status, r.value) for r in g.observations if r.clause == "G02"]
    assert ("diagonal_overlap_wick", "UNAVAILABLE", None) in values
    assert (min(b.low for b in full[9:12]) - 150) == -1
