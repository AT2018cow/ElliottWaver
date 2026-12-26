from collections.abc import Iterator
from pathlib import Path
from shlex import quote

from rich.console import Console
from rich.table import Table

from elliottwaver.engine.zigzag import ZIGZAG_AMBIGUITY_WARNING
from elliottwaver.schemas.brief import Brief, forecast_message
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.visualization.brief_formatter import relation_evidence, structure_evidence
from elliottwaver.visualization.brief_text import (
    METRIC_NOTE,
    PLAN_REASON_TEXT,
    adjustment_text,
    alternation_lines,
    anchor_text,
    appearance_lines,
    brief_feed_text,
    candidate_title,
    card_role,
    classical_purpose_text,
    classical_terminology,
    comparison_text,
    condition_price_text,
    correction_ratio_lines,
    degree_text,
    diagnostic_text,
    diagonal_unplaced_line,
    direction_text,
    equity_intraday_watch_text,
    feed_text,
    fifth_ending_line,
    flat_endpoint_line,
    forecast_row,
    guidance_sections,
    guideline_target_lines,
    has_confirmed_parent_step,
    history_reading,
    impulse_detail_sections,
    impulse_detail_summary,
    index_context_sections,
    intraday_track_text,
    market_time_text,
    mode_text,
    observation_evidence_lines,
    observation_scope_text,
    omission_text,
    opening_reading,
    outlook_heading,
    plan_status_reading,
    price_text,
    retracement_lines,
    status_text,
    summary_cards,
    target_range_text,
    timeframe_text,
    us_core_close_text,
    us_coverage_text,
    us_equity_desk_text,
    us_index_desk_text,
    us_scoped_phase_text,
    zigzag_ambiguity_lines,
    zigzag_c_evidence_line,
)
from elliottwaver.visualization.decision_text import (
    decision_evidence,
    decision_reading,
    intraday_update,
    watch_history,
)


def render_result(result: AnalysisResult) -> None:
    console = Console()
    prefix = "指数 · " if result.instrument.asset_type == "INDEX" else ""
    console.print(
        f"{prefix}{result.instrument.canonical_symbol} · {timeframe_text(result.timeframe)} · "
        f"行情截至 {result.market_asof} · {status_text(result.status)}",
        style="bold",
        markup=False,
    )
    console.print(
        f"{mode_text(result.mode)} · {feed_text(result.feed)} · {adjustment_text(result.adjustment)}"
        + (" · 美股 23 小时" if result.instrument.us_equity_calendar else "")
        + (" · 原生 VIX 发布时段" if result.instrument.us_native_index_calendar else ""),
        markup=False,
    )
    ambiguity = {"LOW": "较小", "MEDIUM": "中等", "HIGH": "较大"}[result.ambiguity]
    console.print(
        f"分析价格 {price_text(result.latest_price)} · 数浪分歧{ambiguity}"
        f" · 决策截止 {result.as_of.isoformat()}",
        markup=False,
    )
    if result.evidence_as_of is not None:
        console.print(f"实时证据截止 {result.evidence_as_of.isoformat()}", markup=False)
    if scope := result.observation_scope:
        console.print(observation_scope_text(scope, result.instrument), markup=False)
    for index, scenario in enumerate(result.scenarios, 1):
        zone = scenario.target_zones[0] if scenario.target_zones else None
        target = target_range_text(zone) if zone else "暂无目标"
        console.print(
            f"候选 {index} · {candidate_title(scenario)} · {degree_text(scenario)} · 第一目标 {target}",
            markup=False,
        )
        console.print(
            ("  相对已证父腿低一级 · " if has_confirmed_parent_step(scenario) else "  ")
            + f"子浪{status_text(scenario.subwave_status)} · 质量分 {scenario.score.quality_score:.1f}/100"
            f" · 证据覆盖 {scenario.score.coverage:.0%} · 候选权重 {scenario.relative_weight:.1%}",
            markup=False,
        )
        if scenario.structure is not None:
            for line in structure_evidence(scenario.structure):
                console.print(f"  {line}", markup=False)
        for line in guideline_target_lines(scenario.classical_guidance):
            console.print(f"  {line}", markup=False)
        for line in correction_ratio_lines(scenario.classical_guidance):
            console.print(f"  {line}", markup=False)
        for line in appearance_lines(
            scenario.classical_guidance, scenario.score.appearance_rank_bonus
        ):
            console.print(f"  {line}", markup=False)
        for line in alternation_lines(scenario.classical_guidance):
            console.print(f"  {line}", markup=False)
        for line in retracement_lines(scenario.classical_guidance):
            console.print(f"  {line}", markup=False)
        if purpose := classical_purpose_text(scenario, as_of=result.evidence_as_of or result.as_of):
            console.print(f"  {purpose}", markup=False)
    if summary := impulse_detail_summary(result):
        console.print(summary, markup=False)
        for title, items in impulse_detail_sections(result):
            console.print(title, markup=False)
            for line in items:
                console.print(f"  {line}", markup=False)
    if result.scenarios:
        console.print(METRIC_NOTE, style="dim", markup=False)
    else:
        console.print("当前没有达到规则和证据要求的候选。")
    _render_classical_terms(console, result.engine_version)
    _render_zigzag_ambiguity(console, result)
    warnings = []
    for warning in result.warnings:
        code, _, message = warning.partition(":")
        warnings.append(diagnostic_text(code, message.strip()) if message else warning)
    for warning in dict.fromkeys(warnings):
        console.print(warning, style="yellow", markup=False)


def _render_classical_terms(console: Console, engine_version: str) -> None:
    if terms := classical_terminology(engine_version):
        console.print("经典术语与旧称", style="bold")
        for line in terms:
            console.print(f"  {line}", markup=False)


def _render_zigzag_ambiguity(console: Console, result: AnalysisResult | None) -> None:
    if evidence := zigzag_ambiguity_lines(result):
        console.print("同根双向歧义", style="bold")
        for line in evidence:
            console.print(f"  {line}", markup=False)


def render_outlook(brief: Brief, *, console: Console | None = None) -> None:
    console = console or Console()
    if heading := outlook_heading(brief):
        console.print(heading, style="bold", markup=False)
    for title, lines in summary_cards(brief):
        console.print(title, style="bold", markup=False)
        for line in lines:
            console.print(f"  {line}", markup=False)
    if not brief.cards:
        console.print("当前没有达到规则和证据要求的候选。")


def _summary_lines(
    brief: Brief,
    *,
    is_index: bool,
    automatic: bool,
    config: str | Path | None,
    budget_note: str | None = None,
) -> Iterator[str]:
    intraday = brief.index_context.intraday if brief.index_context else None
    if close := us_core_close_text(brief):
        yield close
    yield from us_equity_desk_text(brief)
    yield from us_index_desk_text(brief)
    yield from equity_intraday_watch_text(brief)
    if automatic and (is_index or brief.us_equity_calendar) and brief.timeframe.endswith("m"):
        yield from intraday_update(brief)
        return
    if brief.index_decision:
        yield from decision_reading(brief)
        if budget_note:
            yield budget_note
        if prior := history_reading(brief):
            yield f"与上次相比 · {prior}"
        history = watch_history(brief)
        if history:
            yield f"上次的观察 · {history[0]}" + (
                f" · 共 {len(history)} 项，见报告" if len(history) > 1 else ""
            )
        return
    if brief.leg_review and brief.timeframe.endswith("m"):
        from elliottwaver.visualization.wave_text import leg_lines

        yield from leg_lines(brief.leg_review, brief)[:1]
    opening = opening_reading(brief)
    if opening:
        yield from opening
        if budget_note:
            yield budget_note
    if not opening and brief.last_bar_end_at is not None:
        end = market_time_text(brief.last_bar_end_at, brief)
        if intraday:
            current = next((item for item in intraday.inputs if item.timeframe == "15m"), None)
            visible_by = (
                max(brief.as_of, brief.generated_at) if brief.mode == "LIVE" else brief.as_of
            )
            if current and current.last_bar_usable_at <= visible_by:
                end += f" · 可见 {market_time_text(current.last_bar_usable_at, brief)}"
        yield f"最近完整 K 线 {end}"
    if not opening and brief.status in {"STALE_DATA", "INSUFFICIENT_DATA"}:
        for issue in brief.issues:
            if issue.code == brief.status:
                yield diagnostic_text(issue.code, issue.message)
                break
    if not opening:
        yield (
            f"主选 · {candidate_title(brief.cards[0])}"
            if brief.cards
            else "目前没有达到规则和证据要求的主选。"
        )
    if prior := history_reading(brief):
        yield f"与上次相比 · {prior}"
    if not opening and (cross := brief.cross_timeframe) and cross.state == "CONFLICT":
        yield f"主周期与{timeframe_text(cross.background_timeframe or '1w')}的方向有分歧。"
    for issue in brief.issues:
        if issue.code == ZIGZAG_AMBIGUITY_WARNING:
            yield diagnostic_text(issue.code, issue.message)

    if guidance := brief.index_guidance:
        digits = 3 if brief.symbol.endswith((".SH", ".SZ", ".BJ")) else 2
        for track in guidance.tracks:
            obs = track.observation
            horizon = "短线" if track.horizon == "SHORT" else "波段"
            state, reason = plan_status_reading(brief, track)
            yield f"{horizon} {track.holding_sessions} 个交易日 · {state} · {reason}"
            if track.candidate_wait_reason and track.candidate_wait_reason != obs.reason:
                reason = PLAN_REASON_TEXT.get(
                    track.candidate_wait_reason, track.candidate_wait_reason
                )
                yield f"  {reason}"
            if plan := track.plan:
                target = plan.targets[0]
                if obs.state in {"WAITING", "NEAR"}:
                    deadline = market_time_text(plan.activation_deadline, brief)
                    distance = track.trigger_distance_points
                    distance_text = f" · 距门槛 {distance:+.3f} 点" if distance is not None else ""
                    yield (
                        f"  触发条件 {condition_price_text(plan.trigger)}{distance_text} · 最迟 {deadline}"
                    )
                    if plan.activation_receipt_deadline is not None:
                        receipt = market_time_text(plan.activation_receipt_deadline, brief)
                        yield f"  最后一场日栏收件截止 {receipt}"
                    if automatic and plan.periods[0].start_at > brief.as_of:
                        yield f"  {plan.periods[0].end_session} 起观察"
                    cap = f"{plan.max_entry_index_price:.{digits}f}"
                    about = "约 " if float(cap) != plan.max_entry_index_price else ""
                    yield f"  追价上限 {about}{cap} 点"
                yield f"  首目标 {target_range_text(target, digits=digits)}"
                yield "  失效条件 " + "、".join(map(condition_price_text, plan.invalidations))
                if plan.stage_exits and obs.state in {"WAITING", "NEAR", "TRIGGERED"}:
                    yield "  阶段退出 " + "、".join(map(condition_price_text, plan.stage_exits))
                if obs.due_session:
                    yield f"  持有到期 {obs.due_session}"
            for transition in track.transitions:
                if transition.from_state is not None:
                    change = PLAN_REASON_TEXT.get(transition.reason, transition.reason)
                    when = market_time_text(transition.observable_at, brief)
                    yield f"  本次变化 · {when} · {change}"
    elif intraday:
        yield f"60 分钟背景 · {direction_text(intraday.background_bias)}"
        for track in intraday.tracks:
            yield intraday_track_text(track)
        if all(track.status == "NO_DAILY_PLAN" for track in intraday.tracks):
            subject = "同标的" if brief.us_equity_calendar else "同指数"
            if brief.mode == "LIVE" and not automatic:
                command = f"elliottwaver brief {brief.symbol}"
                if brief.us_native_index_calendar:
                    command += " --session native"
                if config is not None:
                    command += f" --config {quote(str(config))}"
                yield f"先运行 {command} 查看{subject}的收盘判断和预案状态。"
            elif brief.mode != "LIVE":
                yield f"盘中回放需有当时已经发行的{subject}日线回放预案。"
    elif brief.timeframe == "15m":
        background_bias = brief.cross_timeframe.background_bias if brief.cross_timeframe else None
        background = (
            direction_text(background_bias) if brief.background_state == "AVAILABLE" else "暂不可用"
        )
        yield f"60 分钟背景 · {background}"
        if is_index:
            yield "当前简报未启用日线预案的盘中跟踪。"

    if (
        not opening
        and brief.cards
        and not (guidance and any(track.plan for track in guidance.tracks))
    ):
        card = brief.cards[0]
        if not is_index:
            outlook = brief.outlook
            case = (
                next((item for item in outlook.cases if item.scenario_id == card.scenario_id), None)
                if outlook and outlook.status == "AVAILABLE"
                else None
            )
            if case and case.target is not None:
                timing = "推进后观察" if case.target_mode == "AFTER_ADVANCE" else "观察"
                yield f"{timing}目标区 · {target_range_text(case.target)}"
        conditions = [c for c in card.conditions if c.kind == "INVALIDATION"]
        if conditions:
            yield "主选失效条件 " + "、".join(map(condition_price_text, conditions))


def render_brief_summary(
    brief: Brief,
    *,
    is_index: bool,
    automatic: bool = False,
    config: str | Path | None = None,
    console: Console | None = None,
    budget_note: str | None = None,
) -> None:
    console = console or Console()
    console.print(
        f"{brief.symbol} · {timeframe_text(brief.timeframe)} · 行情截至 {brief.market_asof} · "
        f"{status_text(brief.status)}",
        style="bold",
        markup=False,
    )
    price = price_text(brief.latest_price)
    price_label = f"指数 {price} 点" if is_index else f"分析价格 {price}"
    console.print(
        f"{mode_text(brief.mode)} · {brief_feed_text(brief)} · {price_label}", markup=False
    )
    if phase := us_scoped_phase_text(brief):
        console.print(phase, markup=False)
    for coverage in us_coverage_text(brief):
        console.print(coverage, markup=False)
    if brief.retrospective:
        console.print("模型结果为回顾性重算。", style="yellow")
    for line in _summary_lines(
        brief, is_index=is_index, automatic=automatic, config=config, budget_note=budget_note
    ):
        console.print(line, markup=False)
    if not automatic:
        console.print("详见报告，或用 --details 查看完整终端简报。", style="dim", markup=False)


def render_brief(
    brief: Brief, result: AnalysisResult | None = None, *, budget_note: str | None = None
) -> None:
    console = Console()
    intraday = brief.timeframe.endswith("m")
    console.print(
        f"{brief.symbol} · {'盘中简报' if intraday else '收盘摘要'} · "
        f"{timeframe_text(brief.timeframe)} · 行情截至 {brief.market_asof} · "
        f"{status_text(brief.status)}",
        style="bold",
        markup=False,
    )
    console.print(
        f"{mode_text(brief.mode)} · {brief_feed_text(brief)} · {adjustment_text(brief.adjustment)}",
        markup=False,
    )
    if phase := us_scoped_phase_text(brief):
        console.print(phase, markup=False)
    for coverage in us_coverage_text(brief, details=True):
        console.print(coverage, markup=False)
    for line in us_equity_desk_text(brief, details=True):
        console.print(line, markup=False)
    for line in us_index_desk_text(brief, details=True):
        console.print(line, markup=False)
    for line in equity_intraday_watch_text(brief, details=True):
        console.print(line, markup=False)
    if brief.evidence_as_of is not None:
        console.print(f"实时证据截止 {brief.evidence_as_of.isoformat()}", markup=False)
    if intraday:
        console.print(
            f"市场时间 {market_time_text(brief.as_of, brief)} · 决策截止 {brief.as_of.isoformat()}",
            markup=False,
        )
        if brief.last_bar_end_at is not None:
            available = (
                market_time_text(brief.last_bar_available_at, brief)
                if brief.last_bar_available_at is not None
                else "未记录"
            )
            console.print(
                f"最后一根已完成 K 线 {market_time_text(brief.last_bar_end_at, brief)}"
                f" · 可用 {available}",
                markup=False,
            )
    console.print(f"分析价格 {price_text(brief.latest_price)}", markup=False)
    if close := us_core_close_text(brief):
        console.print(close, markup=False)
    console.print()
    for line in decision_reading(brief):
        console.print(line, markup=False)
    if not brief.index_decision:
        for line in observation_evidence_lines(brief):
            console.print(line, markup=False)
    if budget_note:
        console.print(budget_note, markup=False)
    if sections := guidance_sections(brief):
        console.print("单指数预案", style="bold")
        for name, lines in sections:
            console.print(name, style="bold", markup=False)
            for line in lines:
                console.print(f"  {line}", markup=False)
    for name, lines in index_context_sections(brief):
        console.print(name, style="bold", markup=False)
        for line in lines:
            console.print(f"  {line}", markup=False)
    render_outlook(brief, console=console)
    console.print()
    for line in comparison_text(brief):
        console.print(line, markup=False)
    if watches := watch_history(brief):
        console.print("上次的观察", style="bold")
        for line in watches:
            console.print(f"  {line}", markup=False)
    if brief.retrospective:
        console.print("模型结果为回顾性重算。", style="yellow")
    console.print(forecast_message(brief.forecast_status), style="dim", markup=False)
    if brief.forecasts:
        forecasts = Table("事件", "候选", "期限", "状态", "概率")
        for item in brief.forecasts:
            forecasts.add_row(*forecast_row(brief, item))
        console.print(forecasts)
    console.print()
    console.print("核对依据", style="bold")
    for line in decision_evidence(brief):
        console.print(f"  {line}", markup=False)
    console.print(f"决策截止 {brief.as_of.isoformat()}", markup=False)
    console.print(
        f"分析范围 {brief.window.start} 至 {brief.window.end} · {brief.window.bar_count} 根 K 线",
        markup=False,
    )
    for anchor in brief.window.anchor_details:
        console.print(anchor_text(anchor), markup=False)
    scenarios = {item.scenario_id: item for item in result.scenarios} if result else {}
    if brief.cards:
        console.print(METRIC_NOTE, style="dim", markup=False)
    for index, card in enumerate(brief.cards):
        role = card_role(index)
        if card.structure is not None:
            structure = card.structure
            evidence = (
                f" · 子浪已验证 {structure.verified_depth} 层，"
                f"检查深度为 {structure.requested_depth} 层"
            )
        else:
            evidence = f" · 子浪{status_text(card.subwave_status)}"
        console.print(
            f"{role} · {degree_text(card)} · 质量分 {card.quality_score:.1f}/100"
            f" · 证据覆盖 {card.coverage:.0%} · 候选权重 {card.relative_weight:.1%}{evidence}"
            + (" · 相对已证父腿低一级" if has_confirmed_parent_step(card) else ""),
            markup=False,
        )
        if purpose := classical_purpose_text(card, as_of=brief.evidence_as_of or brief.as_of):
            console.print(f"  {purpose}", markup=False)
        for line in appearance_lines(card.classical_guidance, card.appearance_rank_bonus):
            console.print(f"  {line}", markup=False)
        for line in guideline_target_lines(card.classical_guidance, golden_only=True):
            console.print(f"  {line}", markup=False)
        if card.structure is not None and card.structure.nodes:
            root = card.structure.nodes[0]
            if ending := fifth_ending_line(root):
                console.print(f"  {ending}", markup=False)
            if unplaced := diagonal_unplaced_line(root):
                console.print(f"  {unplaced}", markup=False)
            if c_evidence := zigzag_c_evidence_line(root):
                console.print(f"  {c_evidence}", markup=False)
            if flat := flat_endpoint_line(root):
                console.print(f"  {flat}", markup=False)
        if scenario := scenarios.get(card.scenario_id):
            counts = {
                status: sum(rule.status == status for rule in scenario.rules)
                for status in ("PASS", "FAIL", "PENDING")
            }
            console.print(
                f"  规则复核 · 通过 {counts['PASS']} · 违反 {counts['FAIL']}"
                f" · 证据不足 {counts['PENDING']}",
                markup=False,
            )
    _render_classical_terms(console, brief.engine_version)
    _render_zigzag_ambiguity(console, result)
    if summary := impulse_detail_summary(result):
        console.print(f"{summary}，见详报核对依据。", markup=False)
    if omitted := omission_text(brief):
        console.print(omitted, style="dim", markup=False)
    for issue in dict.fromkeys(
        diagnostic_text(issue.code, issue.message) for issue in brief.issues
    ):
        console.print(issue, style="yellow", markup=False)
    if brief.wave_relations:
        label = "盘中跨周期父子浪" if intraday else "日周父子浪"
        console.print(
            f"{label}对应共 {len(brief.wave_relations)} 条，见报告的核对依据或 JSON。",
            style="dim",
            markup=False,
        )
    if related := relation_evidence(brief, terminal=True):
        guidance = tuple(
            row.classical_guidance for row in brief.wave_relations if row.classical_guidance
        )
        heading = (
            "跨周期越轨与短推观察"
            if any(item.triangle_thrust for item in guidance)
            else "跨周期越轨观察"
            if any(item.channels for item in guidance)
            else "跨周期回撤参考"
            if any(item.targets or item.observations for item in guidance)
            else "跨周期形态核对"
        )
        console.print(heading, style="bold")
        for line in related:
            console.print(f"  {line}", markup=False)
