"""Build the one-page close brief from an already prepared analysis."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from elliottwaver.brief_grouping import grouping_followups
from elliottwaver.brief_reading import make_reading, observation_references
from elliottwaver.data.adjustment import adjust_from_issuance, provider_price_scale
from elliottwaver.data.calendar import (
    load_calendar,
    session_date_at,
    snapshot_buffer_minutes,
    week_key,
)
from elliottwaver.data.periods import (
    as_weekly,
    available_pairs,
    background_bundle,
    coherent_bar_prices,
    covers_daily_session,
    intraday_gap_bounds,
)
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.us_coverage import us_coverage
from elliottwaver.data.us_index_series import qualified_archived_index
from elliottwaver.data.us_market_evidence import select_official_close
from elliottwaver.engine.classical_guidance import (
    attach_period_b_triangle_ratios,
    attach_period_diagonal_retracement,
    attach_period_ending_guidance,
    attach_period_triangle_thrust,
    attach_period_wave_multiples,
)
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.intraday_link import link_intraday_timeframes
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.structure_identity import (
    classical_partition,
    classical_partition_conflict,
    classical_roles,
    classical_root_subtype,
    compare_plan_structure,
    distinct_structure_ranks,
    plan_structure_evidence,
)
from elliottwaver.engine.structure_identity import (
    count_key as _count_key,
)
from elliottwaver.engine.structure_identity import (
    structure_key as _structure_key,
)
from elliottwaver.engine.target_confluence import attach_period_target_confluence
from elliottwaver.engine.timeframe_link import link_timeframes
from elliottwaver.errors import DataError
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.evaluation.outcomes import (
    outcome_window,
    period_dates,
    scheduled_dates,
    scoped_following_periods,
    target_hit,
)
from elliottwaver.forecast import forecast_market_evidence, forecasts_for_brief
from elliottwaver.index_guidance import (
    build_index_guidance,
    compare_qualified_counts,
    reconcile_index_guidance,
)
from elliottwaver.index_observations import issue_decision, reconcile_watches
from elliottwaver.leg_review import initial_review
from elliottwaver.outlook import build_outlook
from elliottwaver.schemas.brief import (
    Brief,
    BriefAnchor,
    BriefCard,
    BriefCrossTimeframe,
    BriefIssue,
    BriefPeriod,
    BriefPrevious,
    BriefReading,
    BriefWindow,
    BriefWindowComparison,
    DecisionCount,
    GroupingAlternative,
    GroupingFollowup,
    GroupingReading,
    USCoreCloseView,
    WindowParticipant,
    forecast_message,
)
from elliottwaver.schemas.index_plan import PublishedEquityLifecycle
from elliottwaver.schemas.leg_check import LegReview
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.wave import AnalysisResult, LevelCondition, PivotPoint, WaveScenario
from elliottwaver.schemas.wave_evidence import CountAssessment
from elliottwaver.service import AnalysisService, engine_rules_version, prepare_bundle
from elliottwaver.util import digest
from elliottwaver.wave_history import update_history
from elliottwaver.wave_review import review_pool

_CODE = re.compile(r"^[A-Z][A-Z0-9_]+$")


@dataclass(frozen=True)
class BriefRun:
    brief: Brief
    result: AnalysisResult
    prepared: MarketDataBundle
    source: MarketDataBundle
    weekly_result: AnalysisResult | None = None
    weekly_prepared: MarketDataBundle | None = None
    alternate_result: AnalysisResult | None = None
    alternate_prepared: MarketDataBundle | None = None
    qualified: tuple[WaveScenario, ...] = ()
    ranked_before_display: tuple[WaveScenario, ...] = ()
    assessments: tuple[CountAssessment, ...] = ()
    recap_legs: LegReview | None = None
    evidence_buffer: int = 15
    prior_pool_config_hashes: frozenset[str] = frozenset()
    background_prepared: MarketDataBundle | None = None


def _difference(primary: WaveScenario, alternate: WaveScenario) -> str:
    if primary.pattern_direction != alternate.pattern_direction:
        return "方向不同"
    if (primary.pattern_type, primary.stage) != (
        alternate.pattern_type,
        alternate.stage,
    ):
        return (
            f"模板/阶段不同：{primary.pattern_type}/{primary.stage} "
            f"vs {alternate.pattern_type}/{alternate.stage}"
        )
    for left, right in zip(primary.completed_waves, alternate.completed_waves, strict=False):
        if (left.label, left.pivot.kind, left.pivot.extreme_bar_id) != (
            right.label,
            right.pivot.kind,
            right.pivot.extreme_bar_id,
        ):
            return (
                f"首个不同端点在 {left.pivot.extreme_at.date()} vs {right.pivot.extreme_at.date()}"
            )
    if len(primary.completed_waves) != len(alternate.completed_waves):
        return "已完成端点数不同"
    if primary.structure and primary.structure.version == "classical_structure_v1":
        if primary.variant != alternate.variant or classical_root_subtype(
            primary.structure
        ) != classical_root_subtype(alternate.structure):
            return "正统端点相同，形态亚型不同"
        if classical_partition(primary.structure) != classical_partition(alternate.structure):
            return "正统端点相同，已证子浪不同"
        if classical_roles(primary.parent_options) != classical_roles(alternate.parent_options):
            return "正统端点相同，已证父位不同"
    return "结构相同"


def _card(
    scenario: WaveScenario,
    *,
    rank: int,
    role: str,
    difference: str,
    structure_key: str,
    count_key: str | None = None,
) -> BriefCard:
    return BriefCard(
        scenario_id=scenario.scenario_id,
        original_rank=rank,
        structure_key=structure_key,
        count_key=count_key,
        role=role,
        difference=difference,
        name=scenario.name,
        pattern_type=scenario.pattern_type,
        variant=scenario.variant,
        pattern_direction=scenario.pattern_direction,
        next_leg_bias=scenario.next_leg_bias,
        stage=scenario.stage,
        degree=scenario.degree,
        degree_estimate=scenario.degree_estimate,
        parent_context=scenario.parent_context,
        parent_pattern=scenario.parent_pattern,
        parent_degree=scenario.parent_degree,
        parent_wave_label=scenario.parent_wave_label,
        parent_options=scenario.parent_options,
        subwave_status=scenario.subwave_status,
        quality_score=scenario.score.quality_score,
        appearance_rank_bonus=scenario.score.appearance_rank_bonus,
        coverage=scenario.score.coverage,
        relative_weight=scenario.relative_weight,
        conditions=scenario.conditions,
        target_zones=scenario.target_zones,
        warnings=scenario.warnings,
        structure=scenario.structure,
        classical_guidance=scenario.classical_guidance,
    )


def _select_cards(result: AnalysisResult, prepared: MarketDataBundle) -> tuple[BriefCard, ...]:
    if not result.scenarios:
        return ()
    primary = result.scenarios[0]
    classical = (
        primary.structure is not None and primary.structure.version == "classical_structure_v1"
    )
    selected = distinct_structure_ranks(result.scenarios, prepared, same_degree=not classical)
    cards = []
    for rank, key in selected.items():
        scenario = result.scenarios[rank - 1]
        cards.append(
            _card(
                scenario,
                rank=rank,
                role="PRIMARY" if rank == 1 else "ALTERNATE",
                difference="主选" if rank == 1 else _difference(primary, scenario),
                structure_key=key,
                count_key=_count_key(
                    scenario, prepared, result.instrument.canonical_symbol, result.timeframe
                )
                if scenario.structure and scenario.structure.version == "classical_structure_v1"
                else None,
            )
        )
    return tuple(cards)


def _decision_counts(request, context, prepared, source, brief, buffer, competition):
    pool = context.qualified
    ranks = distinct_structure_ranks(pool, prepared)
    for witness in (competition.opposing, competition.unresolved):
        if witness and witness.rank not in ranks:
            row = pool[witness.rank - 1]
            ranks[witness.rank] = _structure_key(row, prepared, brief.symbol, brief.timeframe)
    cards = []
    for rank in sorted(ranks):
        row = pool[rank - 1]
        cards.append(
            _card(
                row,
                rank=rank,
                role="PRIMARY" if rank == 1 else "ALTERNATE",
                difference="主选" if rank == 1 else _difference(pool[0], row),
                structure_key=ranks[rank],
            )
        )
    refs = (
        observation_references(
            request, context.result, prepared, source, buffer, tuple(cards), context.projections
        )
        if brief.reading.market.state == "CHECKED"
        else ()
    )
    return tuple(
        DecisionCount(
            scenario_id=c.scenario_id,
            structure_key=c.structure_key,
            rank=c.original_rank,
            pattern=c.pattern_type,
            stage=c.stage,
            direction=c.next_leg_bias,
            proof=c.structure.status if c.structure else None,
            root_witnesses=tuple(
                (point.bar_id, point.raw_confirmation_bar_id)
                for node in c.structure.nodes
                if node.node_id == c.structure.root_id
                for point in node.points
                if point.pivot.state in {"CONFIRMED", "SEED"}
            )
            if c.structure
            else (),
            references=tuple(r for r in refs if r.scenario_id == c.scenario_id),
        )
        for c in cards
    )


def _grouping_alternatives(
    result: AnalysisResult,
    prepared: MarketDataBundle,
    qualified: tuple[WaveScenario, ...],
) -> tuple[GroupingAlternative, ...]:
    """Join exact extremes, not prices that happen to be equal on different bars."""
    # A previously issued grouping can decide whether today's primary was an
    # existing alternate. Keep that history independent of the reader's display limit.
    motive_candidates = (
        qualified[:20]
        if (
            prepared.instrument.asset_type == "INDEX"
            or prepared.instrument.us_equity_calendar is not None
        )
        and result.timeframe == "1d"
        else result.scenarios
    )
    ranks = {item.scenario_id: i for i, item in enumerate(motive_candidates, 1)}

    def usable(item: WaveScenario) -> bool:
        return bool(
            item.structure
            and item.structure.version == "classical_structure_v1"
            and item.structure.status != "REJECTED"
            and item.conditions
            and not any(rule.status == "FAIL" for rule in item.rules)
        )

    def extreme(point: PivotPoint):
        return (
            point.index,
            point.extreme_bar_id,
            point.extreme_at,
            point.kind,
            point.price,
        )

    tips = {}
    for item in motive_candidates:
        if (
            item.pattern_type == "IMPULSE"
            and item.stage in {"W3_DEVELOPING", "W5_DEVELOPING"}
            and item.developing_tip.state == "DEVELOPING"
            and usable(item)
        ):
            tips.setdefault(extreme(item.developing_tip), []).append(item)
    if not tips:
        return ()

    def reading(item: WaveScenario, point: PivotPoint):
        symbol, timeframe = result.instrument.canonical_symbol, result.timeframe
        count_key = _count_key(item, prepared, symbol, timeframe)
        return GroupingReading(
            scenario_id=item.scenario_id,
            count_key=count_key,
            structure_key=_structure_key(item, prepared, symbol, timeframe),
            structure_evidence=plan_structure_evidence(
                count_key, item.variant, item.structure, item.parent_options
            ),
            original_rank=ranks.get(item.scenario_id),
            pattern_type=item.pattern_type,
            stage=item.stage,
            proof_status=item.structure.status,
            fixed_waves=item.completed_waves,
            shared_point=point,
            conditions=item.conditions,
        )

    matches = {}
    for flat in qualified:
        if (
            flat.pattern_type != "FLAT"
            or flat.stage != "C_DEVELOPING"
            or len(flat.completed_waves) != 3
        ):
            continue
        origin, a, b = flat.completed_waves
        endpoint = b.pivot
        if endpoint.state != "CONFIRMED" or endpoint.confirmed_at is None:
            continue
        key = extreme(endpoint)
        if key not in tips or not usable(flat):
            continue
        for impulse in tips[key]:
            # Opposite directions and strict B overshoot. The complete A/B grouping
            # must sit inside the same still-developing motive leg.
            if (
                flat.pattern_direction == impulse.pattern_direction
                or not impulse.completed_waves[-1].pivot.index < origin.pivot.index < a.pivot.index
                or (endpoint.price - origin.pivot.price)
                * (1 if impulse.pattern_direction == "UP" else -1)
                <= 0
            ):
                continue
            # At the same tip, present the oldest eligible origin for the highest
            # ranked motive reading. A later nested fluctuation need not displace it.
            priority = (ranks[impulse.scenario_id], origin.pivot.index)
            if key not in matches or priority < matches[key][0]:
                matches[key] = priority, impulse, flat, endpoint
            break
    return tuple(
        GroupingAlternative(
            bar_id=prepared.raw_bars[endpoint.index].bar_id,
            extension=reading(impulse, impulse.developing_tip),
            flat=reading(flat, endpoint),
        )
        for _, impulse, flat, endpoint in sorted(matches.values(), key=lambda match: match[0])[:2]
    )


def _window(
    result: AnalysisResult, prepared: MarketDataBundle, details: tuple[BriefAnchor, ...]
) -> BriefWindow:
    anchors = result.diagnostics.anchors
    intraday = result.timeframe.endswith("m")
    anchor_times = tuple(detail.at for detail in details if detail.at)
    if intraday:
        start_at = min(anchor_times) if anchor_times else prepared.bars[0].start_at
        end_at = prepared.bars[-1].end_at
        start = session_date_at(prepared.instrument, start_at)
        end = prepared.bars[-1].session_date
        bar_count = sum(1 for bar in prepared.bars if start_at <= bar.start_at <= end_at)
    else:
        start_at = None
        end_at = None
        start = min(anchors) if anchors else prepared.bars[0].session_date
        end = result.market_asof
        bar_count = sum(1 for bar in prepared.bars if start <= bar.session_date <= end)
    primary_start = None
    if result.scenarios and result.scenarios[0].completed_waves:
        primary_start = prepared.bars[
            result.scenarios[0].completed_waves[0].pivot.index
        ].session_date
    return BriefWindow(
        start=start,
        end=end,
        bar_count=max(1, bar_count),
        anchors=tuple(anchors),
        anchor_details=details,
        anchor_times=anchor_times if intraday else (),
        start_at=start_at,
        end_at=end_at,
        fallback=any(warning.startswith("ANCHOR_FALLBACK") for warning in result.warnings),
        primary_pattern_start=primary_start,
    )


def _issues(result: AnalysisResult) -> tuple[BriefIssue, ...]:
    issues: list[BriefIssue] = []
    seen: set[tuple[str, str]] = set()

    def add(code: str, message: str, scope: str = "analysis") -> None:
        key = (code, message)
        if key in seen:
            return
        seen.add(key)
        issues.append(BriefIssue(code=code, scope=scope, message=message))

    for warning in result.warnings:
        code = warning.split(":", 1)[0].strip()
        if _CODE.match(code):
            message = (
                warning[len(code) + 1 :].strip() if warning.startswith(f"{code}:") else warning
            )
            add(code, message)
        else:
            add("ENGINE_WARNING", warning)
    if result.diagnostics.search_truncated:
        add("SEARCH_LIMITED", "搜索达到预算限制，候选枚举不完整", "search")
    if result.status == "UNCLEAR" and not result.scenarios:
        add("NO_QUALIFIED_CANDIDATE", "当前没有达到质量与证据门槛的候选", "analysis")
    if result.status == "INSUFFICIENT_DATA":
        add("INSUFFICIENT_DATA", "输入数据不足或存在未知缺口", "data")
    if result.status == "STALE_DATA":
        add("STALE_DATA", "输入快照未覆盖请求截止时刻", "data")
    return tuple(issues)


def _omitted_top_k(result: AnalysisResult, cards: tuple[BriefCard, ...]) -> dict:
    shown = {card.scenario_id for card in cards}
    omitted = [scenario for scenario in result.scenarios if scenario.scenario_id not in shown]
    return {
        "omitted_top_k_count": len(omitted),
        "omitted_top_k_weight": min(1.0, sum(scenario.relative_weight for scenario in omitted)),
    }


def _period(
    result: AnalysisResult, prepared: MarketDataBundle, details, reading: BriefReading | None = None
) -> BriefPeriod:
    cards = _select_cards(result, prepared)
    return BriefPeriod(
        timeframe=result.timeframe,
        status=result.status,
        market_asof=result.market_asof,
        input_snapshot_id=result.input_snapshot_id,
        result_digest=result.result_digest,
        price_coordinate_id=result.price_coordinate_id,
        window=_window(result, prepared, details),
        observation_scope=result.observation_scope,
        cards=cards,
        omitted_weight=result.omitted_weight,
        **_omitted_top_k(result, cards),
        issues=_issues(result),
        reading=reading,
    )


def _bias(result: AnalysisResult) -> str:
    if not result.scenarios:
        return "UNKNOWN"
    return result.scenarios[0].next_leg_bias


def _timeframe_label(value: str) -> str:
    return {
        "1m": "1分钟线",
        "5m": "5分钟线",
        "15m": "15分钟线",
        "30m": "30分钟线",
        "60m": "60分钟线",
        "1d": "日线",
        "1w": "周线",
    }.get(value, value)


def _cross_timeframe(
    primary: AnalysisResult,
    background: AnalysisResult | None,
    background_timeframe: str | None = None,
) -> BriefCrossTimeframe:
    primary_bias = _bias(primary)
    if background is None:
        reason = (
            "盘中周期暂未取得固定配对背景" if primary.timeframe.endswith("m") else "周线背景不可用"
        )
        return BriefCrossTimeframe(
            state="NOT_AVAILABLE",
            primary_bias=primary_bias,
            primary_market_asof=primary.market_asof,
            reason=reason,
        )
    background_bias = _bias(background)
    label = _timeframe_label(background_timeframe or background.timeframe)
    if primary.status != "OK" or background.status != "OK":
        state = "UNDETERMINED"
        reason = f"主周期状态 {primary.status}，{label}状态 {background.status}"
    elif primary_bias == "UNKNOWN" or background_bias == "UNKNOWN":
        state = "UNDETERMINED"
        reason = f"主周期或{label}没有明确的下一段方向"
    elif primary_bias == background_bias:
        state = "ALIGNED"
        reason = f"主周期与{label}下一段方向一致"
    else:
        state = "CONFLICT"
        reason = f"主周期与{label}下一段方向相反"
    if background_timeframe == "1w" or (
        background_timeframe is None and background.timeframe == "1w"
    ):
        return BriefCrossTimeframe(
            state=state,
            primary_bias=primary_bias,
            weekly_bias=background_bias,
            primary_market_asof=primary.market_asof,
            weekly_market_asof=background.market_asof,
            background_timeframe="1w",
            background_bias=background_bias,
            background_market_asof=background.market_asof,
            reason=reason,
        )
    return BriefCrossTimeframe(
        state=state,
        primary_bias=primary_bias,
        primary_market_asof=primary.market_asof,
        background_timeframe=background_timeframe or background.timeframe,
        background_bias=background_bias,
        background_market_asof=background.market_asof,
        reason=reason,
    )


def _window_comparison(
    request: AnalysisRequest,
    primary: AnalysisResult,
    prepared: MarketDataBundle,
    alternate: AnalysisResult | None,
    alternate_prepared: MarketDataBundle | None,
    reason: str,
) -> BriefWindowComparison:
    if alternate is None or alternate_prepared is None:
        return BriefWindowComparison(state="INCONCLUSIVE", reason=reason)
    if request.anchor is not None or request.anchor_at is not None:
        return BriefWindowComparison(state="NOT_APPLICABLE", reason="手动锚点不参与自动换窗")
    anchors = tuple(dict.fromkeys(primary.diagnostics.anchors))
    if len(anchors) < 2:
        return BriefWindowComparison(state="NOT_APPLICABLE", reason="只有一个自动锚点")
    alternate_start = min(alternate.diagnostics.anchors)
    if alternate_start == min(anchors):
        return BriefWindowComparison(state="NOT_APPLICABLE", reason="实际搜索范围相同")
    if primary.diagnostics.search_truncated or alternate.diagnostics.search_truncated:
        return BriefWindowComparison(
            state="INCONCLUSIVE",
            alternate_start=alternate_start,
            alternate_bar_count=sum(
                1 for bar in alternate_prepared.bars if bar.session_date >= alternate_start
            ),
            reason="至少一次搜索被截断",
        )
    if not primary.scenarios or not alternate.scenarios:
        return BriefWindowComparison(
            state="INCONCLUSIVE",
            alternate_start=alternate_start,
            alternate_bar_count=sum(
                1 for bar in alternate_prepared.bars if bar.session_date >= alternate_start
            ),
            reason="至少一次运行没有可比较的首选",
        )
    primary_scenario = primary.scenarios[0]
    alternate_scenario = alternate.scenarios[0]
    primary_key = _structure_key(
        primary_scenario, prepared, primary.instrument.canonical_symbol, primary.timeframe
    )
    alternate_key = _structure_key(
        alternate_scenario,
        alternate_prepared,
        alternate.instrument.canonical_symbol,
        alternate.timeframe,
    )
    if primary_key == alternate_key:
        state = "SAME_COUNT"
        reason = "换窗后首选结构键相同"
    elif primary_scenario.next_leg_bias == alternate_scenario.next_leg_bias:
        state = "CHANGED_COUNT_SAME_BIAS"
        reason = "换窗后结构改变，但下一段方向相同"
    else:
        state = "CHANGED_BIAS"
        reason = "换窗后下一段方向改变"
    return BriefWindowComparison(
        state=state,
        primary_scenario_id=primary_scenario.scenario_id,
        alternate_scenario_id=alternate_scenario.scenario_id,
        alternate_start=alternate_start,
        alternate_bar_count=sum(
            1 for bar in alternate_prepared.bars if bar.session_date >= alternate_start
        ),
        reason=reason,
    )


def _advanced_windows(request, prepared, context, service, budget, trace=None):
    result = context.result
    main_start = min(result.diagnostics.anchors)
    primary = result.scenarios[0] if result.scenarios else None
    main_pivot = primary.completed_waves[0].pivot if primary and primary.completed_waves else None
    opposite = (
        {"LOW": "MACRO_HIGH", "HIGH": "MACRO_LOW"}.get(main_pivot.kind) if main_pivot else None
    )
    eligible = [anchor for anchor in context.anchors if anchor.date > main_start]
    reverse = [anchor.date for anchor in eligible if anchor.origin == opposite]
    starts = [max(reverse)] if reverse else []
    remaining = [anchor.date for anchor in eligible if anchor.date not in starts]
    if remaining:
        starts.append(min(remaining))
    primary_key = (
        _structure_key(primary, prepared, result.instrument.canonical_symbol, result.timeframe)
        if primary is not None
        else None
    )
    participants = [
        WindowParticipant(
            start=main_start,
            scenario_id=primary.scenario_id if primary else None,
            structure_key=primary_key,
            next_leg_bias=primary.next_leg_bias if primary else "UNKNOWN",
            status=result.status,
            reason="主窗口",
        )
    ]
    comparisons = []
    seen_starts = {main_start}
    for start in starts:
        alt_req = request.model_copy(update={"start": start})
        try:
            other = service.analyze_with_context(alt_req, prepared, shared_budget=budget).result
            if trace is not None:
                trace.append(other)
        except DataError as exc:
            participants.append(
                WindowParticipant(start=start, status="INSUFFICIENT_DATA", reason=str(exc))
            )
            comparisons.append(
                (BriefWindowComparison(state="INCONCLUSIVE", reason=str(exc)), None, None)
            )
            continue
        actual_start = min(other.diagnostics.anchors)
        if actual_start in seen_starts:
            continue
        seen_starts.add(actual_start)
        candidate = other.scenarios[0] if other.scenarios else None
        key = (
            _structure_key(
                candidate, prepared, result.instrument.canonical_symbol, result.timeframe
            )
            if candidate is not None
            else None
        )
        if candidate is None or primary is None or result.status != "OK" or other.status != "OK":
            state, reason = "INCONCLUSIVE", "至少一套窗口的结构或搜索证据不足"
        elif primary.next_leg_bias != candidate.next_leg_bias:
            state, reason = "CHANGED_BIAS", "备选窗口的下一段方向与主窗口相反"
        elif key != primary_key:
            state, reason = "CHANGED_COUNT_SAME_BIAS", "备选窗口改变了首选结构"
        else:
            state, reason = "SAME_COUNT", "两个窗口得到相同结构"
        participants.append(
            WindowParticipant(
                start=actual_start,
                scenario_id=candidate.scenario_id if candidate else None,
                structure_key=key,
                next_leg_bias=candidate.next_leg_bias if candidate else "UNKNOWN",
                status=other.status,
                reason=reason,
            )
        )
        comparisons.append(
            (
                BriefWindowComparison(
                    state=state,
                    reason=reason,
                    primary_scenario_id=primary.scenario_id if primary else None,
                    alternate_scenario_id=candidate.scenario_id if candidate else None,
                    alternate_start=actual_start,
                    alternate_bar_count=sum(
                        bar.session_date >= actual_start for bar in prepared.bars
                    ),
                ),
                other,
                prepared,
            )
        )
    if not comparisons:
        return (
            BriefWindowComparison(state="NOT_APPLICABLE", reason="没有其他可比较的确认锚点"),
            None,
            None,
        )
    priority = {"CHANGED_BIAS": 3, "INCONCLUSIVE": 2, "CHANGED_COUNT_SAME_BIAS": 1, "SAME_COUNT": 0}
    selected, alternate_result, alternate = max(
        comparisons, key=lambda item: priority[item[0].state]
    )
    return (
        selected.model_copy(
            update={
                "participants": tuple(participants),
                "total_expansions": budget.expansions,
                "search_limits": tuple(sorted(budget.cutoffs)),
            }
        ),
        alternate_result,
        alternate,
    )


def build_brief(
    request: AnalysisRequest,
    source: MarketDataBundle,
    settings,
    *,
    timeframe_reason: str = "",
    include_weekly: bool = True,
    check_windows: bool = True,
    model: dict | None = None,
    models: tuple[dict, ...] | None = None,
    model_approved_at: datetime | None = None,
    retrospective: bool = False,
    model_issue: str | None = None,
    intraday_issued_at: datetime | None = None,
    outlook_issued_at: datetime | None = None,
    summarize_short_history: bool = False,
    cache_scope: str | None = None,
) -> BriefRun:
    service = AnalysisService(settings)
    scoped = source.instrument.scoped_us_calendar is not None
    archived = source.instrument.us_archive_calendar is not None
    request = service.with_receipt_cutoff(request, bundle=source if scoped else None)
    advanced = settings.analysis.engine_profile != "classic_v4"
    classical = settings.analysis.engine_profile == "classical_v1"
    with_reading = classical and (
        source.instrument.asset_type in {"INDEX", "CONTINUOUS"}
        or source.instrument.us_equity_calendar is not None
    )
    buffer = snapshot_buffer_minutes(source, settings.data.delayed_access_buffer_minutes)
    live_evidence = (classical or scoped) and request.mode == "LIVE"
    proof_at = request.knowledge_cutoff if live_evidence else request.as_of
    day_budget = (
        SearchBudget(settings.search.max_expansions, live_evidence=live_evidence)
        if advanced
        else None
    )
    background_request = None
    background_prepared = None
    background_context = None
    background_result = None
    background = None
    background_state = "NOT_REQUESTED"
    background_state_message = ""
    background_timeframe = None
    analysis_source = source
    if request.timeframe.endswith("m"):
        from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES

        target = BACKGROUND_TIMEFRAMES.get(request.timeframe)
        if target is not None:
            try:
                derived = background_bundle(source, target, as_of=request.as_of)
                background_request = request.model_copy(
                    update={"timeframe": target, "anchor": None, "anchor_at": None}
                )
                background_prepared = prepare_bundle(background_request, derived)
                auxiliary = background_prepared.bars
                if request.evidence_as_of is not None:
                    auxiliary = tuple(
                        bar.model_copy(
                            update={"observed_at": max(bar.observed_at, raw.observed_at)}
                        )
                        for bar, raw in zip(auxiliary, background_prepared.raw_bars, strict=True)
                    )
                analysis_source = source.model_copy(update={"auxiliary": auxiliary})
            except DataError as exc:
                background_state = "INSUFFICIENT_DATA"
                background_request = None
                background_prepared = None
                background_state_message = str(exc)
    prepared = prepare_bundle(request, analysis_source)
    reuse = None
    if (
        cache_scope
        and classical
        and request.timeframe in ("1d", "15m")
        and source.instrument.asset_type == "INDEX"
    ):
        from elliottwaver.analysis_cache import Reuse

        reuse = Reuse.open(
            request, prepared, settings, check_windows, cache_scope, background_prepared
        )
    hit = reuse.hit if reuse else None
    if hit is not None:
        context = replace(hit.restore(), result=service.restamp(hit.context.result))
    else:
        context = service.analyze_with_context(
            request,
            prepared,
            shared_budget=day_budget,
            summarize_short_history=summarize_short_history
            and source.instrument.us_equity_calendar is not None,
        )
    result = context.result
    issues = list(_issues(result))
    if model_issue:
        issues.append(BriefIssue(code="MODEL_INVALID", scope="forecast", message=model_issue))
    if background_state == "INSUFFICIENT_DATA":
        issues.append(
            BriefIssue(
                code="BACKGROUND_UNAVAILABLE",
                scope="background",
                message=background_state_message or "固定配对背景不可用",
            )
        )
    if background_request is not None and background_prepared is not None:
        try:
            background_context = service.analyze_with_context(
                background_request, background_prepared
            )
            background_result = background_context.result
            background_timeframe = background_prepared.timeframe
            background = _period(
                background_result,
                background_prepared,
                background_context.anchors,
                make_reading(
                    background_request, background_result, background_prepared, derived, buffer
                )
                if with_reading
                else None,
            )
            background_state = (
                "AVAILABLE"
                if background_result.status in {"OK", "UNCLEAR", "SEARCH_LIMITED"}
                else "INSUFFICIENT_DATA"
            )
        except DataError as exc:
            background_state = "INSUFFICIENT_DATA"
            issues.append(
                BriefIssue(code="BACKGROUND_UNAVAILABLE", scope="background", message=str(exc))
            )

    weekly_result = None
    weekly_prepared = None
    weekly_context = None
    weekly = None
    weekly_state = "NOT_REQUESTED"
    if include_weekly and request.timeframe == "1d" and source.timeframe == "1d":
        try:
            weekly_context, weekly_prepared = service.weekly_background(request, source)
            weekly_result = weekly_context.result
            weekly = _period(
                weekly_result,
                weekly_prepared,
                weekly_context.anchors,
                make_reading(
                    request.model_copy(
                        update={"timeframe": "1w", "anchor": None, "anchor_at": None}
                    ),
                    weekly_result,
                    weekly_prepared,
                    source,
                    buffer,
                )
                if with_reading
                else None,
            )
            weekly_state = (
                "AVAILABLE"
                if weekly_result.status in {"OK", "UNCLEAR", "SEARCH_LIMITED"}
                else "INSUFFICIENT_DATA"
            )
        except DataError as exc:
            weekly_state = "INSUFFICIENT_DATA"
            issues.append(BriefIssue(code="WEEKLY_UNAVAILABLE", scope="weekly", message=str(exc)))

    indicators = calculate(prepared.bars)
    cards = _select_cards(result, prepared)
    grouping_alternatives = (
        _grouping_alternatives(result, prepared, context.qualified) if classical else ()
    )
    wave_relations = ()
    linked = ()
    link_expansions = 0
    link_parent = None
    if advanced and background_context is not None and background_prepared is not None:
        budget = SearchBudget(settings.search.max_expansions, live_evidence=live_evidence)
        link_parent = background_context.result.result_digest
        if hit and hit.link_parent == link_parent:
            wave_relations = hit.linked
        else:
            wave_relations = link_intraday_timeframes(
                background_context,
                background_prepared,
                context,
                prepared,
                as_of=proof_at,
                depth=settings.search.max_subwave_depth,
                budget=budget,
                scales=settings.analysis.scales,
                classical=classical,
                cache_weight=settings.search.classical_interval_cache_weight,
            )
            linked = wave_relations
            link_expansions = budget.expansions
        del budget
    elif advanced and weekly_context is not None and weekly_prepared is not None:
        wave_relations = link_timeframes(
            context,
            prepared,
            weekly_context,
            weekly_prepared,
            as_of=proof_at,
            depth=settings.search.max_subwave_depth,
            budget=SearchBudget(settings.search.max_expansions, live_evidence=live_evidence),
            classical=classical,
            cache_weight=settings.search.classical_interval_cache_weight,
        )
    if classical and "G09" not in settings.classical_guidance.disabled and wave_relations:
        wave_relations = attach_period_ending_guidance(
            wave_relations,
            prepared,
            as_of=proof_at,
            live=live_evidence,
            include_log="G08" not in settings.classical_guidance.disabled,
        )
    if classical and "G10" not in settings.classical_guidance.disabled and wave_relations:
        wave_relations = attach_period_triangle_thrust(
            wave_relations,
            prepared,
            as_of=proof_at,
            live=live_evidence,
            include_log="G08" not in settings.classical_guidance.disabled,
        )
    if (
        classical
        and wave_relations
        and not {"G06", "G16"}.issubset(settings.classical_guidance.disabled)
    ):
        wave_relations = attach_period_diagonal_retracement(
            wave_relations,
            prepared,
            as_of=proof_at,
            live=live_evidence,
            include_target="G06" not in settings.classical_guidance.disabled,
            include_internal="G16" not in settings.classical_guidance.disabled,
        )
    if classical and wave_relations and "G16" not in settings.classical_guidance.disabled:
        wave_relations = attach_period_b_triangle_ratios(wave_relations, as_of=proof_at)
    if classical and wave_relations and "G17" not in settings.classical_guidance.disabled:
        wave_relations = attach_period_wave_multiples(
            wave_relations, prepared, as_of=proof_at, live=live_evidence
        )
        if weekly_prepared is not None and "G03" not in settings.classical_guidance.disabled:
            wave_relations = attach_period_target_confluence(
                wave_relations,
                prepared,
                weekly_prepared,
                atr=float(indicators.atr[-1]),
                market_at=request.as_of,
                cutoff=proof_at,
                live=live_evidence,
            )
    forecast_weekly = weekly_result
    active_models = tuple(models) if models is not None else ((model,) if model is not None else ())
    if archived:
        active_models = ()
    if active_models and not include_weekly and source.timeframe == request.timeframe == "1d":
        try:
            forecast_weekly = service.weekly_background(request, source)[0].result
        except DataError:
            pass
    cross_timeframe = _cross_timeframe(
        result,
        background_result or weekly_result,
        background_timeframe or ("1w" if weekly_result is not None else None),
    )

    alternate_result = None
    alternate_prepared = None
    anchors = sorted(set(result.diagnostics.anchors))
    trace = []
    if hit is not None:
        window_comparison = hit.comparison
        for i, previous in enumerate(hit.windows):
            fresh = service.restamp(previous)
            if i == hit.selected:
                alternate_result, alternate_prepared = fresh, prepared
    elif (
        not check_windows
        or request.anchor is not None
        or request.anchor_at is not None
        or len(anchors) < 2
    ):
        if not check_windows:
            reason = "未启用换窗复核"
        elif request.anchor is not None or request.anchor_at is not None:
            reason = "手动锚点不参与自动换窗"
        else:
            reason = "只有一个自动锚点"
        window_comparison = BriefWindowComparison(state="NOT_APPLICABLE", reason=reason)
    elif not advanced:
        alternate_start = max(anchors)
        alternate_request = request.model_copy(update={"start": alternate_start, "anchor": None})
        try:
            alternate_prepared = prepare_bundle(alternate_request, source)
            alternate_result = service.analyze_prepared(alternate_request, alternate_prepared)
            window_comparison = _window_comparison(
                request, result, prepared, alternate_result, alternate_prepared, "换窗运行失败"
            )
        except DataError as exc:
            window_comparison = BriefWindowComparison(
                state="INCONCLUSIVE", reason=f"换窗运行失败：{exc}"
            )
    else:
        window_comparison, alternate_result, alternate_prepared = _advanced_windows(
            request, prepared, context, service, day_budget, trace if reuse else None
        )
    if reuse and not hit:
        reuse.save(
            context,
            window_comparison,
            trace,
            alternate_result,
            link_parent,
            linked,
            link_expansions,
        )

    explicit_issue = outlook_issued_at
    if result.timeframe.endswith("m") and explicit_issue is None:
        explicit_issue = intraday_issued_at
    if live_evidence and explicit_issue is not None and explicit_issue < proof_at:
        raise DataError("LIVE outlook issuance precedes its receipt cutoff")
    issue_now = request.mode == "LIVE" and explicit_issue is None
    source_snapshot_id = source.snapshot_id
    issued_at = explicit_issue or proof_at
    if issue_now:
        issued_at = max(proof_at, datetime.now(UTC))
    outlook = build_outlook(cards, result, prepared, context.projections, issued_at=issued_at)
    forecast_inputs = dict(
        qualified=context.qualified,
        models=active_models,
        weekly=forecast_weekly,
        cross_timeframe=cross_timeframe,
        engine_version=engine_rules_version(settings),
        candidate_ids={card.scenario_id for card in cards},
        wave_relations=wave_relations,
        window_state=window_comparison.state,
    )
    forecast_at = issued_at if request.mode == "LIVE" else None

    def read_forecasts(outlook, at):
        try:
            return forecasts_for_brief(
                result, prepared, indicators, outlook=outlook, issued_at=at, **forecast_inputs
            )
        except (ValueError, TypeError, ArithmeticError, KeyError):
            if not any(issue.code == "MODEL_INVALID" for issue in issues):
                issues.append(
                    BriefIssue(
                        code="MODEL_INVALID",
                        scope="forecast",
                        message="概率模型无法可靠推断，本次仅出具基础数浪",
                    )
                )
            return ()

    forecasts = read_forecasts(outlook, forecast_at)
    generated_at = datetime.now(UTC)
    while issue_now:
        issued_at = max(proof_at, generated_at)
        on_time = not outlook.periods or outlook.periods[0].start_at >= issued_at
        previous_cases = outlook.cases
        outlook = (
            outlook.model_copy(update={"issued_at": issued_at})
            if on_time
            else build_outlook(cards, result, prepared, context.projections, issued_at=issued_at)
        )
        expiry_elapsed = any(
            item.model_expires_at is not None and item.model_expires_at <= issued_at
            for item in forecasts
        )
        if outlook.cases != previous_cases or expiry_elapsed:
            forecasts = read_forecasts(outlook, issued_at)
        elif on_time:
            break
        generated_at = datetime.now(UTC)
    by_scenario = {}
    for item in forecasts:
        if item.scenario_id is not None:
            by_scenario.setdefault(item.scenario_id, []).append(item)
    cards = tuple(
        card.model_copy(update={"forecasts": tuple(by_scenario.get(card.scenario_id, ()))})
        for card in cards
    )
    if any(item.status == "APPROVED" for item in forecasts):
        forecast_status = "APPROVED"
    elif forecasts:
        forecast_status = "INSUFFICIENT_EVIDENCE"
    else:
        forecast_status = "UNCALIBRATED"

    close_view = None
    if prepared.instrument.us_equity_calendar is not None:
        state, close = select_official_close(
            prepared.us_official_closes,
            result.market_asof,
            result.as_of,
            observed_by=result.evidence_as_of or result.as_of,
        )
        close_view = USCoreCloseView(state=state, evidence=close)
    outcome_dates = ()
    if result.timeframe in {"1d", "1w"}:
        if not scoped:
            outcome_dates = scheduled_dates(prepared, result.market_asof, 20)
        elif outlook.periods:
            outcome_dates = tuple(
                period.end_session
                for period in scoped_following_periods(prepared, result.market_asof, 20, issued_at)
            )
    brief = Brief(
        schema_version="1.2" if advanced else "1.1",
        brief_digest="",
        source_snapshot_id=source_snapshot_id,
        symbol=result.instrument.canonical_symbol,
        continuous_instrument_id=(
            result.instrument.instrument_id if result.instrument.continuous_calendar else None
        ),
        us_equity_calendar=result.instrument.us_equity_calendar,
        us_native_index_calendar=result.instrument.us_native_index_calendar,
        us_archive_profile=result.instrument.us_session_profile if archived else None,
        us_archive_series=(
            source.provenance.us_history.series_id
            if source.provenance.us_history is not None
            else result.instrument.instrument_id
        )
        if archived
        else None,
        as_of=request.as_of,
        evidence_as_of=result.evidence_as_of,
        mode=request.mode,
        issuance_required=True if request.mode == "LIVE" else None,
        engine_version=result.engine_version,
        config_hash=result.config_hash,
        generated_at=generated_at,
        timeframe=result.timeframe,
        timeframe_reason=timeframe_reason,
        status=result.status,
        market_asof=result.market_asof,
        input_snapshot_id=result.input_snapshot_id,
        result_digest=result.result_digest,
        price_coordinate_id=result.price_coordinate_id,
        feed=result.feed,
        adjustment=result.adjustment,
        daily_fallback=source.provenance.daily_fallback if result.timeframe == "1d" else None,
        us_core_close=close_view,
        us_coverage=us_coverage(
            prepared,
            market=(
                min(request.as_of, request.bar_end_at + timedelta(minutes=buffer))
                if request.bar_end_at is not None
                else request.as_of
            ),
            received=request.evidence_as_of,
            through=request.end,
            buffer_minutes=buffer,
        ),
        latest_price=result.latest_price,
        last_bar_end_at=prepared.bars[-1].end_at,
        last_bar_id=prepared.bars[-1].bar_id,
        last_bar_available_at=prepared.bars[-1].usable_at,
        last_bar_observed_at=(
            max(prepared.bars[-1].observed_at, prepared.raw_bars[-1].observed_at)
            if live_evidence
            else None
        ),
        window=_window(result, prepared, context.anchors),
        observation_scope=result.observation_scope,
        cards=cards,
        grouping_alternatives=grouping_alternatives,
        omitted_weight=result.omitted_weight,
        **_omitted_top_k(result, cards),
        issues=tuple(issues),
        reading=make_reading(
            request,
            result,
            prepared,
            analysis_source,
            buffer,
            cards=cards,
            projections=context.projections,
        )
        if with_reading
        else None,
        weekly_state=weekly_state,
        weekly=weekly,
        background_state=background_state,
        background=background,
        cross_timeframe=cross_timeframe,
        wave_relations=wave_relations,
        outlook=outlook,
        window_comparison=window_comparison,
        forecasts=forecasts,
        forecast_market=forecast_market_evidence(prepared),
        forecast_status=forecast_status,
        forecast_note=forecast_message(forecast_status),
        model_approved_at=model_approved_at,
        retrospective=retrospective,
        decision_atr=float(indicators.atr[-1]) if math.isfinite(indicators.atr[-1]) else None,
        outcome_dates=outcome_dates,
    )
    daily_subject = (
        (not archived or qualified_archived_index(prepared) is not None)
        and brief.timeframe == "1d"
        and (
            prepared.instrument.asset_type == "INDEX"
            or prepared.instrument.us_equity_calendar is not None
        )
    )
    competition = (
        compare_qualified_counts(context.qualified, prepared, settings.index_guidance)
        if daily_subject
        else None
    )
    if daily_subject and with_reading:
        counts = _decision_counts(
            request, context, prepared, analysis_source, brief, buffer, competition
        )
        decision = issue_decision(
            brief,
            prepared,
            settings.index_guidance,
            competition,
            counts,
            settings.index_guidance.policy_hash_for(buffer),
            buffer,
        )
        brief = brief.model_copy(update={"index_decision": decision})
    if settings.index_guidance.enabled and daily_subject:
        projection = context.projections.get(cards[0].scenario_id) if cards else None
        guidance = build_index_guidance(
            brief,
            prepared,
            context.qualified,
            indicators.atr,
            settings.index_guidance,
            competition=competition,
            projected_zones=projection.zones if projection is not None else None,
            daily_buffer_minutes=buffer,
        )
        brief = brief.model_copy(update={"schema_version": "1.3", "index_guidance": guidance})
    assessments = ()
    if brief.index_decision and classical:
        evidence, assessments = review_pool(
            request, context, prepared, analysis_source, brief, settings, buffer, indicators
        )
        brief = brief.model_copy(update={"wave_evidence": evidence})
    if classical and (brief.wave_evidence or brief.timeframe == "15m"):
        legs = initial_review(
            brief,
            prepared,
            settings,
            context.ranked_before_display,
            background_prepared,
            background_context,
            weekly_prepared,
            wave_relations,
        )
        if legs:
            brief = brief.model_copy(update={"leg_review": legs})
    if brief.wave_evidence:
        brief = update_history(brief, prepared, assessments, buffer)
    brief_digest = digest(brief.model_dump(mode="json", exclude={"brief_digest", "generated_at"}))
    brief = brief.model_copy(update={"brief_digest": brief_digest})
    return BriefRun(
        brief=brief,
        result=result,
        prepared=prepared,
        source=source,
        weekly_result=weekly_result,
        weekly_prepared=weekly_prepared,
        alternate_result=alternate_result,
        alternate_prepared=alternate_prepared,
        qualified=context.qualified,
        ranked_before_display=context.ranked_before_display,
        assessments=assessments,
        evidence_buffer=buffer,
        background_prepared=background_prepared,
        prior_pool_config_hashes=frozenset(
            settings.computation_hash_at_display_limit(k) for k in range(1, 21)
        )
        if daily_subject and classical
        else frozenset(),
    )


def _source_revision(
    previous: MarketDataBundle | None,
    current: MarketDataBundle | None,
    *,
    decision: date,
    cutoff: datetime,
    through: datetime | None = None,
    prior_received_by: datetime | None = None,
    current_received_by: datetime | None = None,
) -> tuple[str, int, int, str]:
    if previous is None or current is None:
        return "NOT_COMPARABLE", 0, 0, "上一份源快照不可读"
    differences = []
    if previous.instrument.canonical_symbol != current.instrument.canonical_symbol:
        differences.append("symbol")
    if previous.provenance.feed != current.provenance.feed:
        differences.append("feed")
    if previous.provenance.adjustment != current.provenance.adjustment:
        differences.append("adjustment")
    if previous.timeframe != current.timeframe:
        differences.append("timeframe")
    if previous.instrument.us_equity_calendar != current.instrument.us_equity_calendar:
        differences.append("us_equity_calendar")
    if previous.instrument.us_native_index_calendar != current.instrument.us_native_index_calendar:
        differences.append("us_native_index_calendar")
    if previous.instrument.us_equity_calendar and (
        previous.instrument.instrument_id != current.instrument.instrument_id
    ):
        differences.append("instrument_id")
    if previous.instrument.us_equity_calendar and (
        previous.provenance.provider_adjustment_generation
        != current.provenance.provider_adjustment_generation
    ):
        differences.append("provider_adjustment_generation")
    if differences:
        return "NOT_COMPARABLE", 0, 0, "数据口径不同：" + ", ".join(differences)
    previous_bars = {
        bar.start_at: bar
        for bar in previous.raw_bars
        if bar.session_date <= decision
        and bar.usable_at <= cutoff
        and (through is None or bar.end_at <= through)
        and (prior_received_by is None or bar.observed_at <= prior_received_by)
    }
    current_bars = {
        bar.start_at: bar
        for bar in current.raw_bars
        if bar.session_date <= decision
        and bar.usable_at <= cutoff
        and (through is None or bar.end_at <= through)
        and (current_received_by is None or bar.observed_at <= current_received_by)
    }
    common = sorted(set(previous_bars) & set(current_bars))
    if not common:
        return "NOT_COMPARABLE", 0, 0, "两份源快照没有重叠 K 线"
    revisions = 0
    for key in common:
        left, right = previous_bars[key], current_bars[key]
        if (
            left.open,
            left.high,
            left.low,
            left.close,
            left.volume,
            left.amount,
        ) != (
            right.open,
            right.high,
            right.low,
            right.close,
            right.volume,
            right.amount,
        ):
            revisions += 1
    previous_factors = {
        point.effective_date: point.factor
        for point in previous.factors
        if point.effective_date <= decision
    }
    current_factors = {
        point.effective_date: point.factor
        for point in current.factors
        if point.effective_date <= decision
    }
    if bool(previous_factors) != bool(current_factors):
        return "NOT_COMPARABLE", revisions, 0, "一侧缺少复权因子"
    common_factors = sorted(set(previous_factors) & set(current_factors))
    if previous_factors and not common_factors:
        return "NOT_COMPARABLE", revisions, 0, "两份源快照没有重叠因子日期"
    factor_revisions = sum(previous_factors[day] != current_factors[day] for day in common_factors)
    if revisions or factor_revisions:
        return (
            "REVISED",
            revisions,
            factor_revisions,
            f"重叠 K 线修订 {revisions} 根，因子修订 {factor_revisions} 个",
        )
    return "NONE", 0, 0, "重叠 K 线与因子一致"


def _brief_scope_change(previous: Brief, current: Brief) -> tuple[str, str] | None:
    differences = []
    if previous.symbol != current.symbol:
        differences.append("symbol")
    if previous.feed != current.feed:
        differences.append("feed")
    if previous.adjustment != current.adjustment:
        differences.append("adjustment")
    if previous.timeframe != current.timeframe:
        differences.append("timeframe")
    if previous.us_equity_calendar != current.us_equity_calendar:
        differences.append("us_equity_calendar")
    if previous.us_native_index_calendar != current.us_native_index_calendar:
        differences.append("us_native_index_calendar")
    if differences:
        return "NOT_COMPARABLE", "数据口径不同：" + ", ".join(differences)
    return None


def _config_change(previous: Brief, current: Brief) -> tuple[str, str] | None:
    differences = []
    if previous.config_hash != current.config_hash:
        differences.append("config_hash")
    if previous.engine_version != current.engine_version:
        differences.append("engine_version")
    if differences:
        return "CONFIG_CHANGED", "引擎或配置变化：" + ", ".join(differences)
    return None


@dataclass(frozen=True)
class DecisionComparison:
    change: str
    reason: str
    structure_change: str | None = None
    structure_reason: str | None = None
    input_change: str = "NONE"
    data_revision: str = "NONE"
    revision_count: int = 0
    factor_revision_count: int = 0
    triggered_conditions: tuple[LevelCondition, ...] = ()
    events: tuple[dict, ...] = ()
    grouping_followups: tuple[GroupingFollowup, ...] = ()


def _past_alternate(
    previous: Brief, current: BriefCard, followups: tuple[GroupingFollowup, ...]
) -> tuple[str, str] | None:
    decision_counts = previous.index_decision.counts[1:] if previous.index_decision else ()
    for card in (*decision_counts, *previous.cards[1:]):
        if card.structure_key == current.structure_key:
            return "CARD", card.scenario_id
    continuing = {item.scenario_id for item in followups if item.status in {"NO_HIT", "OBSERVED"}}
    for group in previous.grouping_alternatives:
        for reading in (group.extension, group.flat):
            if reading.scenario_id not in continuing or reading.count_key != current.count_key:
                continue
            if reading.structure_key == current.structure_key:
                return "GROUPING", reading.scenario_id
            if reading.structure_evidence is not None:
                latest = plan_structure_evidence(
                    current.count_key, current.variant, current.structure, current.parent_options
                )
                if latest and compare_plan_structure(reading.structure_evidence, latest) == (
                    True,
                    True,
                ):
                    return "GROUPING", reading.scenario_id
    return None


def _fixed_endpoints(scenario: WaveScenario, source: MarketDataBundle | None) -> tuple | None:
    """Return original endpoint IDs independently of rank, scale, or adjusted price."""
    tree = scenario.structure
    root = (
        next((node for node in tree.nodes if node.node_id == tree.root_id), None) if tree else None
    )
    tree_ids = (
        {(point.pivot.extreme_at, point.pivot.kind): point.bar_id for point in root.points}
        if root
        else {}
    )
    pending = {wave.pivot.extreme_at for wave in scenario.completed_waves}
    raw_ids = (
        {bar.start_at: bar.bar_id for bar in source.raw_bars if bar.start_at in pending}
        if source
        else {}
    )
    signature = []
    for wave in scenario.completed_waves:
        at, kind = wave.pivot.extreme_at, wave.pivot.kind
        raw_id = tree_ids.get((at, kind)) or raw_ids.get(at)
        if not raw_id:
            return None
        signature.append((wave.label, kind, raw_id))
    return tuple(signature)


def _prior_evidence_conflict(previous: BriefCard, current: BriefCard, event: dict) -> bool:
    replaced = classical_partition_conflict(previous.structure, current.structure)
    subtype_conflict = (
        previous.variant is not None
        and current.variant is not None
        and previous.variant != current.variant
    )
    old_roles = classical_roles(previous.parent_options)
    new_roles = classical_roles(current.parent_options)
    if replaced is not None or subtype_conflict:
        event["first_difference"] = "subwave_partition" if replaced else "subtype"
        if replaced:
            event["leg_path"] = list(replaced)
        return True
    if not (old_roles <= new_roles or new_roles <= old_roles):
        event.update(
            first_difference="parent_role",
            previous_parent_roles=sorted(old_roles),
            current_parent_roles=sorted(new_roles),
        )
        return True
    return False


def _structure_transition(
    previous: Brief,
    current: Brief,
    previous_result: AnalysisResult | None,
    current_result: AnalysisResult | None,
    previous_source: MarketDataBundle | None,
    current_source: MarketDataBundle | None,
    *,
    legacy_view: bool,
    followups: tuple[GroupingFollowup, ...] = (),
) -> tuple[str, str, tuple[dict, ...]]:
    current_cards = current.cards
    previous_cards = previous.cards
    if not current_cards and not previous_cards:
        return "SAME_COUNT", "两次都没有合格候选", ()
    if not previous_cards:
        return (
            "COUNT_CHANGED",
            "上次没有候选，本次出现候选",
            ({"type": "structure", "previous": None, "current": current_cards[0].structure_key},),
        )
    if not current_cards:
        return (
            "COUNT_CHANGED",
            "上次有候选，本次没有候选",
            ({"type": "structure", "previous": previous_cards[0].structure_key, "current": None},),
        )
    current_primary = current_cards[0]
    previous_primary = previous_cards[0]

    def result_case(result, card):
        return (
            next((item for item in result.scenarios if item.scenario_id == card.scenario_id), None)
            if result
            else None
        )

    old = result_case(previous_result, previous_primary)
    new = result_case(current_result, current_primary)
    event = {
        "type": "structure",
        "previous": previous_primary.structure_key,
        "current": current_primary.structure_key,
        "previous_stage": previous_primary.stage,
        "current_stage": current_primary.stage,
    }
    prior_count = previous_primary.count_key
    same_classical_endpoints = (
        not legacy_view and prior_count is not None and prior_count == current_primary.count_key
    )
    previous_tree, current_tree = previous_primary.structure, current_primary.structure
    unchanged_interpretation = bool(
        same_classical_endpoints
        and previous_tree
        and current_tree
        and previous_tree.version == current_tree.version == "classical_structure_v1"
        and previous_primary.variant == current_primary.variant
        and classical_root_subtype(previous_tree) == classical_root_subtype(current_tree)
        and classical_partition(previous_tree) == classical_partition(current_tree)
        and classical_roles(previous_primary.parent_options)
        == classical_roles(current_primary.parent_options)
    )
    if current_primary.structure_key == previous_primary.structure_key or unchanged_interpretation:
        tip_moved = (
            old is not None
            and new is not None
            and new.stage != "COMPLETE"
            and (
                old.developing_tip.extreme_at != new.developing_tip.extreme_at
                or (
                    previous.adjustment != "basis_date_qfq"
                    and old.developing_tip.price != new.developing_tip.price
                )
            )
        )
        previous_proof = (
            (previous_tree.status, previous_tree.verified_depth) if previous_tree else (None, None)
        )
        current_proof = (
            (current_tree.status, current_tree.verified_depth) if current_tree else (None, None)
        )
        status_changed = current_primary.subwave_status != previous_primary.subwave_status
        if not legacy_view and (status_changed or current_proof != previous_proof):
            event.update(
                {
                    "first_difference": "subwave_status" if status_changed else "structure_proof",
                    "previous_status": previous_primary.subwave_status,
                    "current_status": current_primary.subwave_status,
                    "previous_structure_status": previous_proof[0],
                    "current_structure_status": current_proof[0],
                    "previous_verified_depth": previous_proof[1],
                    "current_verified_depth": current_proof[1],
                }
            )
            return "EVIDENCE_CHANGED", "主选结构相同但子浪证据状态变化", (event,)
        if tip_moved:
            event.update(
                {
                    "first_difference": "developing_tip",
                    "previous_tip": old.developing_tip.extreme_at.isoformat()
                    if old is not None
                    else None,
                    "current_tip": new.developing_tip.extreme_at.isoformat()
                    if new is not None
                    else None,
                }
            )
            return "TIP_MOVED", "已确认端点相同，暂定端点移动", (event,)
        reason = (
            "主选正统端点、已证细分和父位与上次相同"
            if unchanged_interpretation
            else "主选结构键与上次相同"
        )
        return "SAME_COUNT", reason, (event,)
    promotion = _past_alternate(previous, current_primary, followups)

    def promoted(match: tuple[str, str]):
        event.setdefault("first_difference", "alternate_promoted")
        event.update(alternate_promoted=True, promoted_from=match[0], previous_alternate=match[1])
        reason = (
            "上次并列展示的数法成为本次主选" if match[0] == "GROUPING" else "上次的备选成为本次主选"
        )
        return "ALTERNATE_PROMOTED", reason, (event,)

    if same_classical_endpoints:
        if not _prior_evidence_conflict(previous_primary, current_primary, event):
            event.update(
                {"first_difference": "classical_witness", "count_key": current_primary.count_key}
            )
            return "EVIDENCE_CHANGED", "正统端点相同，细分或父位证据有变化", (event,)
        if promotion:
            return promoted(promotion)
        return "COUNT_CHANGED", "正统端点相同，但细分或父位解释被替换", (event,)
    if promotion:
        return promoted(promotion)
    if (
        old is not None
        and previous_source is not None
        and new is not None
        and current_primary.pattern_type == previous_primary.pattern_type
        and current_primary.pattern_direction == previous_primary.pattern_direction
        and current_primary.stage != previous_primary.stage
        and len(old.completed_waves) < len(new.completed_waves)
        and all(
            left.label == right.label
            and left.pivot.kind == right.pivot.kind
            and left.pivot.extreme_at == right.pivot.extreme_at
            for left, right in zip(old.completed_waves, new.completed_waves, strict=False)
        )
    ):
        if previous_primary.count_key and current_primary.count_key and not legacy_view:
            old_fixed = _fixed_endpoints(old, previous_source)
            new_fixed = _fixed_endpoints(new, current_source)
            if not old_fixed or not new_fixed or new_fixed[: len(old_fixed)] != old_fixed:
                event["first_difference"] = "fixed_endpoint_identity"
                return "COUNT_CHANGED", "阶段变化时未能续接相同的原始正统端点", (event,)
            if _prior_evidence_conflict(previous_primary, current_primary, event):
                return "COUNT_CHANGED", "阶段变化的同时替换了已证分组或父位", (event,)
        event.update(
            {
                "first_difference": "stage",
                "previous_stage": previous_primary.stage,
                "current_stage": current_primary.stage,
            }
        )
        return "STAGE_ADVANCED", "同一模板的阶段发生变化", (event,)
    event.update({"first_difference": "structure_key"})
    return "COUNT_CHANGED", "主选结构发生变化", (event,)


def _intraday_triggered_conditions(
    previous: Brief,
    current: Brief,
    previous_source: MarketDataBundle | None,
    current_source: MarketDataBundle | None,
    *,
    previous_visible_at: datetime | None,
) -> tuple[tuple[LevelCondition, ...], tuple[dict, ...], str | None]:
    if (
        not previous.cards
        or previous_source is None
        or current_source is None
        or previous.last_bar_end_at is None
        or current.last_bar_end_at is None
    ):
        return (), (), None
    if previous.mode == "LIVE" and previous_visible_at is None:
        return (), (), "INCOMPLETE_DATA: 上次摘要没有可核实的发行收据"
    if any(
        condition.coordinate_id != previous.price_coordinate_id
        for condition in previous.cards[0].conditions
    ):
        return (), (), "PRICE_BASIS_UNVERIFIED: 条件价格坐标与原摘要不一致"
    scale = 1.0
    if (
        previous.adjustment == "provider_all"
        and previous_source.provenance.price_coordinate_id
        != current_source.provenance.price_coordinate_id
    ):
        scale = provider_price_scale(
            previous_source, current_source, previous.market_asof, issued_as_of=previous.as_of
        )
        if scale is None:
            return (), (), "PRICE_BASIS_UNVERIFIED: 发行时价格坐标无法核实"
    issued_at = previous.outlook.issued_at if previous.outlook is not None else None
    classical = previous.engine_version.endswith(
        "/classical_v1"
    ) and current.engine_version.endswith("/classical_v1")
    receipt_cutoff = (current.evidence_as_of or current.as_of) if current.mode == "LIVE" else None
    start = max(
        previous.last_bar_end_at,
        previous.as_of,
        previous.evidence_as_of or previous.as_of,
        issued_at or previous.as_of,
        previous_visible_at or previous.as_of,
    )
    end = current.last_bar_end_at
    qfq = previous.adjustment == "basis_date_qfq"
    span_start = previous.last_bar_end_at if classical else start
    missing = tuple(gap for gap in missing_intervals(current_source) if span_start <= gap < end)
    gaps = dict(intraday_gap_bounds(current_source, missing))
    observed_pairs = []
    for analysis, raw in zip(current_source.bars, current_source.raw_bars, strict=True):
        if not (span_start <= raw.start_at and start < raw.end_at <= end):
            continue
        pricing = raw if qfq else analysis
        known_at = max(analysis.usable_at, raw.usable_at) if classical else pricing.usable_at
        if (
            known_at > current.as_of
            or not pricing.is_final
            or (classical and not raw.is_final)
            or not coherent_bar_prices(
                analysis, raw, current_source.provenance.adjustment, allow_close_only=classical
            )
        ):
            if classical:
                gaps[raw.start_at] = raw.end_at
            continue
        if receipt_cutoff is not None:
            known_at = max(known_at, raw.observed_at, analysis.observed_at)
            if known_at > receipt_cutoff:
                gaps[raw.start_at] = raw.end_at
                continue
        observed_pairs.append((pricing, raw if classical else pricing, known_at))
    source_bars = tuple(pricing for pricing, _, _ in observed_pairs)
    if not source_bars:
        return (), (), "INCOMPLETE_DATA: 尚无可核实的后续栏" if classical and gaps else None
    bars = source_bars
    if qfq:
        try:
            bars = adjust_from_issuance(
                source_bars, current_source.factors, previous_source.factors, previous.market_asof
            )
        except DataError:
            return (), (), "PRICE_BASIS_UNVERIFIED: 发行时复权因子不足"
    elif scale != 1.0:
        bars = tuple(
            bar.model_copy(
                update={
                    field: getattr(bar, field) * scale for field in ("open", "high", "low", "close")
                }
            )
            for bar in source_bars
        )
    triggered: list[LevelCondition] = []
    events: list[dict] = []
    issue = None
    card = previous.cards[0]
    for condition in card.conditions:
        active = max(start, condition.active_from)
        prefix_at = active
        unknown_range = False
        for (_, source_bar, known_at), bar in zip(observed_pairs, bars, strict=True):
            if classical and source_bar.end_at <= active:
                continue
            if classical:
                prefix_at = max(prefix_at, known_at)
                if condition.side != "CLOSE" and (
                    bar.start_at < active
                    or source_bar.range_source != "OHLC"
                    or bar.range_source != "OHLC"
                ):
                    unknown_range = True
                    continue
            elif bar.start_at < active:
                continue
            if not condition_hit(condition, bar):
                continue
            missing = unknown_range or any(
                (closed > active if classical else active <= opened) and opened < bar.start_at
                for opened, closed in gaps.items()
            )
            status = "OBSERVED_AFTER_GAP" if missing else "TRIGGERED"
            if not missing:
                triggered.append(condition)
            else:
                issue = "INCOMPLETE_DATA: 缺口之后只记录已观测的触达"
            events.append(
                {
                    "type": "condition",
                    "status": status,
                    "kind": condition.kind,
                    "side": condition.side,
                    "op": condition.op,
                    "price": condition.price,
                    "observed": getattr(bar, condition.side.lower()),
                    "coordinate_id": condition.coordinate_id,
                    "session": bar.session_date.isoformat(),
                    "bar_id": source_bar.bar_id,
                    "start_at": source_bar.start_at.isoformat(),
                    "end_at": source_bar.end_at.isoformat(),
                    **({"observable_at": prefix_at.isoformat()} if classical else {}),
                }
            )
            break
        if classical and (unknown_range or any(closed > active for closed in gaps.values())):
            issue = "INCOMPLETE_DATA: 条件窗口有未核实的盘中栏"
    by_bar: dict[str, dict[str, str]] = {}
    for event in events:
        if event["type"] == "condition" and event["status"] == "TRIGGERED":
            by_bar.setdefault(event["bar_id"], {})[event["kind"]] = event["session"]
    for bar_id, kinds in by_bar.items():
        if {"CONFIRMATION", "INVALIDATION"} <= kinds.keys():
            events.append(
                {
                    "type": "outcome",
                    "status": "AMBIGUOUS_SAME_BAR",
                    "session": kinds["INVALIDATION"],
                    "bar_id": bar_id,
                }
            )
    return tuple(triggered), tuple(events), issue


def _triggered_conditions(
    previous: Brief,
    current: Brief,
    previous_source: MarketDataBundle | None,
    current_source: MarketDataBundle | None,
    *,
    scope_comparable: bool,
    revision_comparable: bool,
    previous_visible_at: datetime | None = None,
) -> tuple[tuple[LevelCondition, ...], tuple[dict, ...], str | None]:
    if current.timeframe.endswith("m"):
        if not scope_comparable or not revision_comparable:
            return (), (), None
        return _intraday_triggered_conditions(
            previous,
            current,
            previous_source,
            current_source,
            previous_visible_at=previous_visible_at,
        )
    if (
        not previous.cards
        or previous_source is None
        or current_source is None
        or not scope_comparable
        or not revision_comparable
        or current.timeframe not in {"1d", "1w"}
    ):
        return (), (), None
    weekly = current.timeframe == "1w"
    dates = period_dates(
        current_source.sessions, weekly=weekly, week_start=current_source.instrument.week_start
    )
    horizon = sum(previous.market_asof < day <= current.market_asof for day in dates)
    if not horizon:
        return (), (), None
    if previous.mode == "LIVE" and previous_visible_at is None:
        return (), (), "INCOMPLETE_DATA: 上次摘要没有可核实的发行收据"
    issuance = max(
        previous.as_of,
        (previous.outlook.issued_at if previous.outlook else None) or previous.as_of,
        previous_visible_at or previous.as_of,
    )
    future_source = current_source
    classical = current.engine_version.endswith("/classical_v1")
    if current.mode == "LIVE":
        market_cutoff = min(current.as_of, current_source.as_of)
        limit = dict(
            end=current.last_bar_end_at,
            observed_by=current.evidence_as_of or current.as_of,
        )
        pairs = available_pairs(
            current_source.bars, current_source.raw_bars, market_cutoff, **limit
        )
        if not pairs:
            return (), (), "INCOMPLETE_DATA: 条件窗口没有可核实的交易会话"
        bars, raw = zip(*pairs, strict=True)
        context = available_pairs(
            current_source.daily_context, current_source.raw_daily_context, market_cutoff, **limit
        )
        daily, raw_daily = zip(*context, strict=True) if context else ((), ())
        future_source = current_source.model_copy(
            update={
                "bars": bars,
                "raw_bars": raw,
                "daily_context": daily,
                "raw_daily_context": raw_daily,
                "as_of": market_cutoff,
                "provenance": current_source.provenance.model_copy(
                    update={"basis_date": bars[-1].session_date}
                ),
                "expected_bar_starts": tuple(
                    start
                    for start in current_source.expected_bar_starts
                    if start <= bars[-1].start_at
                ),
            }
        )
    if weekly and future_source.timeframe == "1d":
        try:
            future_source = as_weekly(future_source)
        except DataError:
            return (), (), "INCOMPLETE_DATA: 条件窗口没有可核实的完整交易周"
    scale = 1.0
    if (
        previous.adjustment == "provider_all"
        and previous_source.provenance.price_coordinate_id
        != current_source.provenance.price_coordinate_id
    ):
        scale = provider_price_scale(previous_source, current_source, previous.market_asof)
    if scale is None:
        return (), (), "PRICE_BASIS_UNVERIFIED: 发行时价格坐标无法核实"
    window = outcome_window(
        future_source,
        previous.market_asof,
        horizon,
        outcome_as_of=current.as_of,
        require_actual_receipt=current.mode == "LIVE",
        received_by=current.evidence_as_of,
        issuance_factors=tuple(
            point
            for point in previous_source.factors
            if point.effective_date <= previous.market_asof
        ),
        price_scale=scale,
    )
    source_bars = {
        bar.session_date: bar
        for bar in (future_source.raw_bars if classical else future_source.bars)
    }
    daily = future_source.daily_context if weekly else future_source.bars
    raw_daily = future_source.raw_daily_context if weekly else future_source.raw_bars
    daily_pairs = {bar.session_date: (bar, raw) for bar, raw in zip(daily, raw_daily, strict=True)}
    period_sessions: dict[date, list[date]] = {day: [] for day in window.dates}
    if weekly:
        by_week = {week_key(day, future_source.instrument.week_start): day for day in window.dates}
        for day in future_source.sessions:
            if key := by_week.get(week_key(day, future_source.instrument.week_start)):
                period_sessions[key].append(day)
    else:
        period_sessions = {day: [day] for day in window.dates}
    wanted = [day for period in period_sessions.values() for day in period]
    session_map = {}
    if wanted:
        try:
            calendar = load_calendar(future_source.instrument, min(wanted), max(wanted))
            session_map = {row.date: row for row in calendar.sessions}
        except DataError:
            pass

    def timing(day):
        members = period_sessions[day]
        if not members or any(
            session not in session_map
            or session not in daily_pairs
            or not covers_daily_session(
                *daily_pairs[session],
                future_source,
                session,
                session_map[session].open_at,
                session_map[session].close_at,
            )
            for session in members
        ):
            return None
        return session_map[members[0]].open_at, session_map[members[-1]].close_at

    times = {day: timing(day) for day in window.dates}
    triggered: list[LevelCondition] = []
    events: list[dict] = []
    card = previous.cards[0]
    issue = None
    if any(
        condition.coordinate_id != previous.price_coordinate_id for condition in card.conditions
    ):
        return (), (), "PRICE_BASIS_UNVERIFIED: 条件价格坐标与原摘要不一致"
    for condition in card.conditions:
        active = max(issuance, condition.active_from)
        if active > current.as_of:
            continue
        missing = False
        for index, (day, bar) in enumerate(zip(window.dates, window.bars, strict=True)):
            if day < session_date_at(previous_source.instrument, active):
                continue
            source_bar = source_bars.get(day)
            period = times[day]
            if period is not None and period[1] < active:
                continue
            if (
                bar is None
                or source_bar is None
                or period is None
                or (condition.side != "CLOSE" and index in window.unverified_range_indices)
            ):
                missing = True
                continue
            trigger_at = period[1] if condition.side == "CLOSE" else period[0]
            if trigger_at < active or not condition_hit(condition, bar):
                continue
            status = "OBSERVED_AFTER_GAP" if missing else "TRIGGERED"
            if not missing:
                triggered.append(condition)
            else:
                issue = "INCOMPLETE_DATA: 缺口之后只记录已观测的触达"
            events.append(
                {
                    "type": "condition",
                    "status": status,
                    "kind": condition.kind,
                    "side": condition.side,
                    "op": condition.op,
                    "price": condition.price,
                    "observed": getattr(bar, condition.side.lower()),
                    "coordinate_id": condition.coordinate_id,
                    "session": day.isoformat(),
                    "bar_id": source_bar.bar_id,
                }
            )
            if (
                not missing
                and condition.kind == "INVALIDATION"
                and card.target_zones
                and index not in window.unverified_range_indices
                and active <= period[0]
            ):
                first_target = card.target_zones[0]
                previous_hit = any(
                    earlier is not None
                    and times[earlier_day] is not None
                    and active <= times[earlier_day][0]
                    and earlier_index not in window.unverified_range_indices
                    and target_hit(first_target, card.next_leg_bias, earlier)
                    for earlier_index, (earlier_day, earlier) in enumerate(
                        zip(window.dates, window.bars, strict=True)
                    )
                    if earlier_day < day
                )
                if not previous_hit and target_hit(first_target, card.next_leg_bias, bar):
                    events.append(
                        {
                            "type": "outcome",
                            "status": "AMBIGUOUS_SAME_BAR",
                            "session": day.isoformat(),
                            "bar_id": source_bar.bar_id,
                        }
                    )
            break
        if missing:
            issue = "INCOMPLETE_DATA: 条件窗口有未核实的交易会话"
    by_bar = {}
    for event in events:
        if event["type"] == "condition" and event["status"] == "TRIGGERED":
            by_bar.setdefault(event["bar_id"], {})[event["kind"]] = event["session"]
    for bar_id, kinds in by_bar.items():
        if {"CONFIRMATION", "INVALIDATION"} <= kinds.keys() and not any(
            event["type"] == "outcome" and event["bar_id"] == bar_id for event in events
        ):
            events.append(
                {
                    "type": "outcome",
                    "status": "AMBIGUOUS_SAME_BAR",
                    "session": kinds["INVALIDATION"],
                    "bar_id": bar_id,
                }
            )
    return tuple(triggered), tuple(events), issue


def compare_decisions(
    previous: Brief | None,
    current: Brief,
    *,
    previous_result: AnalysisResult | None = None,
    current_result: AnalysisResult | None = None,
    previous_source: MarketDataBundle | None = None,
    current_source: MarketDataBundle | None = None,
    previous_visible_at: datetime | None = None,
) -> DecisionComparison:
    """Compare two published decisions without reading or rewriting either report."""
    if previous is None:
        return DecisionComparison(change="FIRST_RECORD", reason="没有更早的同类摘要")
    legacy_view = not current.rich_comparison
    classical = previous.engine_version.endswith(
        "/classical_v1"
    ) and current.engine_version.endswith("/classical_v1")
    revision_state, revisions, factor_revisions, revision_reason = _source_revision(
        previous_source,
        current_source,
        decision=previous.market_asof,
        cutoff=previous.as_of,
        through=previous.last_bar_end_at if classical else None,
        prior_received_by=previous.evidence_as_of
        if classical and previous.mode == "LIVE"
        else None,
        current_received_by=current.evidence_as_of
        if classical and current.mode == "LIVE"
        else None,
    )
    scope_change = _brief_scope_change(previous, current)
    config_change = _config_change(previous, current)
    followups = grouping_followups(
        previous,
        current,
        previous_source,
        current_source,
        comparable=scope_change is None and revision_state == "NONE",
        previous_visible_at=previous_visible_at,
    )
    structure_change, structure_reason, structure_events = _structure_transition(
        previous,
        current,
        previous_result,
        current_result,
        previous_source,
        current_source,
        legacy_view=legacy_view,
        followups=followups if config_change is None else (),
    )
    input_change = "NONE"
    if scope_change is not None:
        change, scope_reason = scope_change
        reason = f"{scope_reason}；结构：{structure_reason}"
        input_change = "SCOPE"
    elif revision_state == "NOT_COMPARABLE":
        change = "NOT_COMPARABLE"
        reason = f"{revision_reason}；结构：{structure_reason}"
        input_change = "NOT_COMPARABLE"
    elif config_change is not None:
        change, config_reason = config_change
        reason = config_reason
        if revision_state == "REVISED":
            reason += f"；{revision_reason}"
        reason += f"；结构：{structure_reason}"
        input_change = "CONFIG_CHANGED"
    elif revision_state == "REVISED":
        change = "DATA_REVISED"
        reason = f"{revision_reason}；结构：{structure_reason}"
        input_change = "DATA_REVISED"
    else:
        change = structure_change
        reason = structure_reason
    triggered, condition_events, trigger_issue = _triggered_conditions(
        previous,
        current,
        previous_source,
        current_source,
        scope_comparable=scope_change is None,
        revision_comparable=revision_state != "NOT_COMPARABLE",
        previous_visible_at=previous_visible_at,
    )
    if trigger_issue:
        reason += f"。{trigger_issue}"
    if (
        not legacy_view
        and triggered
        and any(condition.kind == "INVALIDATION" for condition in triggered)
        and change not in {"NOT_COMPARABLE", "CONFIG_CHANGED", "DATA_REVISED"}
    ):
        change = "HARD_INVALIDATED"
        reason = "上次主选的失效条件已经触发；" + reason
    elif (
        not legacy_view
        and current.status == "SEARCH_LIMITED"
        and (
            previous.status != "SEARCH_LIMITED" or current.engine_version.endswith("/classical_v1")
        )
        and change not in {"NOT_COMPARABLE", "CONFIG_CHANGED", "DATA_REVISED"}
    ):
        change = "SEARCH_LIMITED"
        reason = "本次搜索被预算截断；" + reason
    return DecisionComparison(
        change=change,
        reason=reason,
        structure_change=structure_change,
        structure_reason=structure_reason,
        input_change=input_change,
        data_revision=revision_state,
        revision_count=revisions,
        factor_revision_count=factor_revisions,
        triggered_conditions=triggered,
        events=(*structure_events, *condition_events),
        grouping_followups=followups,
    )


def attach_previous(
    run: BriefRun,
    previous: Brief | None,
    previous_path: str | None = None,
    *,
    retained_readable_at: datetime | None = None,
    previous_source: MarketDataBundle | None = None,
    current_source: MarketDataBundle | None = None,
    previous_result: AnalysisResult | None = None,
    intraday_witnesses: Mapping[str, PublishedEquityLifecycle] | None = None,
) -> BriefRun:
    previous_visible_at = retained_readable_at
    if (
        retained_readable_at is None
        and previous is not None
        and previous_path is not None
        and previous.mode == "LIVE"
    ):
        from elliottwaver.visualization.brief_formatter import read_issuance

        try:
            previous_visible_at = read_issuance(Path(previous_path), previous)
        except (OSError, KeyError, ValueError):
            pass
    comparison = compare_decisions(
        previous,
        run.brief,
        previous_result=previous_result,
        current_result=run.result,
        previous_source=previous_source,
        current_source=current_source,
        previous_visible_at=previous_visible_at,
    )
    if (
        not intraday_witnesses
        and previous is not None
        and previous.index_guidance is not None
        and run.brief.index_guidance is not None
    ):
        current = run.brief
        excluded = {
            "brief_digest": True,
            "previous": True,
            "generated_at": True,
            "index_guidance": True,
            "index_decision": True,
            "evolution": True,
            "index_context": True,
            "schema_version": True,
            "reading": True,
            "weekly": {"reading"},
            "background": {"reading"},
            "outlook": {"issued_at"},
        }
        if (
            previous.index_guidance.policy_hash == current.index_guidance.policy_hash
            and previous.index_guidance.competition == current.index_guidance.competition
            and previous.index_guidance.sizing == current.index_guidance.sizing
            and previous.index_guidance.tool_status == current.index_guidance.tool_status
            and previous.model_dump(exclude=excluded) == current.model_dump(exclude=excluded)
        ):
            return replace(run, brief=previous)
    if previous is None:
        previous_info = BriefPrevious(change=comparison.change, reason=comparison.reason)
    else:
        previous_info = BriefPrevious(
            change=comparison.change,
            reason=comparison.reason,
            previous_digest=previous.brief_digest,
            previous_market_asof=previous.market_asof,
            previous_as_of=previous.as_of,
            previous_last_bar_end_at=previous.last_bar_end_at,
            previous_path=previous_path,
            structure_change=comparison.structure_change,
            data_revision=comparison.data_revision,
            revision_count=comparison.revision_count,
            factor_revision_count=comparison.factor_revision_count,
            triggered_conditions=comparison.triggered_conditions,
            events=comparison.events if run.brief.rich_comparison else (),
            input_change=comparison.input_change if run.brief.rich_comparison else None,
            grouping_followups=comparison.grouping_followups,
        )
    brief = run.brief.model_copy(
        update={
            "previous": previous_info,
            "index_guidance": reconcile_index_guidance(
                run.brief,
                previous,
                run.prepared,
                comparison,
                prior_config_hashes=run.prior_pool_config_hashes,
                intraday_witnesses=intraday_witnesses,
            ),
            "index_decision": reconcile_watches(
                run.brief,
                previous,
                run.prepared,
                previous_visible_at,
                input_change=comparison.input_change,
                data_revision=comparison.data_revision,
            ),
        }
    )
    if brief.wave_evidence:
        brief = update_history(
            brief, run.prepared, run.assessments, run.evidence_buffer, previous, previous_visible_at
        )
    brief_digest = digest(brief.model_dump(mode="json", exclude={"brief_digest", "generated_at"}))
    brief = brief.model_copy(update={"brief_digest": brief_digest})
    return replace(run, brief=brief)
