"""Independent readings of interpretation continuity, without modifying issued plans."""

from elliottwaver.engine.current_wave import TEMPLATES
from elliottwaver.engine.structure_identity import compare_plan_structure
from elliottwaver.index_observations import observe_watch
from elliottwaver.schemas.brief import (
    DecisionCount,
    HypothesisWatch,
    InterpretationChange,
    ObservationReference,
    WatchTerms,
    WaveHistory,
)
from elliottwaver.util import digest


def witness_key(ref):
    c = ref.condition
    return (
        c.kind,
        c.side,
        c.op,
        c.price,
        bool(ref.advances_stage),
        ref.extreme_raw_bar_id,
        ref.confirmation_raw_bar_id,
    )


def terms_key(count):
    return (
        count.pattern,
        count.stage,
        count.root_witnesses,
        tuple(sorted(witness_key(r) for r in count.references)),
    )


def decision_count(row, b):
    refs = tuple(
        ObservationReference(
            scenario_id=row.scenario_id,
            timeframe="1d",
            snapshot_id=b.input_snapshot_id,
            price_coordinate_id=b.price_coordinate_id,
            pivot_id=x.witness.pivot_id,
            extreme_raw_bar_id=x.witness.extreme,
            confirmation_raw_bar_id=x.witness.confirmation,
            known_at=x.witness.known_at,
            condition=x.condition,
            advances_stage=True if x.role == "ADVANCE" else None,
        )
        for x in row.levels
        if x.witness
    )
    return DecisionCount(
        scenario_id=row.scenario_id,
        structure_key=row.structure_key,
        rank=row.rank,
        pattern=row.pattern,
        stage=row.stage,
        direction=row.advance,
        proof=row.proof,
        root_witnesses=tuple((a, c) for _, a, c in row.sequence),
        references=refs,
    )


def new_watch(b, prepared, count, buffer, remaining):
    d = b.index_decision
    if not d.periods or not count.references or remaining == 0:
        return None
    periods = d.periods if remaining is None else d.periods[:remaining]
    t = WatchTerms(
        symbol=b.symbol,
        feed=b.feed,
        adjustment=b.adjustment,
        mode=b.mode,
        retrospective=b.retrospective,
        policy_hash=d.policy_hash,
        origin_session=b.market_asof,
        origin_snapshot=b.source_snapshot_id,
        signal_raw_bar_id=prepared.raw_bars[-1].bar_id,
        issued_at=b.outlook.issued_at if b.outlook else b.evidence_as_of or b.as_of,
        count=count,
        short_sessions=min(d.short_sessions, len(periods)),
        periods=periods,
        daily_buffer_minutes=buffer,
    )
    return HypothesisWatch(watch_id=digest(t), terms=t)


def same_structure(a, b):
    if a.count_key != b.count_key or a.sequence != b.sequence:
        return None
    if a.parent_slots and b.parent_slots and set(a.parent_slots).isdisjoint(b.parent_slots):
        return "CONFLICT"
    if a.proved and b.proved:
        compatible, retained = compare_plan_structure(a.proved, b.proved)
        if not compatible:
            return "CONFLICT"
        if not retained or not set(a.parent_slots) <= set(b.parent_slots):
            return "THINNER"
        if a.proved != b.proved or a.parent_slots != b.parent_slots:
            return "SUPPORTED"
    if a.proof != b.proof:
        return "SUPPORTED" if b.proof == "VERIFIED" else "THINNER"
    if b.tier == "ENDED" and a.tier != "ENDED":
        return "CHALLENGED"
    return "PROMOTED" if b.rank == 1 and a.rank != 1 else "CONTINUES"


def succeeds(a, b):
    n = len(a.sequence)
    if not n or not set(a.scales).intersection(b.scales):
        return False
    if a.stage == "COMPLETE":
        return bool(
            b.sequence
            and a.sequence[-1][1:] == b.sequence[0][1:]
            and any((k, i + 1) in b.parent_slots for k, i in a.parent_slots)
        )
    if (
        a.pattern != b.pattern
        or a.direction != b.direction
        or b.sequence[:n] != a.sequence
        or len(b.sequence) <= n
        or not set(a.parent_slots) <= set(b.parent_slots)
    ):
        return False
    if a.proved and (
        not b.proved
        or not compare_plan_structure(
            a.proved, b.proved.model_copy(update={"count_key": a.count_key})
        )[1]
    ):
        return False
    template = TEMPLATES.get(b.pattern)
    return bool(
        template
        and tuple(p[0] for p in b.sequence) == template.labels[: len(b.sequence)]
        and all(p[2] for p in b.sequence[n:])
    )


def bound_watches(b):
    if not b or not b.index_decision:
        return {}
    hidden = b.evolution.additional if b.evolution else ()
    return {w.watch_id: w for w in (*b.index_decision.watches, *hidden)}


def update_history(b, prepared, assessments, buffer, previous=None, visible_at=None):
    if not b.wave_evidence:
        return b
    prior = b.previous.previous_digest if b.previous else None
    before = (
        previous if previous and previous.evolution and prior == previous.brief_digest else None
    )
    d = b.index_decision
    active = {w.watch_id: w for w in d.watches}
    extra = {}
    changes = []
    selected = {s.scenario_id for s in b.wave_evidence.sides}
    selected.update(x.right for x in b.wave_evidence.contrasts)
    selected.update(c.scenario_id for c in d.counts)
    selected.update(r.scenario_id for r in assessments[:3])
    by_id = {r.scenario_id: r for r in assessments}
    counts = {k: decision_count(by_id[k], b) for k in selected if k in by_id}
    retained = set()
    recorded = set()
    scope = None
    if before:
        if (
            (
                before.symbol,
                before.timeframe,
                before.mode,
                before.feed,
                before.adjustment,
                before.retrospective,
                before.us_equity_calendar,
                before.us_native_index_calendar,
            )
            != (
                b.symbol,
                b.timeframe,
                b.mode,
                b.feed,
                b.adjustment,
                b.retrospective,
                b.us_equity_calendar,
                b.us_native_index_calendar,
            )
            or b.previous.input_change in {"SCOPE", "NOT_COMPARABLE"}
            or b.previous.data_revision == "NOT_COMPARABLE"
        ):
            scope = "NOT_COMPARABLE"
        elif b.previous.data_revision == "REVISED":
            scope = "REVISED"
        elif (
            b.previous.input_change == "CONFIG_CHANGED"
            or b.wave_evidence.policy != before.wave_evidence.policy
        ):
            scope = "POLICY_CHANGED"

    def append(row, watch, kind, old=None, branches=(), facts=(), *, closed=None):
        if watch:
            if watch.watch_id in recorded:
                return
            recorded.add(watch.watch_id)
            if watch.watch_id not in active:
                extra[watch.watch_id] = watch
        origin = old.origin or prior if old else None
        known = (
            max(
                [
                    v
                    for v in [
                        row.proof_at if row else None,
                        *(h.observable_at for h in watch.touches if watch),
                    ]
                    if v
                ],
                default=None,
            )
            if watch
            else (row.proof_at if row else None)
        )
        line = InterpretationChange(
            lineage=old.lineage
            if old
            else digest(
                [
                    b.symbol,
                    b.feed,
                    b.mode,
                    b.market_asof,
                    b.source_snapshot_id,
                    row.scenario_id,
                    watch.watch_id if watch else None,
                ]
            ),
            first_session=old.first_session if old else b.market_asof,
            first_rank=old.first_rank if old else row.rank,
            origin=origin,
            prior=digest(old) if old else None,
            previous_owner=old.owner if old else None,
            previous_rank=old.rank if old else None,
            owner=row.scenario_id if row else None,
            rank=row.rank if row else None,
            watch_id=watch.watch_id if watch else closed,
            kind=kind,
            earlier_state=old.swing_state if old else None,
            short_state=watch.short_state if watch else ("NOT_COMPARABLE" if closed else None),
            swing_state=watch.state if watch else ("NOT_COMPARABLE" if closed else None),
            known_at=known,
            branches=branches,
            proof_changes=facts,
        )
        changes.append(line)
        if row:
            retained.add(row.scenario_id)

    if before:
        old_rows = {r.scenario_id: r for r in before.wave_evidence.counts}
        old_watches = bound_watches(before)
        for old in before.evolution.changes:
            a = old_rows.get(old.owner)
            watch = old_watches.get(old.watch_id)
            if watch and watch.state not in {"WAITING", "INCOMPLETE"}:
                continue
            if not a and not watch:
                continue
            if watch:
                if watch.watch_id in active:
                    watch = active[watch.watch_id]
                elif scope:
                    if scope == "NOT_COMPARABLE":
                        append(None, None, scope, old, closed=watch.watch_id)
                        continue
                    watch = watch.model_copy(update=dict(state=scope, short_state=scope))
                else:
                    receipt = watch.origin_readable_at
                    if not receipt and before.source_snapshot_id == watch.terms.origin_snapshot:
                        receipt = visible_at
                    watch = observe_watch(watch, b, prepared, receipt)
            if scope:
                append(None, watch, scope, old)
                continue
            matches = [
                r
                for r in assessments
                if a and r.count_key == a.count_key and r.sequence == a.sequence
            ]
            if not a and watch:
                matches = [
                    by_id[k]
                    for k, v in counts.items()
                    if terms_key(v) == terms_key(watch.terms.count)
                ]
            row = min(
                matches,
                key=lambda r: (r.structure_key != a.structure_key if a else False, r.rank),
                default=None,
            )
            kind = same_structure(a, row) if a and row else "CONTINUES" if row else "NOT_REPRODUCED"
            branches = ()
            facts = ()
            if not row and a:
                successors = [r for r in assessments if succeeds(a, r)]
                branches = tuple(r.scenario_id for r in successors)
                if len(branches) == 1:
                    row = successors[0]
                    kind = "SUCCESSOR"
                elif branches:
                    kind = "BRANCHED"
                elif b.status == "SEARCH_LIMITED":
                    kind = "SEARCH_LIMITED"
            if kind == "SUPPORTED" and row.proved:
                paths = set(x.leg_path for x in a.proved.subdivisions) if a.proved else set()
                facts = tuple(
                    "/".join(x.leg_path) for x in row.proved.subdivisions if x.leg_path not in paths
                )
                facts += tuple(
                    f"{k}/{i}" for k, i in row.parent_slots if (k, i) not in a.parent_slots
                )
            if not row and not watch:
                if old.kind not in {"NOT_REPRODUCED", "SEARCH_LIMITED", "BRANCHED"}:
                    append(None, None, kind, old, branches)
                continue
            if row and not watch and row.scenario_id not in selected:
                continue
            if row and row.scenario_id in selected:
                unchanged = not watch or terms_key(counts[row.scenario_id]) == terms_key(
                    watch.terms.count
                )
                if (
                    watch
                    and watch.state in {"INCOMPLETE", "EXPIRED"}
                    and d.periods
                    and d.periods[0].start_at > watch.terms.periods[-1].end_at
                ):
                    unchanged = False
                if unchanged and kind not in {"SUCCESSOR", "CONFLICT"}:
                    if watch or row.tier not in {"OBSERVABLE", "BOUNDARY"}:
                        selected.discard(row.scenario_id)
                elif kind in {"PROMOTED", "CONTINUES"}:
                    kind = "TERMS_CHANGED"
            append(row, watch, kind, old, branches, facts)
    for row in assessments:
        if row.scenario_id not in selected:
            continue
        count = counts[row.scenario_id]
        # Reconciliation may keep a completed window alongside its renewal.
        # Bind the current issuance even if the old terms have identical witnesses.
        watch = max(
            (
                w
                for w in d.watches
                if w.terms.count.structure_key == row.structure_key
                and terms_key(w.terms.count) == terms_key(count)
            ),
            key=lambda w: w.terms.periods[0].start_at,
            default=None,
        )
        if not watch and row.tier in {"OBSERVABLE", "BOUNDARY"}:
            watch = new_watch(b, prepared, count, buffer, row.remaining_bars)
        append(row, watch, "NEW")
    required = retained | {r.scenario_id for r in b.wave_evidence.counts}
    saved = tuple(r for r in assessments if r.scenario_id in required)
    ev = b.wave_evidence.model_copy(
        update=dict(counts=saved, omitted=len(assessments) - len(saved))
    )
    history = WaveHistory(previous=prior, changes=changes, additional=tuple(extra.values()))
    return b.model_copy(update={"evolution": history, "wave_evidence": ev})


def settle_wave_history(b, source, readable_at=None):
    """Re-evaluate each named hypothesis exactly once, outside formal plan statistics."""
    if not b.evolution:
        return []
    cutoff = max(source.as_of, source.provenance.fetched_at) if b.mode == "LIVE" else source.as_of
    view = b.model_copy(
        update={
            "as_of": source.as_of,
            "evidence_as_of": cutoff,
            "input_snapshot_id": source.snapshot_id,
            "price_coordinate_id": source.provenance.price_coordinate_id,
            "feed": source.provenance.feed,
            "adjustment": source.provenance.adjustment,
            "symbol": source.instrument.canonical_symbol,
            "reading": None,
        }
    )
    watches = bound_watches(b)
    results = []
    for change in b.evolution.changes:
        if not change.watch_id or change.watch_id not in watches:
            continue
        w = watches[change.watch_id]
        receipt = w.origin_readable_at
        if receipt is None and w.terms.origin_snapshot == b.source_snapshot_id:
            receipt = readable_at
        if w.state in {"WAITING", "INCOMPLETE"}:
            w = observe_watch(w, view, source, receipt)
        results.append(
            dict(
                watch_id=w.watch_id,
                lineage=change.lineage,
                origin=change.origin or b.brief_digest,
                terms=w.terms,
                short_state=w.short_state,
                swing_state=w.state,
                touches=w.touches,
                through=w.checked_through,
                checked_snapshot=w.checked_snapshot,
                first_gap_reason=w.first_gap_reason,
            )
        )
    return results
