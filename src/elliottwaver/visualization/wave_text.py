"""One interpretation for terminal, compact report, and multi-index cards."""

from elliottwaver.visualization.brief_text import (
    PATTERN,
    condition_price_text,
    direction_text,
    market_time_text,
    stage_text,
)

TIERS = {
    "OBSERVABLE": "当前可观察",
    "BOUNDARY": "仅有边界",
    "PENDING": "待补证",
    "ENDED": "原阶段已结束",
}
EFFECT = {
    "ADVANCE": "推进一步",
    "INVALIDATION": "硬失效",
    "STAGE_EXIT": "需要重数",
    "CURRENT_EVIDENCE": "当前阶段线索",
}
BASIS = {
    "SCORE": "排序分",
    "COVERAGE": "覆盖度",
    "ID": "稳定编号",
    "ONLY": "缺少对手",
    "UNVERIFIED": "排名依据待核",
    "SAME": "同一数法",
}
REASONS = {
    "NO_ELIGIBLE_COUNT": "原近分范围没有合格代表",
    "SEARCH_LIMITED": "搜索受限",
    "BOUNDARY_ONLY": "仅有退出或失效边界",
    "CURRENT_ONLY": "只有当前线索",
    "PROOF_PENDING": "必要结构待证",
    "SINGLE_DIRECTION": "单侧可核",
    "UNRESOLVED_COMPETITION": "近分分歧未解",
    "RETAINED": "沿用原主选",
    "ROLE": "条件角色",
    "SUCCESSOR": "后继证明",
    "PROOF": "结构证明",
    "DISTANCE": "距离档",
    "QUALITY": "质量分",
    "RANK": "原排名",
    "COVERAGE": "覆盖不足",
    **TIERS,
}
CHANGES = {
    "NEW": "首次记录",
    "CONTINUES": "延续",
    "PROMOTED": "备选升为主选",
    "SUPPORTED": "支持增加",
    "THINNER": "本次证据变薄",
    "SUCCESSOR": "出现后继",
    "BRANCHED": "多个后继",
    "CONFLICT": "已证结构冲突",
    "CHALLENGED": "原阶段受到挑战",
    "NOT_REPRODUCED": "本次未重现",
    "SEARCH_LIMITED": "搜索受限",
    "REVISED": "原价修订",
    "NOT_COMPARABLE": "口径不可比",
    "POLICY_CHANGED": "政策改变",
    "TERMS_CHANGED": "条款改变",
}
STATES = {
    "WAITING": "观察中",
    "TOUCHED": "已触及",
    "EXPIRED": "到期未达",
    "AMBIGUOUS": "同栏先后未知",
    "INCOMPLETE": "缺证待补",
    **CHANGES,
}
STATUS = {
    "VERIFIED": "本腿已证",
    "PENDING": "待核",
    "BUDGET_LIMITED": "查证预算已用完",
    "MISSING_INPUT": "缺少完整子周期行情",
    "NOT_COMPARABLE": "行情口径不可比",
    "CONTRADICTED": "该分解有反例",
}
GAPS = {
    "MISSING_PREFIX": "缺同源小时行情",
    "PARENT_GRAMMAR": "父位或许可分解待证",
    "CHILD_CONFIRMATION": "缺子级端点确认",
    "OPEN_LEG": "等待端点确认",
    "NON_UNIQUE_EXTREME": "极值不能唯一定位",
    "INTERNAL_PROOF": "内部细分待证",
    "PERIOD_GAP": "父栏内缺少子栏",
    "SOURCE_MISMATCH": "来源不一致",
    "PARENT_CONFIRMATION": "父级确认待核",
    "ORTHODOX_ENDPOINT_UNEXPLAINED": "正统端点待解释",
}


def name(row):
    return f"第 {row.rank} 名{'上涨' if row.direction == 'UP' else '下跌'}{PATTERN[row.pattern]}（{stage_text(row.stage)}）"


def level_text(c):
    price = condition_price_text(c)
    exact = str(c.price)
    return (
        price
        + ("" if price.endswith(exact) else f"（原值 {exact}）")
        + ("，相等也算" if "=" in c.op else "，相等不算")
    )


def lead(e):
    if not e.comparisons:
        return "没有可比较的数法"
    pair = e.comparisons[0]
    if pair.order_by == "ID":
        return "证据评分并列，按稳定编号排序"
    if pair.order_by in {"ONLY", "UNVERIFIED"}:
        return BASIS[pair.order_by]
    a, b = [next(x.score for x in e.sides if x.scenario_id == k) for k in (pair.left, pair.right)]
    if pair.order_by == "COVERAGE":
        return f"排序分并列，覆盖度 {a.coverage:.2%} 高于原第二名 {b.coverage:.2%}"
    if pair.appearance_reversal:
        return f"原第一名靠外观加分反超（质量 {a.quality_score:.3f} + 外观 {a.appearance_rank_bonus:g}），第二名排序分 {b.ranking_score:.3f}"
    text = f"原第一名排序分 {a.ranking_score:.4f}，第二名 {b.ranking_score:.4f}"
    if pair.strongest:
        text += f" · {pair.strongest[0]} 多 {pair.strongest[1]:.3f} 分"
    elif pair.different_basis:
        text += " · 分项口径不同，无法归因到单条规则"
    if pair.counter:
        text += f" · 第二名在 {pair.counter[0]} 多 {abs(pair.counter[1]):.3f} 分"
    return text


def boundary(b, r):
    hits = [x for x in r.levels if x.hit and x.role in {"STAGE_EXIT", "INVALIDATION"}]
    if hits:
        x = min(hits, key=lambda x: x.hit.end_at)
        return (
            f"{market_time_text(x.hit.end_at, b)} 已满足{condition_price_text(x.condition)}，{EFFECT[x.role]}"
            + ("，更早有缺口" if x.hit.after_gap else "")
        )
    if "EXPIRED" in r.reasons:
        return "观察期限已过"
    if "PATH_GAP" in r.reasons:
        return "末端之后行情有缺口"
    if "SUCCESSOR_PENDING" in r.reasons:
        return "完成形态之后尚无已证后继"
    if r.endpoint is None:
        return "缺可核的已确认端点"
    return TIERS[r.tier]


def dispute(b):
    e = b.wave_evidence
    rows = {c.scenario_id: c for c in e.counts}
    levels = {x.level_id: x for r in e.counts for x in r.levels}
    if e.events:
        event = e.events[0]
        text = level_text(levels[event.anchor].condition)
        for effect in event.effects:
            row = rows[effect.scenario_id]
            text += f" · {name(row)}" + ("（较低排名反例）" if not row.near else "")
            text += "、".join(EFFECT[levels[k].role] for k in effect.levels) or "另一侧待核"
        return (
            ("共同条件 · " if event.kind == "COMMON" else "")
            + text
            + (" · 距离较远" if event.far else "")
        )
    if e.contrasts:
        pair = e.contrasts[0]
        a, c = rows[pair.left], rows[pair.right]
        x, y = levels[pair.left_level], levels[pair.right_level]
        return (
            f"同价异义 · {level_text(x.condition)}（距收盘 {x.distances[0].percent:+.2f}%）"
            f" · {name(a)}{EFFECT[x.role]}，{name(c)}若仍有效则{EFFECT[y.role]}"
            + (" · 较低排名反例" if not c.near else "")
            + ("，必要结构待证" if c.proof != "VERIFIED" else "")
            + (" · 仅比较原条款，当前缺证" if not pair.enabled else "")
        )
    for h in e.horizons:
        for k in h.representatives:
            row = rows[k]
            x = min(
                (x for x in row.levels if x.witness),
                key=lambda x: (
                    x.role != "ADVANCE",
                    x.distances[0].tier,
                    abs(x.distances[0].percent),
                ),
            )
            return f"{name(row)} · {level_text(x.condition)}时{EFFECT[x.role]}，尚不能区分其他数法"
    return "暂无可核观察位，等下一根完整日线核对端点和后继"


def leg_lines(legs, brief, detail=False):
    if not legs:
        return ()
    title = "复盘补证" if legs.context == "RECAP" else "子浪核查"
    if legs.context != "DAILY":
        title += " · 截至 " + market_time_text(legs.cutoff, brief)
        if legs.parent_digest and legs.reason.startswith("DAILY_PARENT/"):
            title += " · 引用日线 " + legs.reason.split("/", 1)[1]
        elif not legs.parent_digest:
            title += " · 独立核查"
    if not legs.questions:
        return (f"{title} · 暂无可定位的必要浪段，等端点确认",)
    lines = []
    for q, c in zip(legs.questions, legs.checks, strict=True):
        reason = GAPS.get(c.reason, c.reason)
        line = f"{title} · {q.timeframe} {PATTERN[q.pattern]} {q.label} 浪 · {STATUS[c.status]}"
        if c.status != "VERIFIED":
            line += f"（{reason}）"
        if detail:
            line += f" · {q.owner} · {q.left.bar_id} 至 {q.right.bar_id} · 许可 {'、'.join(PATTERN[x] for x in q.allowed) or '待核'} · 展开 {c.spent}/{c.allowance}"
            if c.mapping:
                line += " · 子栏 " + " → ".join(c.mapping)
            if c.confirmations:
                line += " · 确认 " + "、".join(c.confirmations)
            if c.known_at:
                line += " · 证据可见 " + market_time_text(c.known_at, brief)
        lines.append(line)
    if detail:
        lines.append(
            "核查截止 "
            + market_time_text(legs.cutoff, brief)
            + " · 输入 "
            + "、".join(legs.sources)
        )
        if legs.parent_digest:
            lines.append(
                f"日线原件 {legs.parent_digest} · 可读于 {market_time_text(legs.parent_readable, brief)}"
            )
    return tuple(lines)


def current_text(b):
    e = b.wave_evidence
    if not e or not e.counts:
        return ()
    first = e.counts[0]
    detail = boundary(b, first)
    if first.endpoint:
        pt = first.endpoint
        detail = f"极值 {market_time_text(pt.extreme_end, b)}，确认 {market_time_text(pt.confirmation_end, b)} · {detail}"
    lines = [f"原主选 · {name(first)} · {detail}", f"原排序 · {lead(e)}"]
    if len(e.counts) >= 3 and all(c.tier in {"ENDED", "PENDING"} for c in e.counts[:3]):
        lines.append("当前前三名均无可沿用的观察位")
    lines.append("下一观察 · 仅观察，非正式预案 · " + dispute(b))
    if b.leg_review and b.leg_review.questions:
        lines.extend(leg_lines(b.leg_review, b)[:1])
    return tuple(lines)


def horizon_text(b, length):
    e = b.wave_evidence
    if not e:
        return ""
    h = next(h for h in e.horizons if h.sessions == length)
    rows = {c.scenario_id: c for c in e.counts}
    picks = "、".join(f"第 {rows[k].rank} 名{TIERS[rows[k].tier]}" for k in h.representatives)
    return (
        (picks + "，" if picks else "")
        + REASONS[h.reason]
        + "，"
        + direction_text(h.direction)
        + " · "
    )


def change_lines(history):
    lines = []
    if not history:
        return ()
    for c in history.changes:
        rank = f"第 {c.previous_rank} 名 → " if c.previous_rank else ""
        rank += f"第 {c.rank} 名" if c.rank else "暂未重现"
        text = f"{c.first_session} 首次第 {c.first_rank} 名 · {rank} · {CHANGES[c.kind]}"
        if c.watch_id:
            text += (
                f" · 短线{STATES[c.short_state]}，波段{STATES[c.swing_state]} · {c.watch_id[:12]}"
            )
        if c.proof_changes:
            text += " · 新证据 " + "、".join(c.proof_changes)
        lines.append(text)
    return tuple(lines)


def wave_details(b):
    e = b.wave_evidence
    if not e:
        return leg_lines(b.leg_review, b, True)
    lines = [
        f"全池复核 {e.reviewed}/{e.pool} · "
        + "、".join(f"{TIERS[k]} {n}" for k, n in sorted(e.tiers.items()))
        + f" · 省略逐项明细 {e.omitted} 个"
    ]
    rows = {r.scenario_id: r for r in e.counts}
    sides = {s.scenario_id: s for s in e.sides}
    for p in e.comparisons:
        if p.purpose == "TODAY":
            lines.append(
                f"{p.sessions} 日选择 · "
                + (name(rows[p.right]) if p.right else "未选代表")
                + " · "
                + REASONS.get(p.selection_by, p.selection_by)
            )
            continue
        if not p.right:
            lines.append("仅一套数法，缺少可比较对手")
            continue
        a, c = rows[p.left], rows[p.right]
        reason = "证据评分并列，按稳定编号排序" if p.order_by == "ID" else BASIS[p.order_by]
        comparison = (
            f"{name(a)} 与 {name(c)} · 原顺序由{reason}决定"
            if p.order_by in {"SCORE", "COVERAGE"}
            else f"{name(a)} 与 {name(c)} · {reason}"
        )
        if p.appearance_reversal:
            comparison += " · 外观加分改变了原顺序"
        if p.different_rule:
            comparison += " · 规则结果不同 " + p.different_rule
        for label, delta in [("可比优势", p.strongest), ("对方优势", p.counter)]:
            comparison += (
                f" · {label} {delta[0]} {abs(delta[1]):.4g} 分" if delta else f" · 未找到{label}"
            )
        lines.append(comparison)
        roles = [f"{bar} 分别标为 {one}、{two}" for bar, one, two in p.shared_roles if one != two]
        if roles:
            lines.append("同一确认端点 · " + "、".join(roles))
        if p.first_difference:
            lines.append(
                "共同区间首次分歧 · " + " / ".join(x or "尚无下一端点" for x in p.first_difference)
            )
        if not p.shared_roles:
            lines.append("无可核的共同确认端点，仅并列条件")
        if p.different_basis:
            lines.append("缺测或口径不同，不归因 · " + "、".join(p.different_basis))
    for r in e.counts:
        s = sides.get(r.scenario_id)
        line = f"{name(r)} · {TIERS[r.tier]} · 原权重 {r.weight:.3%} · 质量 {r.quality:.5f} · 覆盖 {r.coverage:.2%}"
        if s:
            line += (
                f" · 外观 +{s.score.appearance_rank_bonus:g} · 排序分 {s.score.ranking_score:.6f}"
            )
        line += " · 必要结构" + ("已证" if r.proof == "VERIFIED" else "待证")
        lines.append(line + f" · {r.scenario_id}")
        if s:
            lines.append(
                "确认端点 · "
                + (
                    "、".join(
                        f"{x.label} 浪 {x.price}（{x.extreme} → {x.confirmation}，可见 {market_time_text(x.known_at, b)}）"
                        + (f" · 缺 {x.missing}" if x.missing else "")
                        for x in s.pivots
                    )
                    or "待证"
                )
            )
            if s.rules:
                lines.append(
                    "硬规则 · "
                    + "、".join(
                        f"{x.name} {x.status}"
                        + (
                            f" 实测 {x.observed} 边界 {x.boundary}"
                            if x.observed is not None and x.boundary is not None
                            else ""
                        )
                        + (" 见 " + "/".join(x.bars) if x.bars else "")
                        for x in s.rules
                    )
                )
            if s.parents:
                lines.append("已证父位 · " + "、".join(f"{k} 第 {i} 腿" for k, i in s.parents))
            if s.reconciled:
                lines.append(
                    f"适用权重和 {s.denominator:g} · "
                    + "、".join(
                        f"{item.feature} {value:.3f}"
                        if value is not None
                        else f"{item.feature} "
                        + ("不适用" if item.status == "NOT_APPLICABLE" else "缺测")
                        for item, value in zip(s.score.evidence, s.contributions, strict=True)
                    )
                )
        if r.endpoint:
            lines.append(
                f"距极值 {r.endpoint.bars_from_extreme} 栏，距确认 {r.endpoint.bars_from_confirmation} 栏 · {boundary(b, r)} · 已解释至 {r.explained_through}"
                + (f"，{r.unaccounted_from} 起细分待证" if r.unaccounted_from else "")
            )
        for x in r.levels:
            text = f"第 {r.rank} 名 · {EFFECT[x.role]} · {level_text(x.condition)}"
            if x.hit:
                text += (
                    f" · 历史已触及 {x.hit.raw_id} · 可见于 {market_time_text(x.hit.observable_at, b)}"
                    + ("，先后待核" if x.hit.after_gap else "")
                )
            elif x.witness:
                text += f" · 原始栏 {x.witness.extreme} → {x.witness.confirmation} · 确认可见 {market_time_text(x.witness.known_at, b)}"
                text += " · " + "、".join(
                    f"{band.sessions} 日{('常见', '较远', '距离未知')[band.tier]}（{band.samples}/60）"
                    for band in x.distances
                )
                if r.tier not in {"OBSERVABLE", "BOUNDARY"}:
                    text += " · 原条件，当前不沿用"
            else:
                text += " · 静态见证待核"
            lines.append(text)
    lines.extend(leg_lines(b.leg_review, b, True))
    lines.extend(change_lines(b.evolution))
    if b.evolution:
        for w in b.evolution.additional:
            t = w.terms
            lines.append(
                f"补充观察 {w.watch_id[:12]} · 首次 {t.origin_session} · 短线至 {t.periods[t.short_sessions - 1].end_session}，波段至 {t.periods[-1].end_session} · "
                + "、".join(level_text(r.condition) for r in t.count.references)
            )
            for x in w.touches:
                lines.append(
                    f"原条件 {x.reference_index + 1} · {x.session} 触及 {x.raw_bar_id} · 可见于 {market_time_text(x.observable_at, b)}"
                )
    return tuple(lines)
