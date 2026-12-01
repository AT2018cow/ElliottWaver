from datetime import timedelta

import pytest
from test_index_context import child_bundle, daily, trigger_fixture  # noqa: F401
from test_index_plans import origin, projected, subsequent  # noqa: F401

from elliottwaver.brief import build_brief
from elliottwaver.config import IndexGuidanceConfig, Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.index_context import build_market_context
from elliottwaver.index_guidance import build_index_guidance, observe_plan
from elliottwaver.index_intraday import build_intraday_tracking
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle
from elliottwaver.service import prepare_bundle
from elliottwaver.util import digest


def test_plan_needs_complete_exchange_session(origin):  # noqa: F811
    plan = projected(origin).index_guidance.tracks[0].plan
    single = subsequent(origin, plan, [(97, 103, 101)])
    original = single.bars[-1]
    assert observe_plan(plan, single)[0].state == "TRIGGERED"
    early = original.start_at + timedelta(hours=2)
    short = Bar.model_validate(
        original.model_dump()
        | {
            "end_at": early,
            "available_at": early,
            "observed_at": early,
        }
    )
    for analysis, raw in ((original, short), (short, short)):
        if analysis.end_at != raw.end_at:
            # The bundle contract already rejects temporal disagreement.
            with pytest.raises(ValueError):
                MarketDataBundle.model_validate(
                    single.model_dump()
                    | {
                        "bars": (*single.bars[:-1], analysis),
                        "raw_bars": (*single.raw_bars[:-1], raw),
                    }
                )
            continue
        truncated = MarketDataBundle.model_validate(
            single.model_dump()
            | {"bars": (*single.bars[:-1], analysis), "raw_bars": (*single.raw_bars[:-1], raw)}
        )
        observation, events = observe_plan(plan, truncated)
        assert observation.activation_at is None
        assert not any(event.to_state == "TRIGGERED" for event in events)


def test_live_initial_next_price_is_not_visible_before_pair_receipt(origin):  # noqa: F811
    brief = projected(origin)
    plan = brief.index_guidance.tracks[0].plan
    scenario = next(s for s in origin.qualified if s.scenario_id == plan.scenario_id)
    confirmed_at = plan.confirmation.confirmed_at
    i = next(
        i
        for i, b in enumerate(origin.prepared.bars)
        if b.usable_at > confirmed_at and b.end_at > confirmed_at
    )
    bars = tuple(b.model_copy(update={"observed_at": b.usable_at}) for b in origin.prepared.bars)
    cutoff = origin.prepared.as_of + timedelta(minutes=10)
    late = bars[i].usable_at + timedelta(minutes=5)
    assert late <= cutoff
    for raw_at in (bars[i].usable_at, late):
        raw = (*bars[:i], bars[i].model_copy(update={"observed_at": raw_at}), *bars[i + 1 :])
        bundle = MarketDataBundle.model_validate(
            origin.prepared.model_dump()
            | {
                "bars": bars,
                "raw_bars": raw,
            }
        )
        live = brief.model_copy(update={"mode": "LIVE", "evidence_as_of": cutoff})
        guidance = build_index_guidance(
            live, bundle, (scenario,), [2.0] * len(bars), IndexGuidanceConfig()
        )
        price = guidance.tracks[0].observation.next_index_price
        assert price.bar_id == raw[i].bar_id and price.available_at == raw_at


def test_intraday_witness_cannot_use_prices_inconsistent_with_its_raw_bar(daily):  # noqa: F811
    child, brief, origins = trigger_fixture(daily)
    child = child_bundle(daily, child.bars[:6])
    brief = brief.model_copy(update={"as_of": child.as_of})
    miss = Bar.model_validate(
        child.bars[-1].model_dump()
        | {
            "open": 99,
            "high": 99.5,
            "low": 98,
            "close": 99,
        }
    )
    raw_miss = (*child.raw_bars[:-1], miss)
    request = AnalysisRequest(
        symbol="SPX", timeframe="15m", as_of=child.as_of, mode="FROZEN_DATA_REPLAY"
    )
    for bars, raw, expected in (
        (child.bars, child.raw_bars, "TRIGGERED"),
        (child.bars, raw_miss, "PRICE_BASIS_UNVERIFIED"),
        (raw_miss, raw_miss, "WAITING"),
    ):
        source = MarketDataBundle.model_validate(
            child.model_dump() | {"bars": bars, "raw_bars": raw}
        )
        tracking = build_intraday_tracking(
            brief, prepare_bundle(request, source), daily.brief, origins, IndexGuidanceConfig()
        )
        track = tracking.tracks[0]
        if expected == "PRICE_BASIS_UNVERIFIED":
            assert track.status == expected and not track.variants
            continue
        variant = track.variants[1]
        assert variant.status == expected
        if expected != "TRIGGERED":
            assert variant.raw_bar_id is None


def test_live_optional_reference_uses_actual_raw_receipt(daily):  # noqa: F811
    main = daily.prepared
    ref = demo_bundle("NDX")
    now, cutoff = main.as_of, main.as_of + timedelta(minutes=2)
    common = tuple(b.model_copy(update={"observed_at": b.usable_at}) for b in main.bars)
    main = main.model_copy(update={"bars": common, "raw_bars": common})
    live = daily.brief.model_copy(update={"mode": "LIVE", "as_of": now, "evidence_as_of": cutoff})
    for at, status in ((cutoff, "AVAILABLE"), (cutoff + timedelta(seconds=1), "STALE_REFERENCE")):
        raw = (*common[:-1], common[-1].model_copy(update={"observed_at": at}))
        reference = MarketDataBundle.model_validate(
            ref.model_dump()
            | {
                "bars": common,
                "raw_bars": raw,
                "as_of": now,
                "sessions": main.sessions,
                "provenance": ref.provenance.model_copy(
                    update={"basis_date": common[-1].session_date}
                ),
            }
        )
        context = build_market_context(
            live, main, IndexGuidanceConfig(), reference=reference, reference_symbol="NDX"
        )
        assert context.reference.status == status
        if status == "STALE_REFERENCE":
            assert context.reference.spread_pp is None


def test_numeric_strings_do_not_disable_the_whole_brief(approved_model):
    source = demo_bundle("AAPL")
    req = AnalysisRequest(symbol="AAPL", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    valid = approved_model(name="numeric")
    approved = build_brief(
        req, source, Settings(), models=(valid,), include_weekly=False, check_windows=False
    ).brief
    assert approved.forecast_status == "APPROVED"
    old = approved_model(name="numeric-string")
    event = old["models"]["CLOSE_BAND_5D_V1"]
    event["mean"] = list(map(str, event["mean"]))
    old.pop("model_id")
    old["model_id"] = digest(old)
    actual = build_brief(
        req, source, Settings(), models=(old,), include_weekly=False, check_windows=False
    ).brief
    assert actual.cards == approved.cards
    assert actual.forecast_status != "APPROVED" and not actual.forecasts
    assert "MODEL_INVALID" in {issue.code for issue in actual.issues}
