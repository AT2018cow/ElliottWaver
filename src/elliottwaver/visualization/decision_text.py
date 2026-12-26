"""Daily and intraday readings shared by the terminal and verified report entry."""

from __future__ import annotations

from elliottwaver.engine.zigzag import ZIGZAG_AMBIGUITY_WARNING
from elliottwaver.index_observations import consequence
from elliottwaver.schemas.brief import Brief, DecisionCount, IndexDecision
from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES
from elliottwaver.visualization.brief_text import (
    PATTERN,
    _linked_weekly_reading,
    _market_line,
    _proof_gap_reading,
    _proof_reading,
    _reading_groups,
    _search_line,
    condition_price_text,
    diagnostic_text,
    direction_text,
    history_reading,
    intraday_track_text,
    market_time_text,
    opening_reading,
    plan_status_reading,
    price_text,
    timeframe_text,
)
from elliottwaver.visualization.wave_text import (
    change_lines,
    current_text,
    horizon_text,
    leg_lines,
    wave_details,
)


def _name(count: DecisionCount) -> str:
    return "主选" if count.rank == 1 else f"第 {count.rank} 名"


def _event_line(decision: IndexDecision, latest_price: float) -> str | None:
    if not decision.events:
        return None
    event = decision.events[0]
    counts = {c.scenario_id: c for c in decision.counts}
    ref = counts[event.owner].references[event.reference_index]
    outcomes = {}
    for owner, index in event.implications:
        effect = consequence(counts[owner].references[index])
        names = outcomes.setdefault(effect, [])
        name = _name(counts[owner]) + PATTERN[counts[owner].pattern]
        if name not in names:
            names.append(name)
    reading = "，".join(f"{'、'.join(names)}{effect}" for effect, names in outcomes.items())
    if len({owner for owner, _ in event.implications}) < len(counts):
        reading += "。其余数法仍按各自条件核查"
    gap = (ref.condition.price / latest_price - 1) * 100
    return f"日线{condition_price_text(ref.condition)}（距现价 {gap:+.2f}%）时，{reading}"


def decision_evidence(brief: Brief) -> tuple[str, ...]:
    decision = brief.index_decision
    if not decision:
        return wave_details(brief)
    lines = [f"同口径合格候选 {decision.competition.qualified_count} 个"]
    for item in (
        decision.competition.primary,
        decision.competition.opposing,
        decision.competition.unresolved,
    ):
        if item:
            lines.append(
                f"第 {item.rank} 名{direction_text(item.direction)} · 质量分 {item.score:g} · "
                f"证据覆盖 {item.coverage:.1%} · 原始端点 " + "、".join(item.raw_pivot_ids)
            )
    for count in decision.counts:
        for ref in count.references:
            lines.append(
                f"{_name(count)}{PATTERN[count.pattern]} · 日线{condition_price_text(ref.condition)}后{consequence(ref)}"
                f" · 极值栏 {ref.extreme_raw_bar_id} · 确认栏 {ref.confirmation_raw_bar_id}"
                f" · 确认可见 {market_time_text(ref.known_at, brief)}"
            )
    return (*lines, *wave_details(brief))


def watch_history(brief: Brief) -> tuple[str, ...]:
    if not brief.index_decision:
        return ()
    labels = {
        "WAITING": "仍在等待",
        "TOUCHED": "已触及",
        "EXPIRED": "到期未触及",
        "AMBIGUOUS": "同栏先后待核",
        "INCOMPLETE": "区间缺证，首次触及待核",
        "REVISED": "历史行情修订",
        "NOT_COMPARABLE": "发行或行情口径待核",
        "POLICY_CHANGED": "判断政策变化",
    }
    lines = []
    # Use the summary slot for an observed change before repeating ongoing waits.
    ordered = sorted(
        brief.index_decision.watches,
        key=lambda w: (
            w.state == "WAITING",
            -w.terms.origin_session.toordinal(),
            w.terms.count.rank,
        ),
    )
    for w in ordered:
        if w.checked_snapshot is None and w.state == "WAITING":
            continue
        count = w.terms.count
        line = (
            f"{w.terms.origin_session} 的{_name(count)}{PATTERN[count.pattern]} · {labels[w.state]}"
        )
        if w.short_state != w.state:
            line += f" · 原短线观察{labels[w.short_state]}"
        if w.state == "INCOMPLETE" and w.first_gap_reason:
            reason = {
                "SESSION_MISSING": "缺少会话日栏",
                "RECEIPT_NOT_AVAILABLE": "截止时点尚无收件",
                "UNVERIFIED_BAR": "日栏区间或价格证据未核实",
            }[w.first_gap_reason]
            line += f" · {reason}"
        if w.touches:
            details = []
            for h in w.touches:
                ref = count.references[h.reference_index]
                details.append(f"{condition_price_text(ref.condition)}，{consequence(ref)}")
            line += f" · {w.touches[0].session} " + "、".join(details)
            line += " · 证据可见 " + market_time_text(w.touches[0].observable_at, brief)
        elif w.checked_through:
            line += f" · 连续核至 {w.checked_through}"
        lines.append(line)
    return tuple(lines)


def _ambiguity_notes(brief: Brief) -> tuple[str, ...]:
    return tuple(
        diagnostic_text(issue.code, issue.message)
        for issue in brief.issues
        if issue.code == ZIGZAG_AMBIGUITY_WARNING
    )


def decision_reading(brief: Brief) -> tuple[str, ...]:
    decision = brief.index_decision
    if decision is None:
        return opening_reading(brief)
    card = brief.cards[0] if brief.cards else None
    pool = decision.competition
    if card:
        main = f"{PATTERN[card.pattern_type]}，下一段{direction_text(card.next_leg_bias)}，{_proof_reading(card)}"
    else:
        main = "当前没有合格数法"
    competition = []
    for item in (pool.opposing, pool.unresolved):
        if item:
            competition.append(f"第 {item.rank} 名{direction_text(item.direction)}")
    if any(len(group.indices) > 1 for group in _reading_groups(brief)):
        main += " · 展示数法有同条件同核验状态"
    if competition:
        main += " · 合格池近分候选" + "、".join(competition)
    if brief.wave_evidence and brief.wave_evidence.counts:
        main = "原结构主选 " + main
    lines = [f"判断 · {main} · {_search_line(brief)}"]
    event = _event_line(decision, brief.latest_price)
    gap = _proof_gap_reading(card) if card else ""
    if current := current_text(brief):
        lines.extend(current)
        if changes := change_lines(brief.evolution):
            lines.append("解释变化 · " + changes[0])
    elif event:
        lines.append("下一观察 · 仅观察，非正式预案 · " + event)
        if not any(ref.advances_stage for c in decision.counts for ref in c.references):
            lines[-1] += " · 尚无可核推进位"
    elif brief.reading.market.state == "CHECKED":
        lines.append("下一观察 · 暂无可核观察位，等下一根完整日线核查已确认端点")
    else:
        lines.append("下一观察 · 先补齐应见行情，再核对结构")
    if gap:
        lines[-1] += " · " + gap

    tracks = {t.horizon: t for t in brief.index_guidance.tracks} if brief.index_guidance else {}
    for key, title, length in (
        ("SHORT", "短线", decision.short_sessions),
        ("SWING", "波段", decision.swing_sessions),
    ):
        end = str(decision.periods[length - 1].end_session) if decision.periods else "日历待核"
        track = tracks.get(key)
        plan = track.plan if track else None
        if key == "SHORT":
            question = "复核日线能否推进或需重数"
            if plan and plan.intraday_policy:
                method = {"TOUCH": "触价", "CLOSE": "收盘确认", "RETEST": "突破回踩"}[
                    plan.intraday_policy.method
                ]
                question = f"盘中按冻结的 15 分钟{method}核查，日线按收盘确认"
            elif decision.periods:
                question += f"，下次收盘 {decision.periods[0].end_session}"
        elif brief.weekly and brief.weekly.cards:
            weekly = brief.weekly.cards[0]
            link = _linked_weekly_reading(brief, card, weekly) if card else None
            question = (
                f"完整周截至 {brief.weekly.market_asof}，周线候选下一段"
                f"{direction_text(weekly.next_leg_bias)}，{link or '日周父子关系待核'}"
            )
        else:
            question = "等待完整周线与日线的父子关系证据"
        question = horizon_text(brief, length) + question
        state, reason = plan_status_reading(brief, track) if track else ("", "正式预案未启用")
        if plan and track.observation.state in {"WAITING", "NEAR", "TRIGGERED"}:
            due = track.observation.due_session
            deadline = market_time_text(plan.activation_deadline, brief)
            conditions = "、".join(condition_price_text(c) for c in plan.invalidations)
            chase_label = "追价上限" if plan.equity else "指数追价上限"
            lines.append(
                f"{title} · {question} · {plan.decision_session} 冻结预案{state} · {condition_price_text(plan.trigger)} · "
                f"{chase_label} {price_text(plan.max_entry_index_price)} · "
                f"失效条件 {conditions} · 最迟触发 {deadline}"
                + (f" · 持有到期 {due}" if due else f" · 激活日起 {plan.holding_sessions} 个交易日")
                + (f" · {reason}" if track.observation.quality != "OK" else "")
            )
        else:
            reason = f"原预案{state}，{reason}" if plan else reason
            lines.append(f"{title} {length} 个交易日 · {question} · 观察至 {end} · {reason}")
    lines.append("行情 · " + _market_line(brief, brief))
    return (*lines, *_ambiguity_notes(brief))


def intraday_update(brief: Brief, *, recap: bool = False) -> tuple[str, ...]:
    when = (
        market_time_text(brief.last_bar_end_at, brief)
        if brief.last_bar_end_at
        else str(brief.market_asof)
    )
    title = "分时行情" if recap else "盘中增量"
    result = [
        f"{title} · {timeframe_text(brief.timeframe)}截至 {when} · 最新分析价 {price_text(brief.latest_price)}"
    ]
    if brief.cards:
        card = brief.cards[0]
        judgment = f"{PATTERN[card.pattern_type]}，下一段{direction_text(card.next_leg_bias)}"
    else:
        judgment = "当前没有合格数法"
    result.append(f"盘中主选 · {judgment} · {_search_line(brief)}")
    context = brief.index_context.intraday if brief.index_context else None
    background_frame = BACKGROUND_TIMEFRAMES.get(brief.timeframe, "60m")
    background_title = timeframe_text(background_frame).removesuffix("线") + "背景 · "
    if context:
        background = next((x for x in context.inputs if x.timeframe == background_frame), None)
        result.append(
            background_title
            + direction_text(context.background_bias)
            + (
                f" · 截至 {market_time_text(background.last_bar_end_at, brief)}"
                if background
                else " · 可用时段待核"
            )
        )
        for track in context.tracks:
            line = intraday_track_text(track)
            if track.parent_visible_at:
                line += f" · 日线预案可见于 {market_time_text(track.parent_visible_at, brief)}"
            result.append(line)
    else:
        result.append(
            background_title
            + (
                direction_text(brief.cross_timeframe.background_bias)
                if brief.cross_timeframe and brief.background_state == "AVAILABLE"
                else "暂不可用"
            )
        )
        if not recap:
            result.append("盘中预案跟踪未启用")
    if not recap:
        result.extend(leg_lines(brief.leg_review, brief)[:1])
    if brief.reading:
        result.append(_market_line(brief, brief))
    if prior := history_reading(brief):
        result.append("与上次盘中相比 · " + prior)
    return (*result, *_ambiguity_notes(brief))
