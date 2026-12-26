"""Small exact-interval evidence requests, isolated from normal search and ranking."""

from functools import cached_property, lru_cache

from elliottwaver.data.periods import bar_available, coherent_bar_prices
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.engine.current_wave import TEMPLATES, root_of
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.hierarchical import (
    BoundedIntervalCache,
    has_verified_structure,
    match_interval,
)
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.intraday_link import _daily_rows, _intraday_rows, _unique_endpoint
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.period_evidence import (
    compatible_source,
    compound_parent_witness,
    period_price_proof,
    pivot_matches,
)
from elliottwaver.engine.templates import (
    COMBINATIONS,
    ParentSlot,
    allowed_child_templates_classical,
)
from elliottwaver.engine.zigzag import extract, merged_confirmed
from elliottwaver.schemas.leg_check import LegCheck, LegQuestion
from elliottwaver.util import digest


def questions(row, parent, cutoff, live, depth):
    root = root_of(row)
    if not root:
        return []
    compound = (
        compound_parent_witness(row, parent, cutoff, live=live)
        if row.pattern_type in COMBINATIONS
        else None
    )
    options = []
    for i, leg in enumerate(root.child_links):
        if i + 1 >= len(root.points):
            continue
        slot = ParentSlot(root.pattern_type, i + 1, root.variant, root.stage)
        allowed = allowed_child_templates_classical(slot)
        if root.pattern_type == "DIAGONAL":
            allowed = leg.allowed_templates if root.diagonal_subdivision else ()
        elif leg.allowed_templates:
            allowed = tuple(k for k in allowed if k in leg.allowed_templates)
        q = LegQuestion(
            owner=row.scenario_id,
            snapshot=parent.snapshot_id,
            timeframe=parent.timeframe,
            pattern=root.pattern_type,
            variant=root.variant,
            stage=root.stage,
            label=leg.wave_label,
            number=i + 1,
            allowed=allowed,
            left=root.points[i],
            right=root.points[i + 1],
            status=leg.status,
            parent_known=compound,
            required_depth=depth + 1,
        )
        options.append(q)
    return sorted(
        options,
        key=lambda q: (
            not q.closed,
            q.status == "VERIFIED",
            not q.allowed,
            q.right.pivot.index - q.left.pivot.index,
            -q.number,
        ),
    )


def distribute(groups, limit=4):
    result = []
    for index in range(max(map(len, groups), default=0)):
        for group in groups:
            if index < len(group) and group[index].key not in {q.key for q in result}:
                result.append(group[index])
                if len(result) == limit:
                    return result
    return result


def usable(bundle, i, cutoff, live):
    bar, raw = bundle.bars[i], bundle.raw_bars[i]
    return (
        bar.is_final
        and raw.is_final
        and bar.range_source == raw.range_source == "OHLC"
        and (bar.start_at, bar.end_at) == (raw.start_at, raw.end_at)
        and bar_available(bar, raw, live) <= cutoff
        and max(bar.usable_at, raw.usable_at) <= bundle.as_of
        and coherent_bar_prices(bar, raw, bundle.provenance.adjustment)
    )


class LegSearch:
    """Memo is private to one pair of immutable prefixes and one evidence cutoff."""

    def __init__(self, parent, child, cutoff, live, settings):
        self.parent, self.child = parent, child
        self.cutoff, self.live = cutoff, live
        self.scales = settings.analysis.scales
        self.capacity = settings.search.classical_interval_cache_weight
        self.memo = {}
        self.rows = lru_cache(maxsize=2048)(
            (_daily_rows if parent.timeframe == "1d" else _intraday_rows)(parent, child)
        )

    @cached_property
    def zigzags(self):
        b = self.child
        atr = calculate(b.bars).atr
        return tuple(
            extract(
                b.bars,
                atr,
                scale,
                b.instrument.tick_size,
                prefix_availability=True,
                receipt_bars=b.raw_bars if self.live else None,
            )
            for scale in self.scales
        )

    @cached_property
    def actual(self):
        return {
            (p.index, p.kind): p
            for p in merged_confirmed(self.zigzags, self.cutoff)
            if p.state == "CONFIRMED"
        }

    def query(self, q, allowance):
        parent, child = self.parent, self.child
        key = (
            q.snapshot,
            q.left,
            q.right,
            q.pattern,
            q.variant,
            q.stage,
            q.number,
            q.label,
            q.allowed,
            q.required_depth,
            q.parent_known,
        )
        if key in self.memo:
            return self.memo[key].model_copy(
                update=dict(question=q.key, reused=True, spent=0, allowance=0)
            )

        def result(status, reason, **details):
            check = LegCheck(
                question=q.key,
                child=child.snapshot_id,
                status=status,
                reason=reason,
                allowance=allowance,
                **details,
            )
            if self.capacity and status != "BUDGET_LIMITED":
                self.memo[key] = check
            return check

        if (
            q.snapshot != parent.snapshot_id
            or q.timeframe != parent.timeframe
            or (q.timeframe, child.timeframe) not in {("1d", "60m"), ("60m", "15m")}
            or not compatible_source(parent, child)
            or parent.instrument.scoped_us_calendar != child.instrument.scoped_us_calendar
        ):
            return result("NOT_COMPARABLE", "SOURCE_MISMATCH")
        template = TEMPLATES.get(q.pattern)
        slot = ParentSlot(q.pattern, q.number, q.variant, q.stage)
        if (
            template is None
            or q.number >= len(template.labels)
            or template.labels[q.number] != q.label
            or (
                q.pattern != "DIAGONAL"
                and not set(q.allowed) <= set(allowed_child_templates_classical(slot))
            )
        ):
            return result("NOT_COMPARABLE", "WRONG_PARENT_SLOT")
        if not q.closed:
            return result("PENDING", "OPEN_LEG")
        if not q.allowed or (q.pattern in COMBINATIONS and q.parent_known is None):
            return result("PENDING", "PARENT_GRAMMAR")
        points = q.left, q.right
        for item in points:
            p = item.pivot
            if (
                not pivot_matches(p, parent)
                or parent.raw_bars[p.index].bar_id != item.bar_id
                or item.price_coordinate_id != parent.provenance.price_coordinate_id
            ):
                return result("NOT_COMPARABLE", "PARENT_PIVOT")
            j = next((j for j, b in enumerate(parent.bars) if b.bar_id == p.confirmed_bar_id), None)
            if (
                j is None
                or j <= p.index
                or parent.raw_bars[j].bar_id != item.raw_confirmation_bar_id
                or p.confirmed_at is None
                or p.confirmed_at > self.cutoff
                or not usable(parent, j, p.confirmed_at, self.live)
                or not usable(parent, p.index, p.confirmed_at, self.live)
            ):
                return result("PENDING", "PARENT_CONFIRMATION")
        start, end = q.left.pivot.index, q.right.pivot.index
        if any(
            parent.bars[start].start_at <= t < parent.bars[end].end_at
            for t in proof_gap_times(parent)
        ):
            return result("MISSING_INPUT", "PARENT_GAP")
        known = max(q.left.pivot.confirmed_at, q.right.pivot.confirmed_at)
        if q.parent_known:
            known = max(known, q.parent_known)
        components = []
        for i in range(start, end + 1):
            rows = self.rows(i)
            if (
                not rows
                or not usable(parent, i, self.cutoff, self.live)
                or any(not usable(child, j, self.cutoff, self.live) for j in rows)
            ):
                return result("MISSING_INPUT", "PERIOD_GAP")
            issue, seen = period_price_proof(
                parent,
                child,
                i,
                rows,
                aligned=child.bars,
                scale=1,
                as_of=self.cutoff,
                live=self.live,
            )
            if issue:
                return result("NOT_COMPARABLE", issue)
            known = max(known, seen)
            components.append(
                (parent.raw_bars[i].bar_id, tuple(child.raw_bars[j].bar_id for j in rows))
            )
        indexes = [
            _unique_endpoint(parent, child, x.pivot, self.rows(x.pivot.index)) for x in points
        ]
        if None in indexes or indexes[0] >= indexes[1]:
            return result("PENDING", "NON_UNIQUE_EXTREME")
        detail = dict(
            mapping=tuple(child.raw_bars[j].bar_id for j in indexes),
            components=digest(components),
            known_at=known,
        )
        pivots = []
        confirmations = []
        for i, x in zip(indexes, points, strict=True):
            p = self.actual.get((i, x.pivot.kind))
            if not p or p.confirmed_at is None or p.confirmed_at > self.cutoff:
                return result("PENDING", "CHILD_CONFIRMATION", **detail)
            j = next((j for j, b in enumerate(child.bars) if b.bar_id == p.confirmed_bar_id), None)
            if j is None or j <= i or not usable(child, j, p.confirmed_at, self.live):
                return result("MISSING_INPUT", "CHILD_WITNESS", **detail)
            confirmations.append(child.raw_bars[j].bar_id)
            pivots.append(p)
            detail["known_at"] = max(detail["known_at"], p.confirmed_at)
        detail["confirmations"] = tuple(confirmations)
        if allowance <= 0:
            return result("BUDGET_LIMITED", "NO_ALLOWANCE", **detail)
        budget = SearchBudget(allowance, live_evidence=self.live)
        match = match_interval(
            *pivots,
            q.allowed,
            child.bars,
            self.zigzags,
            as_of=self.cutoff,
            depth=q.required_depth,
            budget=budget,
            tick_size=child.instrument.tick_size,
            coordinate_id=child.provenance.price_coordinate_id,
            timeframe=child.timeframe,
            raw_bars=child.raw_bars,
            interval_cache=BoundedIntervalCache(self.capacity),
            classical=True,
            gaps=tuple(proof_gap_times(child)),
            parent_path=(slot,),
        )
        tree = match.structure
        detail.update(spent=budget.expansions, matched=match.template, layers=match.verified_layers)
        if tree:
            detail["proof"] = digest(tree)
            detail["known_at"] = proof_witness_at(
                match.points, nodes=tree.nodes, containing_witness_at=detail["known_at"]
            )
        if budget.truncated or budget.denied_expansions or match.search_limited:
            return result("BUDGET_LIMITED", "SEARCH_LIMITED", **detail)
        if (
            match.template in q.allowed
            and match.verified_layers >= q.required_depth
            and has_verified_structure(tree, q.required_depth - 1, classical=True)
            and tree.proof_clock_within(min(self.cutoff, child.as_of), self.cutoff, live=self.live)
        ):
            return result("VERIFIED", "EXACT_LEG", **detail)
        return result("PENDING", match.reason_code or "INTERNAL_PROOF", **detail)
