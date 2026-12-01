"""Price, time and channel observations kept separate from wave validity."""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from datetime import datetime
from fractions import Fraction
from math import exp, isfinite, log, ulp

from elliottwaver.compound_grammar import COMBINATIONS, COMPOUND_PROOF
from elliottwaver.data.periods import bar_available
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.rules import SHORT_FIFTH_PROOF, wave5_length_cap
from elliottwaver.engine.triangle_thrust import observe_triangle_thrust
from elliottwaver.engine.wave_appearance import measure_shape_pairs
from elliottwaver.engine.wave_character import WaveCharacterTape, wave_character
from elliottwaver.engine.wave_timing import TimingClock, triangle_apex
from elliottwaver.engine.wave_timing import nth_session_after as nth_session_after
from elliottwaver.schemas.classical_guidance import (
    TRIANGLE_B_RATIO_BANDS,
    ClassicalGuidance,
    GoldenSection,
    GuidelineAnchor,
    GuidelineChannel,
    GuidelineChannelEvent,
    GuidelineId,
    GuidelineObservation,
    GuidelineRetracement,
    GuidelineTarget,
)
from elliottwaver.schemas.classical_guidance import ratio_price as ratio_price
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import (
    PivotPoint,
    StructureNode,
    WaveRelation,
    WaveScenario,
    WaveStructure,
)
from elliottwaver.schemas.wave_multiples import (
    extension_clocks_at,
    multiple_evidence_floor,
    multiple_node_eligible,
    wave_multiples,
)
from elliottwaver.util import digest

CHANNEL_SEQUENCE_ID = "channel-sequence-v3"
CHANNEL_PROOF_SCOPE_ID = "channel-proof-scope-v1"
RATIO_EVIDENCE_ID = "ratio-evidence-groups-v1"
ALTERNATION_EVIDENCE_ID = "alternation-witnesses-v1"
RETRACEMENT_EVIDENCE_ID = "retracement-owned-leg-v1"
DIAGONAL_RETRACEMENT_ID = "retracement-diagonal-parent-v1"
CORRECTION_RATIO_EVIDENCE_ID = "correction-ratio-witnesses-v1"
PERIOD_B_TRIANGLE_RATIO_ID = "period-zigzag-b-ratio-v1"
GOLDEN_SECTION_ID = "golden-impulse-brackets-v1"
WAVE_MULTIPLES_ID = "wave-multiples-registered-v1"


def golden_end(origin: float, divider: float, final_fraction: float) -> float:
    """Recover the endpoint when the last part is a specified fraction of the whole."""
    if not 0 < final_fraction < 1:
        raise ValueError("the last fraction must be strictly inside (0, 1)")
    a, b, f = (Fraction(str(item)) for item in (origin, divider, final_fraction))
    return float((b - f * a) / (1 - f))


def channel_price(channel: GuidelineChannel, index: int, *, parallel: bool = False) -> float | None:
    """Chart-line value at the end-bar coordinate, in the stated price axis."""
    ax = log if channel.axis == "LOG" else float
    left, right = channel.left, channel.right
    origin = channel.parallel if parallel else left
    if origin is None or right.bar_index <= left.bar_index:
        return None
    slope = (ax(right.price) - ax(left.price)) / (right.bar_index - left.bar_index)
    price = ax(origin.price) + (index - origin.bar_index) * slope
    if channel.axis == "LOG":
        try:
            price = exp(price)
        except OverflowError:
            return None
    return price if isfinite(price) and price > 0 else None


def observe_channel(
    channel: GuidelineChannel,
    bundle: MarketDataBundle,
    *,
    direction: int,
    as_of: datetime,
    after_index: int,
    received_at: tuple[datetime, ...] = (),
    gap_times: tuple[datetime, ...] | None = None,
    trigger_through: int | None = None,
) -> tuple[GuidelineChannelEvent, ...]:
    """Track a fifth-leg excursion on the verifiable prefix, never intra-bar order."""
    observed = []
    outside = None
    return_close = None
    approach = None
    is_parallel = channel.role == "REDRAW_UPPER"
    rails_known = max(
        anchor.known_at
        for anchor in (channel.left, channel.right, channel.parallel, channel.phase_start)
        if anchor is not None
    )
    confirmation_end = channel.confirmed_through_at or rails_known
    if as_of < channel.known_at:
        return ()
    gaps = proof_gap_times(bundle) if gap_times is None else gap_times
    gap_index = bisect_right(gaps, bundle.bars[after_index].start_at) if after_index >= 0 else 0
    first_gap = gaps[gap_index] if gap_index < len(gaps) else None
    prefix_at = rails_known
    band = bundle.instrument.tick_size
    for index in range(after_index + 1, len(bundle.bars)):
        can_start = trigger_through is None or index <= trigger_through
        if not can_start and outside is None:
            break
        bar, raw = bundle.bars[index], bundle.raw_bars[index]
        if first_gap is not None and first_gap <= bar.start_at:
            break
        available = max(
            bar_available(bar, raw, False), received_at[index] if received_at else prefix_at
        )
        if not bar.is_final or not raw.is_final or available > as_of:
            break
        prefix_at = max(prefix_at, available)
        if bar.end_at <= confirmation_end:
            continue
        rail = channel_price(channel, index, parallel=is_parallel)
        if rail is None:
            break
        # Neutralize only numerical noise from transforming the price axis.
        # The actual approach band is one declared price tick, in original units.
        eps = 8 * ulp(rail)
        distance = direction * (bar.close - rail)
        has_wicks = bar.range_source == raw.range_source == "OHLC"
        wick = bar.high if direction == 1 else bar.low
        kind = None
        previous = None
        if distance > eps:
            if outside is None or return_close is not None:
                if not can_start:
                    break
                kind, previous = "CLOSE_OUTSIDE", return_close or approach
                outside = raw.bar_id
            return_close = approach = None
        elif outside is not None:
            if distance < -eps:
                if return_close is None:
                    kind, previous = "REENTRY_CLOSE", outside
                    return_close = raw.bar_id
                else:
                    kind, previous = "REENTRY_CONFIRMED", return_close
                    outside = return_close = None
            else:
                # A mere rail touch cannot be the subsequent inside close.
                return_close = None
        elif has_wicks and direction * (wick - rail) > eps:
            kind, previous = "INTRABAR_AMBIGUOUS", approach
        elif -distance <= band + eps:
            if approach is None:
                kind = "APPROACH"
                approach = raw.bar_id
        else:
            approach = None
        if kind:
            observed.append(
                GuidelineChannelEvent(
                    channel_id=channel.channel_id,
                    kind=kind,
                    bar_id=raw.bar_id,
                    prior_bar_id=previous,
                    known_at=max(prefix_at, channel.known_at),
                    rail_price=rail,
                    bar_close=bar.close,
                    bar_end_at=raw.end_at,
                    approach_band=band if kind == "APPROACH" else None,
                )
            )
    return tuple(observed)


class _StructureProofClock:
    """Read a proof only against its own lower-period OHLC and receipt clock."""

    def __init__(
        self, bundle: MarketDataBundle, as_of: datetime, live: bool, *, include_log: bool = True
    ) -> None:
        self.bundle = bundle
        self.as_of = as_of
        self.axes = ("LINEAR", "LOG") if include_log else ("LINEAR",)
        bars, raw = bundle.bars, bundle.raw_bars
        self.source_ids = tuple(bar.bar_id for bar in raw)
        self.analysis_ids = self.source_ids if bars is raw else tuple(bar.bar_id for bar in bars)
        self.position = {bar_id: i for i, bar_id in enumerate(self.analysis_ids)}
        received: list[datetime] = []
        for bar, original in zip(bars, raw, strict=True):
            available = bar_available(bar, original, live)
            received.append(max(available, received[-1]) if received else available)
        self.clock = tuple(received)
        self.gaps = proof_gap_times(bundle)

    def anchors(self, node: StructureNode, witness_at: datetime):
        bundle = self.bundle
        coordinate = bundle.provenance.price_coordinate_id
        if node.timeframe != bundle.timeframe or witness_at > self.as_of:
            return None
        anchors = []
        confirm_ends = []
        for item in node.points:
            pivot = item.pivot
            position = pivot.index
            i = self.position.get(pivot.confirmed_bar_id)
            if (
                i is None
                or pivot.state != "CONFIRMED"
                or pivot.confirmed_at is None
                or not 0 <= position <= i < len(bundle.bars)
                or item.price_coordinate_id != coordinate
                or self.analysis_ids[position] != pivot.extreme_bar_id
                or self.source_ids[position] != item.bar_id
                or pivot.extreme_at != bundle.bars[position].start_at
                or pivot.price != getattr(bundle.bars[position], pivot.kind.lower())
                or (
                    item.raw_confirmation_bar_id is not None
                    and item.raw_confirmation_bar_id != self.source_ids[i]
                )
            ):
                return None
            known = max(self.clock[i], pivot.confirmed_at)
            if known > self.as_of:
                return None
            anchors.append(
                GuidelineAnchor(
                    bar_id=item.bar_id, bar_index=position, price=pivot.price, known_at=known
                )
            )
            confirm_ends.append(bundle.bars[i].end_at)
        if tuple(a.bar_index for a in anchors) != tuple(sorted({a.bar_index for a in anchors})):
            return None
        start, end = anchors[0], anchors[-1]
        first_gap = bisect_right(self.gaps, bundle.bars[start.bar_index].start_at)
        if first_gap < len(self.gaps) and self.gaps[first_gap] <= bundle.bars[end.bar_index].end_at:
            return None
        return tuple(anchors), tuple(confirm_ends)

    def ending_guidance(
        self,
        node: StructureNode,
        witness_at: datetime,
        *,
        parent_node_id: str | None = None,
        relation_key: str | None = None,
    ) -> ClassicalGuidance | None:
        if (data := self.anchors(node, witness_at)) is None:
            return None
        anchors, confirm_ends = data
        _, one, _, three, four, five = anchors
        bundle = self.bundle
        coordinate = bundle.provenance.price_coordinate_id
        known_at = max(witness_at, *(item.known_at for item in anchors))
        confirmed_through = max(confirm_ends[i] for i in (1, 3, 4))
        channels = tuple(
            GuidelineChannel(
                channel_id=digest([coordinate, axis, node.node_id, parent_node_id, relation_key])[
                    :20
                ],
                clause="G09",
                role="ENDING_DIAGONAL",
                axis=axis,
                coordinate_id=coordinate,
                left=one,
                right=three,
                phase_start=four,
                known_at=known_at,
                confirmed_through_at=confirmed_through,
                parent_node_id=parent_node_id,
                parent_relation_key=relation_key,
                child_node_id=node.node_id,
            )
            for axis in self.axes
        )
        events = tuple(
            event
            for rail in channels
            for event in observe_channel(
                rail,
                bundle,
                direction=1 if node.direction == "UP" else -1,
                as_of=self.as_of,
                after_index=four.bar_index,
                received_at=self.clock,
                gap_times=self.gaps,
                trigger_through=five.bar_index,
            )
        )
        return ClassicalGuidance(
            version="classical_guidance_v2", channels=channels, channel_events=events
        )

    def period_triangle_guidance(
        self,
        row: WaveRelation,
        node: StructureNode,
        witness_at: datetime,
    ) -> ClassicalGuidance | None:
        if (data := self.anchors(node, witness_at)) is None:
            return None
        anchors, confirm_ends = data
        direction = row.parent_evidence.direction
        if direction == node.direction:
            return None
        bundle = self.bundle
        coordinate = bundle.provenance.price_coordinate_id
        owner = row.guidance_owner
        zero, a, b, c, d, e = anchors
        known = max(witness_at, *(item.known_at for item in anchors))
        sides = tuple(point.price for point in (a, b, c, d, e))
        price = ratio_price(e.price, min(sides), max(sides), 1, 1 if direction == "UP" else -1)
        if price <= 0 or price == e.price or not isfinite(price):
            return None
        channels = tuple(
            GuidelineChannel(
                channel_id=digest([coordinate, axis, owner, "wave4-thrust"])[:20],
                clause="G10",
                role="BREAKOUT",
                axis=axis,
                coordinate_id=coordinate,
                left=b,
                right=d,
                known_at=known,
                confirmed_through_at=confirm_ends[-1],
            )
            for axis in self.axes
        )
        reference_ids = tuple(item.bar_id for item in anchors[1:])
        target = GuidelineTarget(
            clause="G10",
            group=digest([owner, zero.bar_id, reference_ids, 1])[:16],
            method="triangle_wave4_thrust",
            axis="POINTS",
            direction=direction,
            price=price,
            ratio=1,
            anchor=e,
            reference_bar_ids=reference_ids,
            reference_anchors=tuple(anchors[1:]),
            known_at=known,
            expires_after_bar=e.bar_index + 21,
            condition="沿本条跨周期父推动方向突破 B–D 轨后观察短推",
            invalidation="反向越过 E 端点或本条父位证据失效",
        )
        line = channels[0]
        observation = observe_triangle_thrust(
            target,
            line,
            bundle,
            lambda index: channel_price(line, index),
            as_of=self.as_of,
            confirmed_end=confirm_ends[-1],
            visible_count=bisect_right(self.clock, self.as_of),
            gap_times=self.gaps,
            received_at=self.clock,
            relation_key=owner,
            child_node_id=node.node_id,
        )
        return ClassicalGuidance(
            version="classical_guidance_v2",
            channels=channels,
            targets=(target,),
            triangle_thrust=observation,
        )

    def diagonal_retracement(
        self,
        node: StructureNode,
        witness_at: datetime,
        *,
        parent_node_id: str | None = None,
        relation_key: str | None = None,
    ) -> GuidelineTarget | None:
        witnessed = proof_witness_at(nodes=(node,), containing_witness_at=witness_at)
        if (
            (role := node.proved_diagonal_role) is None
            or witnessed is None
            or (data := self.anchors(node, witnessed)) is None
        ):
            return None
        refs, _ = data
        first, last = refs[0], refs[-1]
        sign = -1 if node.direction == "UP" else 1
        ratio = 1.0 if role == "ENDING" else 0.786
        method = (
            "ending_diagonal_origin" if role == "ENDING" else "leading_diagonal_deep_correction"
        )
        detail = "终结楔形后观察回到其起点" if role == "ENDING" else "引导楔形后的 78.6% 深回撤参考"
        coordinate = self.bundle.provenance.price_coordinate_id
        return GuidelineTarget(
            clause="G06",
            group=digest([coordinate, node.node_id, parent_node_id, relation_key, method])[:16],
            method=method,
            axis="POINTS",
            direction="UP" if sign > 0 else "DOWN",
            price=ratio_price(last.price, first.price, last.price, ratio, sign),
            ratio=ratio,
            anchor=last,
            reference_bar_ids=(first.bar_id, last.bar_id),
            reference_anchors=(first, last),
            parent_node_id=parent_node_id,
            parent_relation_key=relation_key,
            child_node_id=node.node_id,
            known_at=max(witnessed, *(ref.known_at for ref in refs)),
            expires_after_bar=last.bar_index + 21,
            condition=detail,
            invalidation="父位角色或楔形端点失效；该参考不是交易条件",
        )


def attach_period_triangle_thrust(
    relations: tuple[WaveRelation, ...],
    bundle: MarketDataBundle,
    *,
    as_of: datetime,
    live: bool,
    include_log: bool = True,
) -> tuple[WaveRelation, ...]:
    """Issue a triangle only on its proved cross-period wave-4 row."""
    clock = None
    output = []
    for row in relations:
        if (
            row.classical_guidance is not None
            and row.classical_guidance.triangle_thrust is not None
        ):
            row = row.model_copy(update={"classical_guidance": None, "target_confluence": None})
        if (
            root := row.wave4_triangle_root()
        ) is not None and row.relative_degree.known_at <= as_of:
            if clock is None:
                clock = _StructureProofClock(bundle, as_of, live, include_log=include_log)
            guidance = clock.period_triangle_guidance(row, root, row.relative_degree.known_at)
            if guidance is not None:
                row = row.model_copy(update={"classical_guidance": guidance})
        output.append(row)
    return tuple(output)


def attach_period_ending_guidance(
    relations: tuple[WaveRelation, ...],
    bundle: MarketDataBundle,
    *,
    as_of: datetime,
    live: bool,
    include_log: bool = True,
) -> tuple[WaveRelation, ...]:
    """Keep each rail on the row that independently proved an ending role."""
    clock = None
    output = []
    for row in relations:
        if row.classical_guidance is not None:
            row = row.model_copy(update={"classical_guidance": None})
        proof = row.structure
        if (
            row.status == "VERIFIED"
            and row.relation == "EXACT_LEG"
            and row.weekly_scenario_id
            and row.parent_wave_label in {"5", "C"}
            and row.relative_degree is not None
            and row.relative_degree.known_at <= as_of
            and proof is not None
            and proof.version == "classical_structure_v1"
            and proof.status == "VERIFIED"
            and (
                root := next((node for node in proof.nodes if node.node_id == proof.root_id), None)
            )
            is not None
            and root.is_proved_ending_diagonal
            and row.daily_point_ids == tuple(item.pivot.extreme_bar_id for item in root.points)
        ):
            if clock is None:
                clock = _StructureProofClock(bundle, as_of, live, include_log=include_log)
            guidance = clock.ending_guidance(
                root, row.relative_degree.known_at, relation_key=row.ending_guidance_owner
            )
            if guidance is not None:
                row = row.model_copy(update={"classical_guidance": guidance})
        output.append(row)
    return tuple(output)


def attach_period_diagonal_retracement(
    relations: tuple[WaveRelation, ...],
    bundle: MarketDataBundle,
    *,
    as_of: datetime,
    live: bool,
    include_target: bool = True,
    include_internal: bool = False,
) -> tuple[WaveRelation, ...]:
    """Keep the two interpretations on their own exact relations even on the same bars."""
    clock = None
    output = []
    for row in relations:
        if (root := row.diagonal_retracement_root()) is not None:
            if clock is None:
                clock = _StructureProofClock(bundle, as_of, live)
            guidance = row.classical_guidance or ClassicalGuidance(version="classical_guidance_v2")
            targets = tuple(t for t in guidance.targets if t.clause != "G06")
            observations = tuple(v for v in guidance.observations if v.clause != "G16")
            parent_at = row.relative_degree.known_at
            if (
                include_target
                and (
                    target := clock.diagonal_retracement(
                        root, parent_at, relation_key=row.guidance_owner
                    )
                )
                is not None
            ):
                targets = (*targets, target)
            if (
                include_internal
                and (witness := proof_witness_at(nodes=(root,), containing_witness_at=parent_at))
                is not None
                and (data := clock.anchors(root, witness)) is not None
            ):
                anchors, _ = data
                known = max(witness, *(ref.known_at for ref in anchors))
                observations = (
                    *observations,
                    *root.diagonal_reaction_observations(row.guidance_owner, known),
                )
            if (targets, observations) != (guidance.targets, guidance.observations):
                guidance = guidance.model_copy(
                    update={"targets": targets, "observations": observations}
                )
                row = row.model_copy(
                    update={
                        "classical_guidance": guidance
                        if targets or observations or guidance.channels
                        else None
                    }
                )
        output.append(row)
    return tuple(output)


def attach_period_b_triangle_ratios(
    rows: tuple[WaveRelation, ...], *, as_of: datetime
) -> tuple[WaveRelation, ...]:
    output = []
    for row in rows:
        proof = row.proved_triangle_b_retracement()
        if proof is not None and proof.known_at > as_of:
            proof = None
        if row.triangle_b_retracement != proof:
            row = row.model_copy(update={"triangle_b_retracement": proof})
        output.append(row)
    return tuple(output)


def attach_period_wave_multiples(
    rows: tuple[WaveRelation, ...], bundle: MarketDataBundle, *, as_of: datetime, live: bool
) -> tuple[WaveRelation, ...]:
    clock = None
    result = []
    for row in rows:
        if row.ratio_multiples:
            row = row.model_copy(update={"ratio_multiples": ()})
        if (root := row.multiple_root()) is not None:
            if clock is None:
                clock = _StructureProofClock(bundle, as_of, live)
            known = max(multiple_evidence_floor(root), row.relative_degree.known_at)
            if (data := clock.anchors(root, known)) is not None:
                anchors, _ = data
                extensions = extension_clocks_at(root, as_of)
                values = wave_multiples(
                    root,
                    anchors,
                    row.guidance_owner,
                    known_at=max(known, *(a.known_at for a in anchors), *extensions.values()),
                    extension_legs=frozenset(extensions),
                )
                if values:
                    row = row.model_copy(update={"ratio_multiples": values})
        result.append(row)
    return tuple(result)


def _nested_ending_guidance(
    structure: WaveStructure | None,
    bundle: MarketDataBundle,
    as_of: datetime,
    live: bool,
    *,
    include_log: bool,
) -> tuple[ClassicalGuidance, ...]:
    if structure is None:
        return ()
    found = []
    clock = None
    for parent, node, step in structure.nested_ending_legs():
        witness = proof_witness_at(nodes=(parent, node), containing_witness_at=step.known_at)
        if witness is None or witness > as_of:
            continue
        if clock is None:
            clock = _StructureProofClock(bundle, as_of, live, include_log=include_log)
        if guidance := clock.ending_guidance(node, witness, parent_node_id=parent.node_id):
            found.append(guidance)
    return tuple(found)


def build_classical_guidance(
    scenario: WaveScenario,
    bundle: MarketDataBundle,
    *,
    as_of: datetime,
    disabled: Sequence[GuidelineId] = (),
    live: bool = False,
    market_at: datetime | None = None,
    character_tape: WaveCharacterTape | None = None,
) -> ClassicalGuidance:
    disabled = set(disabled)
    include_log = "G08" not in disabled
    channel_axes = ("LINEAR", "LOG") if include_log else ("LINEAR",)
    observations = []
    channels = []
    events = []
    windows = session_windows = calendar_windows = duration_ratios = triangle_apices = ()
    targets = []
    retracements = []
    triangle_thrust = None
    raw, bars = bundle.raw_bars, bundle.bars
    market_at = as_of if market_at is None else market_at
    points = {wave.label: wave.pivot for wave in scenario.completed_waves}
    direction = 1 if scenario.pattern_direction == "UP" else -1
    coordinate_id = bundle.provenance.price_coordinate_id
    root = scenario.structure.nodes[0] if scenario.structure and scenario.structure.nodes else None
    children = {node.node_id: node for node in scenario.structure.nodes[1:]} if root else {}
    legs = (
        {leg.wave_label: children.get(leg.child_node_id) for leg in root.child_links}
        if root
        else {}
    )
    received = []
    if live:
        for bar, raw_bar in zip(bars, raw, strict=True):
            available = bar_available(bar, raw_bar, True)
            received.append(max(available, received[-1]) if received else available)
    prefix_receipts = tuple(received)
    visible_count = next(
        (
            index
            for index, bar in enumerate(bars)
            if not bar.is_final
            or not raw[index].is_final
            or bar_available(bar, raw[index], False) > market_at
            or (received and received[index] > as_of)
        ),
        len(bars),
    )
    if not visible_count:
        return ClassicalGuidance(version="classical_guidance_v2")
    visible_parents = [
        parent
        for parent in scenario.parent_options
        if parent.status == "VERIFIED"
        and (parent.parent_witness_at is not None and parent.parent_witness_at <= as_of)
    ]
    candidate_parents = visible_parents if not live or visible_count == len(bars) else []
    roles = {p.diagonal_role for p in candidate_parents}
    current = bars[visible_count - 1].close
    confirmed_positions = (
        {bar.bar_id: index for index, bar in enumerate(bars)} if received else None
    )

    def get_anchor(point: PivotPoint | None) -> GuidelineAnchor | None:
        if (
            point is None
            or point.state != "CONFIRMED"
            or point.confirmed_at is None
            or not 0 <= point.index < visible_count
        ):
            return None
        known = point.confirmed_at
        if received and confirmed_positions is not None:
            position = confirmed_positions.get(point.confirmed_bar_id)
            if position is None:
                return None
            known = max(known, received[position])
        if known > as_of:
            return None
        return GuidelineAnchor(
            bar_id=raw[point.index].bar_id,
            bar_index=point.index,
            price=point.price,
            known_at=known,
        )

    anchors = {label: get_anchor(point) for label, point in points.items()}

    def anchors_for(*labels: str) -> tuple[GuidelineAnchor, ...]:
        selected = tuple(anchors.get(label) for label in labels)
        return tuple(anchor for anchor in selected if anchor) if all(selected) else ()

    def observe(
        clause,
        method,
        detail,
        refs=(),
        numerator=None,
        denominator=None,
        *,
        status=None,
        unit="RATIO",
        band=None,
        witness_at=None,
    ):
        if clause in disabled:
            return
        measured = (
            None
            if numerator is None
            else (
                numerator / denominator
                if denominator is not None and denominator > 0
                else numerator
                if denominator is None
                else None
            )
        )
        ids = tuple(item.bar_id for item in refs)
        observations.append(
            GuidelineObservation(
                clause=clause,
                method=method,
                group=digest([clause, ids, unit])[:16],
                status=status or ("OBSERVED" if measured is not None else "UNAVAILABLE"),
                unit=unit,
                value=measured,
                numerator=numerator,
                denominator=denominator,
                expected_band=band,
                known_at=max(
                    (
                        value
                        for value in (*(item.known_at for item in refs), witness_at)
                        if value is not None
                    ),
                    default=None,
                ),
                bar_ids=ids,
                detail=detail,
            )
        )

    channel_gaps = None
    timing = None

    def timing_clock():
        nonlocal timing
        if timing is None:
            timing = TimingClock(
                bundle,
                visible_count - 1,
                as_of=as_of,
                market_at=market_at,
                live=live,
                gaps=channel_gaps,
            )
        return timing

    def confirmation_bar_end(label):
        nonlocal confirmed_positions
        point = points[label]
        if point.confirmed_bar_id is None:
            return point.confirmed_at
        if confirmed_positions is None:
            index = bisect_left(bars, point.confirmed_at, key=lambda bar: bar.end_at)
            if index < len(bars) and bars[index].bar_id == point.confirmed_bar_id:
                return bars[index].end_at
            confirmed_positions = {bar.bar_id: i for i, bar in enumerate(bars)}
        index = confirmed_positions.get(point.confirmed_bar_id)
        return bars[index].end_at if index is not None else point.confirmed_at

    def add_channel(clause, role, labels, *, phase_start=None, ending_parent=None):
        nonlocal channel_gaps
        if clause in disabled:
            return
        refs = anchors_for(*labels)
        if not refs:
            return
        left, right, *parallel = refs
        known = max(item.known_at for item in refs)
        if ending_parent is not None:
            known = max(known, phase_start.known_at, ending_parent.parent_witness_at)
        can_watch = role in {"REDRAW_UPPER", "ENDING_DIAGONAL"}
        confirmation_end = None
        if can_watch:
            phase_labels = (*labels, "4") if phase_start is not None else labels
            confirmation_end = max(confirmation_bar_end(label) for label in phase_labels)
        for axis in channel_axes:
            channel = GuidelineChannel(
                channel_id=digest([coordinate_id, role, axis, [item.bar_id for item in refs]])[:20],
                clause=clause,
                role=role,
                axis=axis,
                coordinate_id=coordinate_id,
                left=left,
                right=right,
                parallel=parallel[0] if parallel else None,
                known_at=known,
                confirmed_through_at=confirmation_end,
                phase_start=phase_start,
                parent_node_id=ending_parent.parent_node_id if ending_parent is not None else None,
            )
            channels.append(channel)
            if can_watch and "G09" not in disabled:
                if channel_gaps is None:
                    channel_gaps = proof_gap_times(bundle)
                fifth = anchors.get("5")
                events.extend(
                    observe_channel(
                        channel,
                        bundle,
                        direction=direction,
                        as_of=as_of,
                        after_index=(
                            phase_start.bar_index
                            if phase_start is not None
                            else max(item.bar_index for item in refs)
                        ),
                        received_at=prefix_receipts,
                        gap_times=channel_gaps,
                        trigger_through=fifth.bar_index if fifth else None,
                    )
                )

    def target_group(refs, sign, parent=None):
        # The same witnessed measurement is one source, even when reused with
        # another ratio, axis or projection origin. Other counts are not votes.
        return digest(
            [
                coordinate_id,
                scenario.scenario_id,
                parent,
                sign,
                sorted({(ref.bar_index, ref.bar_id) for ref in refs}),
            ]
        )[:16]

    def add_target(
        clause,
        name,
        anchor,
        refs,
        prices,
        ratios,
        sign,
        condition,
        invalidation,
        parent=None,
        axes=("POINTS",),
        witness_at=None,
        cap=None,
        keep_reference=False,
    ):
        if clause in disabled:
            return
        known = max(anchor.known_at, *(ref.known_at for ref in refs), witness_at or anchor.known_at)
        expires = anchor.bar_index + 21
        if known > as_of or (not keep_reference and visible_count - 1 >= expires):
            return
        group = target_group(refs, sign, parent)
        ids = tuple(ref.bar_id for ref in refs)
        for ratio in ratios:
            for axis in axes:
                price = ratio_price(anchor.price, *prices, ratio, sign, pct=axis == "PERCENTAGE")
                if (
                    price <= 0
                    or (not keep_reference and sign * (price - current) <= 0)
                    or not isfinite(price)
                    or (cap is not None and sign * (price - cap) > 0)
                ):
                    continue
                targets.append(
                    GuidelineTarget(
                        clause=clause,
                        group=group,
                        method=name,
                        axis=axis,
                        direction="UP" if sign > 0 else "DOWN",
                        price=price,
                        ratio=ratio,
                        anchor=anchor,
                        reference_bar_ids=ids,
                        reference_anchors=tuple(refs),
                        parent_node_id=parent,
                        known_at=known,
                        expires_after_bar=expires,
                        condition=condition,
                        invalidation=invalidation,
                    )
                )

    def child_proof(label):
        child = legs.get(label)
        link = (
            next((row for row in root.child_links if row.wave_label == label), None)
            if root
            else None
        )
        if (
            child is None
            or link is None
            or link.status != "VERIFIED"
            or link.relative_degree is None
            or child.stage != "COMPLETE"
            or child.status not in {"VERIFIED", "PENDING"}
            or not child.points
            or any(rule.status != "PASS" for rule in child.rules)
            or (child.points[0].point_id, child.points[-1].point_id)
            != (link.left_id, link.right_id)
        ):
            return None
        child_refs = tuple(get_anchor(point.pivot) for point in child.points)
        witness = proof_witness_at(
            nodes=(child,), containing_witness_at=link.relative_degree.known_at
        )
        if (
            witness is None
            or witness > as_of
            or any(
                ref is None
                or point.price_coordinate_id != coordinate_id
                or point.bar_id != ref.bar_id
                or bars[ref.bar_index].bar_id != point.pivot.extreme_bar_id
                for point, ref in zip(child.points, child_refs, strict=True)
            )
        ):
            return None
        compound = child.pattern_type in COMBINATIONS
        if compound and not any(rule.rule_id == COMPOUND_PROOF for rule in child.rules):
            return None
        return child, child_refs, witness

    def child_observation(label):
        proof = child_proof(label)
        if proof is None:
            return None
        child, child_refs, witness = proof
        compound = child.pattern_type in COMBINATIONS
        if child.pattern_type == "ZIGZAG_ABC" or child.variant in {
            "DOUBLE_ZIGZAG",
            "TRIPLE_ZIGZAG",
        }:
            kind = "尖锐"
        elif compound or child.pattern_type in {"FLAT", "TRIANGLE"}:
            kind = "横向"
        else:
            kind = "驱动"
        return kind, compound, child_refs, witness

    def observe_reaction(method, detail, refs, band, *, support=(), witness_at=None):
        start, turn, end = (Fraction(str(ref.price)) for ref in refs)
        observe(
            "G16",
            method,
            detail,
            tuple(dict.fromkeys((*refs, *support))),
            abs(end - turn),
            abs(turn - start),
            band=band,
            witness_at=witness_at,
        )

    def add_golden_sections():
        if (
            "G17" in disabled
            or scenario.pattern_type != "IMPULSE"
            or root is None
            or scenario.stage not in {"W5_DEVELOPING", "COMPLETE"}
            or any(rule.status == "FAIL" for rule in scenario.rules)
            or not (hard_refs := anchors_for("0", "1", "2", "3", "4"))
        ):
            return
        zero, _, two, three, four = hard_refs
        cap = wave5_length_cap([a.price for a in hard_refs], direction, exact_percentages=True)
        completed = scenario.stage == "COMPLETE"
        fifth = anchors.get("5") if completed else None
        expiry = four.bar_index + 21
        if (completed and fifth is None) or (not completed and visible_count - 1 >= expiry):
            return
        truncated = bool(fifth and direction * (fifth.price - three.price) <= 0)
        if truncated and scenario.variant != "TRUNCATED_FIFTH":
            return
        base_known = max(a.known_at for a in (*hard_refs, *((fifth,) if fifth else ())))
        if truncated:
            proof = next(
                (
                    row
                    for row in scenario.rules
                    if row.rule_id == SHORT_FIFTH_PROOF
                    and row.status == "PASS"
                    and row.known_at is not None
                ),
                None,
            )
            if proof is None or proof.known_at > as_of:
                return
            base_known = max(base_known, proof.known_at)

        confirmed = {}
        brackets = []
        for bracket in root.extension_brackets:
            slots = []
            for item in bracket.witnesses:
                if item.leg_number not in confirmed:
                    confirmed[item.leg_number] = child_proof(str(item.leg_number))
                child = confirmed[item.leg_number]
                if (
                    child is None
                    or child[0].node_id != item.child_node_id
                    or item.known_at > as_of
                    or (item.leg_number == 5 and not completed)
                ):
                    break
                slots.append(
                    (
                        item.leg_number,
                        item.child_node_id,
                        max(child[2], item.known_at, *(a.known_at for a in child[1])),
                    )
                )
            else:
                brackets.append({slot: (node, at) for slot, node, at in slots})

        bases = {}
        for slots in brackets:
            if 1 in slots:
                bases.setdefault("EXTENDED_FIRST", slots[1])
            elif 5 in slots:
                bases.setdefault("EXTENDED_FIFTH", slots[5])
            else:
                bases.setdefault("ORDINARY_FIFTH", (None, None))
        if not bases:
            bases["ORDINARY_FIFTH"] = (None, None)

        dividers = [("WAVE4_END", four), ("WAVE4_START", three)]
        if timing_clock().continuous(three.bar_index, four.bar_index):
            window = range(three.bar_index + 1, four.bar_index + 1)
            field = "low" if direction > 0 else "high"
            if all(bars[i].range_source == raw[i].range_source == "OHLC" for i in window):
                index = min(window, key=lambda i: direction * getattr(bars[i], field))
                quote = getattr(bars[index], field)
                if quote not in {three.price, four.price}:
                    dividers.append(
                        (
                            "WAVE4_EXTREME",
                            GuidelineAnchor(
                                bar_id=raw[index].bar_id,
                                bar_index=index,
                                price=quote,
                                known_at=max(
                                    four.known_at,
                                    received[index]
                                    if received
                                    else bar_available(bars[index], raw[index], False),
                                ),
                            ),
                        )
                    )
        # A forming reference is not actionable if a visible wick already passed it.
        progress = max(
            (
                direction * (bar.high if direction > 0 else bar.low)
                for bar in bars[four.bar_index + 1 : visible_count]
            ),
            default=direction * current,
        )
        for basis, (extension, extension_at) in bases.items():
            is_first = basis == "EXTENDED_FIRST"
            ratios = (
                (0.382, 0.618) if is_first else (0.618,) if basis == "EXTENDED_FIFTH" else (0.382,)
            )
            # Changing the divider inside one correction does not add an independent source.
            refs = (zero, two) if is_first else (zero, three, four)
            group = target_group(refs, direction)
            for role, divider in (("WAVE2_END", two),) if is_first else dividers:
                for ratio in ratios:
                    price = golden_end(zero.price, divider.price, ratio)
                    if (
                        price <= 0
                        or not isfinite(price)
                        or direction * (price - four.price) <= 0
                        or (direction * (price - three.price) <= 0) != truncated
                        or (cap is not None and direction * (price - cap) > 0)
                        or (not completed and direction * price <= progress)
                    ):
                        continue
                    known = max(base_known, divider.known_at, extension_at or base_known)
                    targets.append(
                        GuidelineTarget(
                            clause="G17",
                            group=group,
                            method="golden_impulse_section",
                            axis="POINTS",
                            direction=scenario.pattern_direction,
                            price=price,
                            ratio=ratio,
                            anchor=divider,
                            reference_bar_ids=(zero.bar_id, divider.bar_id),
                            reference_anchors=(zero, divider),
                            known_at=known,
                            expires_after_bar=expiry,
                            condition="完成后仅作分段对照"
                            if completed
                            else "本数法的浪 5 尚在形成",
                            invalidation="分界或本推动数法失效",
                            golden_section=GoldenSection(
                                basis=basis,
                                divider_role=role,
                                observed_end=fifth,
                                extension_node_id=extension,
                                extension_known_at=extension_at,
                            ),
                        )
                    )

    def compare_shapes(clause, method, first, second, refs):
        left, right = child_observation(first), child_observation(second)
        if left is None or right is None:
            observe(clause, method, f"浪 {first}/{second} 子型未齐，不判形态或复杂度交替", refs)
            return
        a, complex_a, lower, left_at = left
        b, complex_b, upper, right_at = right
        a_size, b_size = ("复合" if item else "单一" for item in (complex_a, complex_b))
        sources = tuple(dict.fromkeys((*refs, *lower, *upper)))
        observe(
            clause,
            method,
            f"浪 {first} {a}（{a_size}），浪 {second} {b}（{b_size}） · 仅为指引，同型仍可合法",
            sources,
            float(a != b),
            witness_at=max(left_at, right_at),
        )
        observe(
            clause,
            f"{method}_complexity",
            f"浪 {first}/{second} 的单一或复合结构对照",
            sources,
            float(complex_a != complex_b),
            witness_at=max(left_at, right_at),
        )

    if scenario.pattern_type in {"IMPULSE", "DIAGONAL"}:
        if scenario.pattern_type == "IMPULSE":
            add_channel("G07", "INITIAL", ("1", "3", "2"))
            add_channel("G07", "REDRAW_UPPER", ("2", "4", "3"))
            add_channel("G07", "REDRAW_LOWER", ("2", "4", "1"))
        elif roles == {"ENDING"} and (four := anchors.get("4")) is not None:
            witness = min(
                candidate_parents, key=lambda item: (item.parent_witness_at, item.parent_key)
            )
            add_channel(
                "G09", "ENDING_DIAGONAL", ("1", "3"), phase_start=four, ending_parent=witness
            )
        if scenario.pattern_type == "IMPULSE" and "G01" not in disabled:
            for start, previous, reaction in (("0", "1", "2"), ("2", "3", "4")):
                if not (ref := anchors_for(start, previous, reaction)):
                    continue
                start_anchor, top, end = ref
                observe(
                    "G01",
                    f"reaction_depth_{reaction}",
                    f"浪 {reaction} 相对前一作用腿的回撤",
                    ref,
                    abs(end.price - top.price),
                    abs(top.price - start_anchor.price),
                )
                window = range(top.bar_index + 1, end.bar_index + 1)
                if (
                    window
                    and timing_clock().continuous(top.bar_index, end.bar_index)
                    and all(bars[i].range_source == raw[i].range_source == "OHLC" for i in window)
                ):
                    price = (lambda bar: bar.high) if direction > 0 else (lambda bar: bar.low)
                    peak = max(window, key=lambda i: direction * price(bars[i]))
                    extreme = GuidelineAnchor(
                        bar_id=raw[peak].bar_id,
                        bar_index=peak,
                        price=price(bars[peak]),
                        known_at=received[peak]
                        if received
                        else bar_available(bars[peak], raw[peak], False),
                    )
                    progress = direction * (Fraction(str(extreme.price)) - Fraction(str(top.price)))
                    observe(
                        "G01",
                        f"reaction_new_extreme_{reaction}",
                        f"浪 {reaction} 含原始影线的新极值 · {'越过' if progress > 0 else '未越过'}前一正统点",
                        (top, end, extreme),
                        float(progress),
                        unit="POINTS",
                    )
            if ref := anchors_for("1", "2", "3", "4"):
                compare_shapes("G01", "shape_alternation", "2", "4", ref)
                a, b, c, d = ref
                if timing_clock().continuous(a.bar_index, d.bar_index):
                    observe(
                        "G01",
                        "reaction_duration",
                        "浪 4 / 浪 2 的连续交易栏数",
                        ref,
                        d.bar_index - c.bar_index,
                        b.bar_index - a.bar_index,
                        unit="BARS",
                    )
        if scenario.pattern_type == "IMPULSE" and "G16" not in disabled:
            ref = anchors_for("0", "1", "2")
            tree = scenario.structure
            if ref and tree is not None and (pair := tree.leading_wave2_pair()) is not None:
                one, two, known = pair
                support = tuple(p for node in (one, two) for p in node.points)
                source_anchors = tuple(get_anchor(p.pivot) for p in support)
                if (
                    known <= as_of
                    and (source_anchors[0], source_anchors[len(one.points) - 1], source_anchors[-1])
                    == ref
                    and source_anchors[len(one.points)] == ref[1]
                    and all(
                        anchor is not None
                        and p.price_coordinate_id == coordinate_id
                        and p.bar_id == anchor.bar_id
                        and bars[anchor.bar_index].bar_id == p.pivot.extreme_bar_id
                        for p, anchor in zip(support, source_anchors, strict=True)
                    )
                ):
                    observe_reaction(
                        "leading_wave2_zigzag",
                        "引导楔形浪 1 后的锯齿浪 2"
                        + ("（同一父位的独立备选）" if tree.leading_wave2_evidence else ""),
                        ref,
                        (0.786, 0.786),
                        support=source_anchors,
                        witness_at=known,
                    )
        if scenario.pattern_type == "DIAGONAL" and (ref := anchors_for("1", "3", "4")):
            q1, q3, q4 = ref
            observe(
                "G02",
                "diagonal_overlap_endpoint",
                "端点对比不作硬性淘汰",
                ref,
                direction * (q4.price - q1.price),
                unit="POINTS",
            )
            interval = range(q3.bar_index + 1, q4.bar_index + 1)
            complete = (
                q3.bar_index < q4.bar_index < visible_count
                and timing_clock().continuous(q3.bar_index, q4.bar_index)
                and all(bars[i].range_source == raw[i].range_source == "OHLC" for i in interval)
            )
            overlap = witness = None
            if complete:
                extreme = (
                    min(bars[i].low for i in interval)
                    if direction > 0
                    else max(bars[i].high for i in interval)
                )
                overlap = direction * (extreme - q1.price)
                witness = max(bar_available(bars[i], raw[i], live) for i in interval)
            observe(
                "G02",
                "diagonal_overlap_wick",
                "含实际影线的浪4与浪1重叠程度" if complete else "浪4完整影线未核，不判断整段重叠",
                ref,
                overlap,
                unit="POINTS",
                witness_at=witness,
            )
        if ref := anchors_for("0", "1", "4"):
            zero, one, four = ref
            if scenario.stage == "W5_DEVELOPING":
                hard_refs = anchors_for("0", "1", "2", "3", "4")
                cap = (
                    wave5_length_cap(
                        [item.price for item in hard_refs], direction, exact_percentages=True
                    )
                    if hard_refs
                    else None
                )
                if scenario.pattern_type == "IMPULSE":
                    add_target(
                        "G03",
                        "wave5_vs_wave1",
                        four,
                        (zero, one),
                        (zero.price, one.price),
                        (1.0, 0.618),
                        direction,
                        "若第1、5浪为同级非延长腿且第5浪继续推进",
                        "第4浪端点或当前计数失效",
                        axes=("POINTS", "PERCENTAGE"),
                        cap=cap,
                    )
        add_golden_sections()
        if scenario.pattern_type == "IMPULSE" and "G03" not in disabled:
            for a, b in ((1, 3), (1, 5), (3, 5)):
                if not (ref := anchors_for(str(a - 1), str(a), str(b - 1), str(b))):
                    continue
                start, end, left, right = ref
                name = f"wave{b}_vs_wave{a}"
                observe(
                    "G03",
                    name,
                    "已确认作用浪长度对比",
                    ref,
                    abs(right.price - left.price),
                    abs(end.price - start.price),
                )
                if timing_clock().continuous(start.bar_index, right.bar_index):
                    observe(
                        "G03",
                        f"{name}_duration",
                        "同周期已确认作用浪的交易栏耗时对照",
                        ref,
                        right.bar_index - left.bar_index,
                        end.bar_index - start.bar_index,
                        unit="BARS",
                    )
    elif scenario.pattern_type in {"ZIGZAG_ABC", "FLAT"}:
        if scenario.pattern_type == "ZIGZAG_ABC":
            add_channel("G08", "CORRECTION", ("0", "B", "A"))
        if ref := anchors_for("0", "A", "B"):
            zero, a, b = ref
            if "G02" not in disabled:
                compare_shapes("G02", "correction_ab_shape", "A", "B", ref)
                c_leg = child_observation("C") if "C" in anchors and anchors["C"] else None
                if c_leg is not None and c_leg[0] == "驱动":
                    observe(
                        "G02",
                        "correction_c_role",
                        "C 腿已有独立驱动子证，不能由 A/B 的交替替代",
                        (*ref, *c_leg[2]),
                        status="OBSERVED",
                        unit="NONE",
                        witness_at=c_leg[3],
                    )
                else:
                    observe(
                        "G02",
                        "correction_c_role",
                        "若本 ABC 数法成立，C 仍须独立证成驱动子浪",
                        ref,
                        status="PROVISIONAL",
                        unit="NONE",
                    )
            if "G16" not in disabled:
                detail, band = "平台 B 对 A 的实际回撤", None
                support, witness = (), None
                if scenario.pattern_type == "ZIGZAG_ABC":
                    detail, band = "锯齿 B 子型待证，通用参考", (0.38, 0.79)
                    if (proof := child_proof("B")) and (proof[1][0], proof[1][-1]) == (a, b):
                        child, child_refs, child_at = proof
                        if child.pattern_type == "ZIGZAG_ABC":
                            detail, band = "锯齿 B 为已证锯齿", (0.50, 0.79)
                            support, witness = child_refs, child_at
                        elif child.pattern_type == "TRIANGLE":
                            course = child.triangle_course
                            if course and course.classified_at and course.classified_at <= as_of:
                                detail = (
                                    "锯齿 B 为已证顺势三角形"
                                    if course.form == "RUNNING"
                                    else "锯齿 B 为已证普通三角形"
                                )
                                band = TRIANGLE_B_RATIO_BANDS.get(course.form)
                                support, witness = child_refs, max(child_at, course.classified_at)
                            elif child.variant == "EXPANDING_TRIANGLE":
                                detail, band = "锯齿 B 为已证扩散三角形，未套用专属带", None
                                support, witness = child_refs, child_at
                        else:
                            detail, band = "锯齿 B 为其他已证子型，未套用专属带", None
                            support, witness = child_refs, child_at
                observe_reaction(
                    "b_retraces_a", detail, ref, band, support=support, witness_at=witness
                )
            if scenario.stage == "C_DEVELOPING":
                ratios = (
                    (0.618, 1.0, 1.618)
                    if scenario.pattern_type == "ZIGZAG_ABC"
                    else ((1.618, 2.618) if direction * (b.price - zero.price) < 0 else (1.0,))
                )
                add_target(
                    "G16",
                    "c_vs_a",
                    b,
                    (zero, a),
                    (zero.price, a.price),
                    ratios,
                    direction,
                    "当前C腿继续推进",
                    "已确认B端点或调整数法失效",
                )
                if scenario.pattern_type == "FLAT" and direction * (b.price - zero.price) < 0:
                    add_target(
                        "G17",
                        "expanded_flat_offset_from_a",
                        a,
                        (zero, a),
                        (zero.price, a.price),
                        (0.618,),
                        direction,
                        "扩展平台C越过A端点的偏移",
                        "平台亚型或C腿推进条件失效",
                    )
        elif scenario.pattern_type == "FLAT" and (ref := anchors_for("0", "A")):
            zero, a = ref
            add_target(
                "G17",
                "flat_b_from_a",
                a,
                ref,
                (zero.price, a.price),
                (1.236, 1.382),
                -direction,
                "观察扩展平台B的常见回撤",
                "A腿或平台解释失效",
            )
    if scenario.pattern_type == "DIAGONAL" and "G16" not in disabled:
        for labels in (("0", "1", "2"), ("2", "3", "4")):
            if ref := anchors_for(*labels):
                observe_reaction(
                    f"diagonal_retracement_{labels[-1]}",
                    f"楔形浪 {labels[-1]} 相对前一作用腿",
                    ref,
                    (0.66, 0.81),
                )

    if scenario.pattern_type == "TRIANGLE":
        for base_left, base_right, left, right in (
            ("0", "A", "B", "C"),
            ("A", "B", "C", "D"),
            ("B", "C", "D", "E"),
        ):
            if ref := anchors_for(base_left, base_right, left, right):
                x, y, a, b = ref
                observe(
                    "G16",
                    f"triangle_{right}_same_direction",
                    "只比较同方向腿的幅度",
                    ref,
                    abs(b.price - a.price),
                    abs(y.price - x.price),
                )
        if scenario.stage == "COMPLETE" and (ref := anchors_for("0", "A", "B", "C", "D", "E")):
            endpoints = (points["0"].extreme_bar_id, points["E"].extreme_bar_id)
            parents = [p for p in visible_parents if p.evidence_bar_ids == endpoints]
            ref = ref[1:]
            wave4 = [
                p
                for p in parents
                if p.parent_pattern == "IMPULSE" and p.wave_label == "4" and p.parent_direction
            ]
            sides = {parent.parent_direction for parent in wave4}
            roles = {(parent.parent_pattern, parent.wave_label) for parent in parents}
            if len(sides) == 1 and roles == {("IMPULSE", "4")}:
                add_channel("G10", "BREAKOUT", ("B", "D"))
                lo, hi = min(a.price for a in ref), max(a.price for a in ref)
                first_reference = len(targets)
                for parent in wave4:
                    add_target(
                        "G10",
                        "triangle_wave4_thrust",
                        ref[-1],
                        ref,
                        (lo, hi),
                        (1.0,),
                        1 if parent.parent_direction == "UP" else -1,
                        "沿已证父推动方向突破B–D轨后观察短推",
                        "跌回E端点另一侧或父推动失效",
                        parent.parent_node_id,
                        witness_at=parent.parent_witness_at,
                        keep_reference=True,
                    )
                if (references := targets[first_reference:]) and (
                    rail := next(
                        (
                            line
                            for line in channels
                            if line.role == "BREAKOUT" and line.axis == "LINEAR"
                        ),
                        None,
                    )
                ) is not None:
                    target = min(references, key=lambda row: (row.known_at, row.parent_node_id))
                    triangle_thrust = observe_triangle_thrust(
                        target,
                        rail,
                        bundle,
                        lambda index: channel_price(rail, index),
                        as_of=as_of,
                        confirmed_end=confirmation_bar_end("E"),
                        visible_count=visible_count,
                        gap_times=channel_gaps
                        if channel_gaps is not None
                        else proof_gap_times(bundle),
                        received_at=prefix_receipts,
                    )
            else:
                observe(
                    "G10",
                    "triangle_wave4_thrust",
                    "缺少唯一可用的父浪方向或位置，暂不给单向目标",
                    ref,
                    status="PROVISIONAL",
                    unit="NONE",
                )

    if scenario.pattern_type in {"WXY", "WXYXZ"}:
        x1 = "X" if scenario.pattern_type == "WXY" else "X1"
        for start1, end1, start2, end2 in (("0", "W", x1, "Y"), (x1, "Y", "X2", "Z")):
            if ref := anchors_for(start1, end1, start2, end2):
                a, b, c, d = ref
                observe(
                    "G16",
                    "adjacent_combination_components",
                    "相邻作用段的净幅度，仅作对照",
                    ref,
                    abs(d.price - c.price),
                    abs(b.price - a.price),
                )

    if scenario.structure and not {"G05", "G06"}.issubset(disabled):
        for role, (path, source, witnessed) in scenario.structure.retracement_sources().items():
            clause = "G06" if role == "EXTENDED_FIFTH_WAVE2" else "G05"
            if clause in disabled or witnessed > as_of:
                continue
            points_on_source = tuple(get_anchor(p.pivot) for p in source.points)
            if any(
                anchor is None
                or p.price_coordinate_id != coordinate_id
                or p.bar_id != anchor.bar_id
                or bars[anchor.bar_index].bar_id != p.pivot.extreme_bar_id
                for p, anchor in zip(source.points, points_on_source, strict=True)
            ):
                continue
            left, right = points_on_source[0], points_on_source[-1]
            window = range(left.bar_index, right.bar_index + 1)
            if not timing_clock().continuous(left.bar_index, right.bar_index) or any(
                bars[i].range_source != "OHLC" or raw[i].range_source != "OHLC" for i in window
            ):
                continue
            low_i = min(window, key=lambda i: bars[i].low)
            high_i = max(window, key=lambda i: bars[i].high)

            def extreme(index, price):
                return GuidelineAnchor(
                    bar_id=raw[index].bar_id,
                    bar_index=index,
                    price=price,
                    known_at=received[index]
                    if received
                    else bar_available(bars[index], raw[index], False),
                )

            low, high = extreme(low_i, bars[low_i].low), extreme(high_i, bars[high_i].high)
            retracements.append(
                GuidelineRetracement(
                    role=role,
                    node_path=path,
                    coordinate_id=coordinate_id,
                    left=left,
                    right=right,
                    low=low,
                    high=high,
                    known_at=max(
                        witnessed,
                        low.known_at,
                        high.known_at,
                        *(p.known_at for p in points_on_source),
                    ),
                )
            )
    if (
        "G06" not in disabled
        and scenario.pattern_type == "DIAGONAL"
        and root is not None
        and (role := root.proved_diagonal_role) is not None
        and roles == {role}
    ):
        endpoints = (root.points[0].pivot.extreme_bar_id, root.points[-1].pivot.extreme_bar_id)
        choices = [
            p
            for p in candidate_parents
            if p.child_node_id == root.node_id and p.evidence_bar_ids == endpoints
        ]
        if choices:
            proven = min(choices, key=lambda p: (p.parent_witness_at, p.parent_key))
            witness = proof_witness_at(
                nodes=(root,), containing_witness_at=proven.parent_witness_at
            )
            if (
                witness is not None
                and (
                    target := _StructureProofClock(bundle, as_of, live).diagonal_retracement(
                        root, witness, parent_node_id=proven.parent_node_id
                    )
                )
                is not None
            ):
                targets.append(target)

    if (
        "G11" not in disabled
        and (label := next((label for label in reversed(anchors) if anchors[label]), None))
        is not None
    ):
        last = visible_count - 1
        timing = timing_clock()
        kinds = {label: point.kind for label, point in points.items()}
        windows, session_windows, calendar_windows = timing.windows(anchors[label], kinds[label])
        duration_ratios = timing.ratios(scenario.pattern_type, anchors, kinds)
        if (
            scenario.pattern_type == "TRIANGLE"
            and scenario.variant != "EXPANDING_TRIANGLE"
            and timing.current_grid
            and (ref := anchors_for("A", "B", "C", "D"))
            and timing.continuous(ref[0].bar_index, last)
        ):
            a, b, c, d = ref
            apices = []
            known = max(p.known_at for p in ref)
            for axis in channel_axes:
                ac, bd = (
                    GuidelineChannel(
                        channel_id=digest([coordinate_id, role, axis, left.bar_id, right.bar_id])[
                            :20
                        ],
                        clause="G11",
                        role=role,
                        axis=axis,
                        coordinate_id=coordinate_id,
                        left=left,
                        right=right,
                        known_at=known,
                    )
                    for role, left, right in (
                        ("TRIANGLE_AC", a, c),
                        ("TRIANGLE_BD", b, d),
                    )
                )
                if apex := triangle_apex(ac, bd, last, direction):
                    channels.extend((ac, bd))
                    apices.append(apex)
            triangle_apices = tuple(apices)

    leg_character, comparisons, divergence = (), (), None
    if not {"G12", "G13", "G15"}.issubset(disabled):
        leg_character, comparisons, divergence = wave_character(
            scenario,
            anchors,
            character_tape if character_tape is not None else WaveCharacterTape(bundle),
            live=live,
            personality="G12" not in disabled,
            volume="G13" not in disabled,
            speed="G15" not in disabled,
        )
    if not any(row.clause == "G13" for row in comparisons):
        observe("G13", "native_volume", "当前没有可同时比较的同源等长作用浪成交量")
    observe(
        "G12",
        "wave_personality",
        "同向广度和情绪分歧另用有明确时点的资料复核，不从指数涨跌反推",
        status="MANUAL",
        unit="NONE",
    )
    if "G14" not in disabled:
        for comparison in measure_shape_pairs(
            scenario.pattern_type, anchors, timing_clock().continuous
        ):
            first, second = comparison.first, comparison.second
            a, b = comparison.amplitudes
            observe(
                "G14",
                f"appearance_{first}_{second}_price",
                f"同级浪 {first} 与 {second}",
                comparison.anchors,
                b,
                a,
                unit="POINTS",
            )
            timing_values = comparison.durations
            observe(
                "G14",
                f"appearance_{first}_{second}_time",
                f"同级浪 {first} 与 {second}",
                comparison.anchors,
                timing_values[1] if timing_values else None,
                timing_values[0] if timing_values else None,
                unit="BARS",
            )
        child_checks = tuple(
            (label, proof[1], proof[2])
            for label in legs
            if anchors.get(label) is not None and (proof := child_proof(label)) is not None
        )
        detail = (
            f"可切换查看已证较小一级的浪 {'、'.join(label for label, _, _ in child_checks)}，再对照外观"
            if child_checks
            else "没有已证较小一级可对照，先保留当前数法与备选"
        )
        observe(
            "G14",
            "degree_appearance",
            f"{detail}，外观不能替代规则或证据",
            tuple(dict.fromkeys(ref for _, refs, _ in child_checks for ref in refs)),
            status="MANUAL",
            unit="NONE",
            witness_at=max((at for _, _, at in child_checks), default=None),
        )
    local_targets = [target for target in targets if target.clause != "G10"]
    if len(local_targets) > 1:
        observe(
            "G04",
            "independent_target_groups",
            "同一候选的同源丈量只算一组，不是成功概率",
            numerator=float(len({row.group for row in local_targets})),
            unit="NONE",
        )
    if "G09" not in disabled:
        for nested in _nested_ending_guidance(
            scenario.structure, bundle, as_of, live, include_log=include_log
        ):
            channels.extend(nested.channels)
            events.extend(nested.channel_events)
    multiples = ()
    if "G17" not in disabled and root is not None and multiple_node_eligible(root):
        witness = multiple_evidence_floor(root)
        if witness <= as_of:
            refs = tuple(get_anchor(p.pivot) for p in root.points)
            if all(
                ref is not None
                and ref.bar_id == p.bar_id
                and p.price_coordinate_id == coordinate_id
                and bars[ref.bar_index].bar_id == p.pivot.extreme_bar_id
                for p, ref in zip(root.points, refs, strict=True)
            ):
                extensions = extension_clocks_at(root, as_of)
                multiples = wave_multiples(
                    root,
                    refs,
                    scenario.scenario_id,
                    known_at=max(witness, *(a.known_at for a in refs), *extensions.values()),
                    extension_legs=frozenset(extensions),
                )
    return ClassicalGuidance(
        version="classical_guidance_v2",
        observations=tuple(observations),
        channels=tuple(channels),
        channel_events=tuple(events),
        time_windows=tuple(windows),
        session_windows=tuple(session_windows),
        calendar_windows=calendar_windows,
        duration_ratios=duration_ratios,
        triangle_apices=triangle_apices,
        leg_character=leg_character,
        character_comparisons=comparisons,
        momentum_divergence=divergence,
        targets=tuple(targets),
        multiples=multiples,
        retracements=tuple(retracements),
        triangle_thrust=triangle_thrust,
    )
