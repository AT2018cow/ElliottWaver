"""Read only verified single-instrument evidence into portable summaries."""

from pathlib import Path
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import bar_available, coherent_bar_prices, covers_daily_session
from elliottwaver.evaluation.events import condition_hit
from elliottwaver.schemas.brief import Brief, BriefCard
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.multi_index import (
    BoardReview,
    Close,
    Event,
    PeriodResult,
    Point,
    WaveReading,
)
from elliottwaver.util import digest
from elliottwaver.visualization.brief_formatter import read_issuance
from elliottwaver.visualization.brief_text import (
    PATTERN,
    _proof_gap_reading,
    _proof_reading,
    comparison_text,
    condition_price_text,
    history_reading,
    market_time_text,
    stage_text,
    us_index_desk_text,
)
from elliottwaver.visualization.decision_text import (
    decision_evidence,
    decision_reading,
    intraday_update,
    watch_history,
)
from elliottwaver.visualization.wave_text import (
    boundary,
    change_lines,
    dispute,
    horizon_text,
    lead,
    leg_lines,
)


def wave(card: BriefCard) -> WaveReading:
    tree = card.structure
    root = next((n for n in tree.nodes if n.node_id == tree.root_id), None) if tree else None
    points = []
    if root:
        labels = {link.right_id: link.wave_label for link in root.child_links}
        for i, pt in enumerate(root.points):
            points.append(
                Point(
                    label=str(labels.get(pt.point_id, i)),
                    state=pt.pivot.state,
                    price=pt.pivot.price,
                    extreme=pt.extreme_bar_end_at,
                    confirmed=pt.confirmation_bar_end_at,
                    raw=pt.bar_id,
                    witness=pt.raw_confirmation_bar_id,
                )
            )
    title = (
        ("上涨" if card.pattern_direction == "UP" else "下跌")
        + PATTERN[card.pattern_type]
        + " · "
        + (
            (points[-1].label + " 点收尾")
            if card.stage == "COMPLETE" and points
            else stage_text(card.stage)
        )
    )
    return WaveReading(
        scenario=card.scenario_id,
        key=card.structure_key,
        rank=card.original_rank,
        weight=card.relative_weight,
        pattern=card.pattern_type,
        direction=card.pattern_direction,
        stage=card.stage,
        bias=card.next_leg_bias,
        title=title,
        proof=_proof_gap_reading(card) or _proof_reading(card),
        points=points,
        targets=[
            f"{z.low:g}–{z.high:g}（{'有条件' if z.conditional else '结构投射'}）"
            for z in card.target_zones
        ],
        degree=card.degree,
        differences=card.difference,
    )


def daily_evidence(b: Brief, p: PeriodResult, source: MarketDataBundle) -> None:
    if source.snapshot_id != b.input_snapshot_id or source.instrument.canonical_symbol != b.symbol:
        raise ValueError("日线输入身份不一致")
    if not source.bars or b.adjustment != "none":
        return
    pairs = {a.session_date: (a, r) for a, r in zip(source.bars, source.raw_bars, strict=True)}
    cal = load_calendar(source.instrument, source.bars[0].session_date, b.market_asof)
    verified = {}
    for session in cal.sessions:
        day = session.date
        if day not in pairs:
            continue
        a, r = pairs[day]
        known = bar_available(a, r, b.mode == "LIVE" or b.evidence_as_of is not None)
        if not (
            covers_daily_session(a, r, source, day, session.open_at, session.close_at)
            and coherent_bar_prices(a, r, b.adjustment, allow_close_only=True)
            and max(a.usable_at, r.usable_at) <= b.as_of
            and known <= p.evidence
        ):
            continue
        if r.close > 0:
            p.closes.append(
                Close(
                    day=day,
                    end=a.end_at,
                    known=known,
                    value=r.close,
                    fingerprint=digest(
                        [r.start_at, r.end_at, r.open, r.high, r.low, r.close, r.range_source]
                    ),
                )
            )
        if a.range_source == r.range_source == "OHLC":
            verified[day] = (a, r)
    if not p.waves or not p.waves[0].points or p.waves[0].stage != "COMPLETE":
        return
    pt = p.waves[0].points[-1]
    if pt.state != "CONFIRMED" or not pt.confirmed or pt.extreme >= pt.confirmed:
        return
    ids = {r.bar_id: (a, r) for a, r in verified.values()}
    if pt.raw not in ids or pt.witness not in ids:
        return
    bar, raw = ids[pt.raw]
    confirm, cr = ids[pt.witness]
    if raw.end_at != pt.extreme or cr.end_at != pt.confirmed:
        return
    level = next(
        (
            c
            for c in b.cards[0].conditions
            if c.kind == "STAGE_EXIT"
            and c.price == pt.price
            and c.coordinate_id == b.price_coordinate_id
            and c.side in {"HIGH", "LOW"}
            and getattr(bar, c.side.lower()) == pt.price
        ),
        None,
    )
    if not level:
        return
    gap = bool(cal.unverified_sessions)
    for session in cal.sessions:
        if not confirm.session_date < session.date <= b.market_asof:
            continue
        if session.date not in verified:
            gap = True
        elif condition_hit(level, verified[session.date][1]):
            p.breach = session.date
            p.applicability = (
                f"原阶段已越界 · 需重数 · {session.date} "
                + condition_price_text(level)
                + ("，首次时间待核" if gap else "")
            )
            return
    if not gap and p.quality == "CHECKED":
        p.applicability = "仅观察 · 未见该条件越界"


def extract(
    b: Brief, source: MarketDataBundle | None, path: Path | None, state: str, code: int = 0
) -> dict[str, PeriodResult]:
    results = {}
    for view in (b, b.weekly, b.background):
        if view is None:
            continue
        main = view is b
        market = view.reading.market if view.reading else None
        p = PeriodResult(
            timeframe=view.timeframe,
            state=state,
            code=code,
            reason=view.status,
            mode=b.mode,
            feed=b.feed,
            adjustment=b.adjustment,
            policy=digest(
                [
                    b.config_hash,
                    b.engine_version,
                    b.index_decision.policy_hash if b.index_decision else None,
                ]
            ),
            scope=str(b.us_native_index_calendar or "regular"),
            session=view.market_asof,
            as_of=b.as_of,
            evidence=b.evidence_as_of or b.as_of,
            observed=b.last_bar_observed_at if main else None,
            issued=read_issuance(path, b) if path else None,
            end=b.last_bar_end_at if main else market.last_end_at if market else None,
            expected_session=market.expected_session if market else None,
            expected=market.expected_end_at if market else None,
            snapshot=view.input_snapshot_id,
            archive=b.brief_digest,
            path=str(path.resolve()) if path else "",
            quality=market.state if market else "UNKNOWN",
            search=view.reading.search.state if view.reading else "UNKNOWN",
            price=b.latest_price if main else None,
            waves=[wave(c) for c in view.cards],
        )
        results[p.timeframe] = p
        if not main:
            continue
        if p.timeframe == "1d" and source is not None:
            daily_evidence(b, p, source)
        if (e := b.wave_evidence) and e.counts:
            first = e.counts[0]
            p.review = BoardReview(
                policy=e.policy,
                cutoff=e.cutoff,
                snapshot=e.snapshot,
                original=first.scenario_id,
                tier=first.tier,
                lead=lead(e),
                dispute=dispute(b),
                horizons=[
                    f"{h.sessions} 日 · " + horizon_text(b, h.sessions).removesuffix(" · ")
                    for h in e.horizons
                ],
                representatives=[list(h.representatives) for h in e.horizons],
                witnesses={c.scenario_id: c.rank for c in e.counts},
                changes=list(change_lines(b.evolution)),
                previous=b.evolution.previous if b.evolution else None,
                leg=next(iter(leg_lines(b.leg_review, b)), ""),
            )
            if not p.breach:
                p.applicability = (
                    "仅观察 · "
                    if first.tier == "OBSERVABLE"
                    and first.proof == "VERIFIED"
                    and not first.has_gap
                    else "原主选 · "
                ) + boundary(b, first)
        elif p.timeframe == "1d" and e is None:
            p.applicability += " · 旧档未记录当期复核"
        if (
            state not in {"PUBLISHED", "ARCHIVED", "REUSED"}
            or not path
            or (b.mode == "LIVE" and b.issuance_required and p.issued is None)
        ):
            # Preserve wave evidence, but never project provisional trading terms.
            p.summary = ["只读分析 · 未发行，不产生生效预案"]
            p.details = list(decision_evidence(b))
            continue
        if b.index_guidance:
            p.plans = {t.horizon: t.observation.state for t in b.index_guidance.tracks if t.plan}
        if b.index_decision:
            for w in b.index_decision.watches:
                if (
                    b.mode == "LIVE"
                    and w.state == "TOUCHED"
                    and not w.first_gap_reason
                    and w.checked_snapshot
                    and b.evidence_as_of
                ):
                    for touch in w.touches:
                        if touch.observable_at > b.evidence_as_of:
                            continue
                        ref = w.terms.count.references[touch.reference_index]
                        zone = ZoneInfo(
                            "Asia/Shanghai"
                            if b.symbol.endswith((".SH", ".SZ", ".BJ"))
                            else "America/New_York"
                        )
                        p.events.append(
                            Event(
                                kind=f"{w.terms.count.pattern} {w.terms.count.direction} {ref.condition.kind} {ref.condition.side} {ref.condition.op}",
                                day=touch.session,
                                known=touch.observable_at,
                                visible_day=touch.observable_at.astimezone(zone).date(),
                            )
                        )
                single = b.model_copy(
                    update={"index_decision": b.index_decision.model_copy(update={"watches": (w,)})}
                )
                p.watches[w.watch_id] = " ".join(watch_history(single)) or "仍在等待"
            for count in b.index_decision.counts:
                p.owners[count.scenario_id] = count.rank
                for ref in count.references:
                    p.references.append(ref)
                    c = ref.condition
                    dist = (
                        f" ({100 * (c.price / p.price - 1):+.2f}%)"
                        if p.price and p.price > 0
                        else ""
                    )
                    action = {
                        "STAGE_EXIT": "重数",
                        "INVALIDATION": "失效",
                        "CONFIRMATION": "推进" if ref.advances_stage else "观察",
                    }[c.kind]
                    p.levels.append(
                        ("主选" if count.rank == 1 else f"第 {count.rank} 名")
                        + " · "
                        + condition_price_text(c)
                        + dist
                        + " · "
                        + action
                    )
        p.active = bool(
            b.index_guidance
            and any(
                t.plan and t.observation.state in {"NEAR", "WAITING", "TRIGGERED"}
                for t in b.index_guidance.tracks
            )
        )
        p.summary = list(decision_reading(b) if b.timeframe == "1d" else intraday_update(b))
        if b.index_decision:
            decision = b.index_decision
            for title, n in [("短线", decision.short_sessions), ("波段", decision.swing_sessions)]:
                end = decision.periods[n - 1].end_session if decision.periods else None
                p.windows.append(
                    f"{title} {n} 日 · " + (f"观察至 {end}" if end else "观察日历待核")
                )
        if p.review:
            p.levels = [p.review.dispute]
            p.windows = [
                h + (" · " + w if w else "")
                for h, w in zip(p.review.horizons, p.windows or ["", ""], strict=True)
            ]
        if p.breach:
            p.summary = [s for s in p.summary if not s.startswith("判断")]
        p.details = [
            *decision_evidence(b),
            *watch_history(b),
            *comparison_text(b),
            *us_index_desk_text(b),
        ]
        if b.previous:
            old = b.previous
            stamp = (
                market_time_text(old.previous_last_bar_end_at, b)
                if old.previous_last_bar_end_at
                else str(old.previous_market_asof or "")
            )
            structure = {
                "ALTERNATE_PROMOTED": "备选升格",
                "SAME_COUNT": "数法延续",
                "COUNT_CHANGED": "主选换数",
            }.get(old.structure_change, "")
            p.history = " · ".join(
                filter(
                    None,
                    [
                        stamp,
                        structure,
                        "政策变化，归因待核"
                        if old.change == "CONFIG_CHANGED"
                        else "口径不可比"
                        if old.change == "NOT_COMPARABLE"
                        else ""
                        if structure
                        else history_reading(b) or "首次记录",
                        "条件窗口缺证" if "INCOMPLETE_DATA" in (old.reason or "") else "",
                    ],
                )
            )
            p.details.append(old.reason or "原记录无说明")
            if old.revision_count:
                p.history = f"行情修订 {old.revision_count} 栏 · " + p.history
    return results


def compare_period(now: PeriodResult, old: PeriodResult | None) -> list[str]:
    if not old:
        return ["首次记录"]
    if not old.archive:
        return ["上次未取得 · " + (old.reason or old.state)]
    if not now.archive:
        return ["本次未取得，无法比较"]
    if (now.feed, now.scope, now.adjustment, now.mode) != (
        old.feed,
        old.scope,
        old.adjustment,
        old.mode,
    ):
        return ["来源或时段不可比"]
    if old.policy != now.policy:
        return ["分析政策改变，无法直接比较"]
    if not now.end or not old.end or old.end > now.end:
        return ["行情时间不可比"]
    before = {c.day: c.fingerprint for c in old.closes}
    revised = sum(c.day in before and before[c.day] != c.fingerprint for c in now.closes)
    changes = []
    if revised:
        changes.append(f"重叠行情修订 {revised} 栏")
    elif old.end == now.end and old.price != now.price:
        changes.append("同栏价格有修订")
    elif old.snapshot != now.snapshot and not any(c.day in before for c in now.closes):
        changes.append("重叠行情待核")
    if now.code or old.code or now.quality != "CHECKED" or old.quality != "CHECKED":
        changes.append("资料不全，不能确定变化")
        return changes
    if old.archive == now.archive and not changes:
        return ["沿用同一根行情"]
    if not old.waves or not now.waves:
        changes.append("有一侧无合格数法")
    else:
        a, b = old.waves[0], now.waves[0]
        if a.key != b.key:
            label = "备选升格" if any(v.key == b.key for v in old.waves[1:]) else "主选换数"
            changes.append(f"{label} · {a.title} → {b.title}")
        elif a.stage != b.stage:
            changes.append(f"浪段变化 · {a.title} → {b.title}")
        elif not changes:
            changes.append("沿用同一根行情" if old.end == now.end else "数法延续")
        if a.bias != b.bias:
            changes.append(f"下一段 {a.bias} → {b.bias}")
    if now.review and old.review:
        if now.review.policy != old.review.policy:
            changes.append("当期复核政策改变")
        elif now.review.horizons != old.review.horizons:
            changes.append("两档解释变化 · 前批 " + "，".join(old.review.horizons))
        if now.review.tier != old.review.tier:
            changes.append("原主选适用性变化")
    elif bool(now.review) != bool(old.review):
        changes.append("一侧缺当期复核")
    if old.breach != now.breach:
        changes.append(f"{old.applicability} → {now.applicability}")
    if old.levels != now.levels and [
        (
            r.condition.price,
            r.condition.op,
            r.condition.side,
            r.condition.kind,
            old.owners[r.scenario_id],
        )
        for r in old.references
    ] != [
        (
            r.condition.price,
            r.condition.op,
            r.condition.side,
            r.condition.kind,
            now.owners[r.scenario_id],
        )
        for r in now.references
    ]:
        changes.append("观察条件变化 · 原 " + ("、".join(old.levels) or "无"))
    if now.plans != old.plans:
        changes.append("预案状态变化 · " + str(old.plans) + " → " + str(now.plans))
    for key, value in old.watches.items():
        if now.watches.get(key) != value:
            changes.append("原观察 · " + now.watches.get(key, "本次未追踪，结果待核"))
    return changes


def compare_rows(rows, previous):
    by_symbol = {r.symbol: r for r in previous.rows} if previous else {}
    for row in rows:
        last = by_symbol.get(row.symbol)
        for frame, p in row.periods.items():
            old = last.periods.get(frame) if last else None
            p.changes = compare_period(p, old)
            if old:
                p.prior = dict(
                    archive=old.archive,
                    end=str(old.end),
                    price=str(old.price),
                    primary=old.waves[0].title if old.waves else "",
                    levels="、".join(old.levels),
                    status=old.reason,
                )
