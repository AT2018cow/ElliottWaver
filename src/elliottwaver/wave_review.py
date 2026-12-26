"""Review the whole frozen pool separately from the issued plans and observations."""

from bisect import bisect_left
from collections import Counter
from dataclasses import asdict

from elliottwaver.brief_reading import (
    ObservationWitnesses,
    _reading_calendar,
    observation_references,
)
from elliottwaver.data.periods import bar_available, coherent_bar_prices
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.engine.branch_events import first_event, static_contrasts
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.engine.current_wave import Extensions, representatives, root_of
from elliottwaver.engine.degree import proof_witness_at
from elliottwaver.engine.projector import project_completed_triangle
from elliottwaver.engine.ranking import explain
from elliottwaver.engine.structure_identity import count_key, plan_structure_evidence, structure_key
from elliottwaver.engine.wave_character import WaveCharacterTape
from elliottwaver.engine.wave_path import WavePath
from elliottwaver.schemas.wave_evidence import (
    AssessedLevel,
    CountAssessment,
    DistanceBand,
    PathCrossing,
    PathWitness,
    StaticWitness,
    WaveEvidence,
    level_key,
)
from elliottwaver.util import digest


def policy_id(settings):
    cfg = settings.index_guidance
    return digest(
        [
            "current-wave-v1",
            cfg.short_sessions,
            cfg.swing_sessions,
            cfg.near_tie_score,
            cfg.near_tie_min_coverage,
            settings.classical_guidance.disabled,
            "reach-60-q75-n20",
            "branch-inequality-role-v1",
            [
                "leg-check-v1",
                4,
                min(5000, settings.search.max_expansions),
                settings.search.max_subwave_depth,
                settings.analysis.scales,
            ],
            settings.scoring.temperature,
        ]
    )


def price_path(request, source, prepared, validator, indicators):
    bars = prepared.bars
    starts = [b.start_at for b in bars]
    gap = {bisect_left(starts, t) for t in proof_gap_times(prepared)}
    calendar = _reading_calendar(source, bars[0].session_date, bars[-1].session_date)
    if calendar and prepared.timeframe == "1d":
        observed = {b.session_date for b in bars}
        dates = [b.session_date for b in bars]
        for day in set(calendar.dates).union(calendar.unverified_sessions) - observed:
            if dates[0] < day <= dates[-1]:
                gap.add(bisect_left(dates, day))
    close_ok = []
    range_ok = []
    available = []
    for i, (b, r) in enumerate(zip(bars, prepared.raw_bars, strict=True)):
        seen = bar_available(b, r, validator.live)
        available.append(seen)
        ok = (
            validator.complete(i)
            and r.is_final
            and b.is_final
            and max(b.usable_at, r.usable_at) <= request.as_of
            and seen <= request.knowledge_cutoff
            and coherent_bar_prices(b, r, prepared.provenance.adjustment, allow_close_only=True)
        )
        close_ok.append(ok)
        range_ok.append(ok and b.range_source == r.range_source == "OHLC")
    return WavePath(bars, available, close_ok, range_ok, gap, indicators.atr)


def projections_for_pool(context, prepared, request, settings, indicators):
    projections = context.projections.copy()
    tape = None
    for row in context.ranked_before_display:
        if row.pattern_type != "TRIANGLE" or row.stage != "COMPLETE":
            continue
        if tape is None:
            tape = WaveCharacterTape(prepared, indicators)
        guidance = build_classical_guidance(
            row,
            prepared,
            as_of=request.knowledge_cutoff,
            disabled=settings.classical_guidance.disabled,
            live=request.mode == "LIVE",
            market_at=request.as_of,
            character_tape=tape,
        )
        projections[row.scenario_id] = project_completed_triangle(
            guidance,
            prepared.bars,
            prepared.provenance.price_coordinate_id,
            request.knowledge_cutoff,
            prepared.instrument.tick_size,
            request.timeframe,
        )
    return projections


def endpoint(point, validator, tape):
    i = point.pivot.index
    j = validator.ends[point.confirmation_bar_end_at]
    bars = tape.bars
    return PathWitness(
        extreme=point.bar_id,
        confirmation=point.raw_confirmation_bar_id,
        extreme_end=bars[i].end_at,
        confirmation_end=bars[j].end_at,
        known_at=point.pivot.confirmed_at,
        price=point.pivot.price,
        bars_from_extreme=tape.age(i),
        bars_from_confirmation=tape.age(j),
        seconds_from_extreme=(bars[-1].end_at - bars[i].end_at).total_seconds(),
        seconds_from_confirmation=(bars[-1].end_at - bars[j].end_at).total_seconds(),
    )


def assess_level(item, row, ref, point, tape, prepared, horizons):
    level = item.condition
    key = level_key(row.scenario_id, item.role, level)
    touch = tape.first(point.pivot.index, level)
    hit = witness = None
    bands = ()
    reason = None
    if touch:
        b = prepared.raw_bars[touch.index]
        hit = PathCrossing(
            raw_id=b.bar_id,
            end_at=b.end_at,
            observable_at=max(touch.observable, point.pivot.confirmed_at),
            after_gap=touch.after_gap,
            phase="BY_CONFIRMATION"
            if b.end_at <= point.confirmation_bar_end_at
            else "AFTER_CONFIRMATION",
        )
        reason = "ALREADY_TOUCHED"
    elif not ref:
        reason = "STATIC_WITNESS_UNAVAILABLE"
    else:
        witness = StaticWitness(
            pivot_id=ref.pivot_id,
            extreme=ref.extreme_raw_bar_id,
            confirmation=ref.confirmation_raw_bar_id,
            known_at=ref.known_at,
        )
        bands = tuple(DistanceBand(sessions=h, **asdict(tape.reach(h, level))) for h in horizons)
    return AssessedLevel(
        level_id=key,
        role=item.role,
        condition=level,
        hit=hit,
        witness=witness,
        distances=bands,
        reason=reason,
    )


def review_pool(request, context, prepared, source, brief, settings, buffer, indicators):
    policy = settings.index_guidance
    horizons = policy.short_sessions, policy.swing_sessions
    pool = context.ranked_before_display
    validator = ObservationWitnesses(request, source, prepared, buffer)
    tape = price_path(request, source, prepared, validator, indicators)
    projections = projections_for_pool(context, prepared, request, settings, indicators)

    def verified(pt):
        return pt.price_coordinate_id == brief.price_coordinate_id and not validator.issue(pt)

    extensions = Extensions(pool, verified, context.zigzags)
    refs = {
        (r.scenario_id, r.condition): r
        for r in observation_references(
            request,
            context.result,
            prepared,
            source,
            buffer,
            pool,
            projections,
            witnesses=validator,
            crossed=lambda i, level: i < len(tape.bars) and tape.first(i, level) is not None,
        )
    }
    checked = []
    for rank, row in enumerate(pool, 1):
        projection = projections.get(row.scenario_id)
        root = root_of(row)
        point = (
            next((pt for pt in reversed(root.points) if pt.pivot.state == "CONFIRMED"), None)
            if root
            else None
        )
        reasons = []
        if brief.reading.market.state != "CHECKED":
            reasons.append(brief.reading.market.state)
        if (
            root is None
            or root.status == "REJECTED"
            or any(rule.status == "FAIL" for rule in root.rules)
        ):
            reasons.append("ROOT_UNVERIFIED")
        if projection is None:
            reasons.append("PROJECTION_PENDING")
        gap = False
        end = None
        levels = []
        successors = ()
        if point is None:
            reasons.append("NO_CONFIRMED_PIVOT")
        elif not verified(point):
            reasons.append(validator.issue(point) or "COORDINATE_MISMATCH")
        else:
            end = endpoint(point, validator, tape)
            gap = tape.gap(point.pivot.index, len(tape.bars) - 1)
            if gap:
                reasons.append("PATH_GAP")
            successors = extensions.successors(row)
            if projection:
                for item in dict.fromkeys(projection.conditions):
                    level = item.condition
                    if (
                        level.coordinate_id != brief.price_coordinate_id
                        or level.active_from > request.knowledge_cutoff
                    ):
                        reasons.append("PROJECTION_MISMATCH")
                        continue
                    ref = refs.get((row.scenario_id, level))
                    levels.append(assess_level(item, row, ref, point, tape, prepared, horizons))
        roles = {x.role for x in levels if x.witness}
        breach = any(x.hit and x.role in {"STAGE_EXIT", "INVALIDATION"} for x in levels)
        if breach or (projection and projection.max_event_bars == 0):
            tier = "ENDED"
            reasons.append("BOUNDARY_CROSSED" if breach else "EXPIRED")
        elif projection and projection.stop_hit:
            tier = "PENDING"
            reasons.append("STOP_UNVERIFIED")
        elif reasons or not roles or (row.stage == "COMPLETE" and not successors):
            tier = "PENDING"
            if not roles:
                reasons.append("NO_STATIC_LEVEL")
            if row.stage == "COMPLETE" and not successors:
                reasons.append("SUCCESSOR_PENDING")
        else:
            tier = "OBSERVABLE" if roles & {"CURRENT_EVIDENCE", "ADVANCE"} else "BOUNDARY"
        near = policy.competing_score(
            pool[0].score.quality_score,
            row.score.quality_score,
            min(pool[0].score.coverage, row.score.coverage),
        )
        next_index = extensions.through(row, successors) + 1 if end else 0
        identity = count_key(row, prepared, brief.symbol, brief.timeframe)
        checked.append(
            CountAssessment(
                scenario_id=row.scenario_id,
                rank=rank,
                structure_key=structure_key(row, prepared, brief.symbol, brief.timeframe),
                count_key=identity,
                sequence=tuple(
                    (
                        "0" if not i else root.child_links[i - 1].wave_label,
                        p.bar_id,
                        p.raw_confirmation_bar_id,
                    )
                    for i, p in enumerate(root.points)
                    if p.pivot.state != "DEVELOPING"
                )
                if root
                else (),
                scales=row.discovered_scales,
                proved=plan_structure_evidence(
                    identity, row.variant, row.structure, row.parent_options
                ),
                proof_at=proof_witness_at(nodes=row.structure.nodes) if root else None,
                parent_slots=tuple(
                    sorted(
                        {
                            (p.parent_key, p.leg_number)
                            for p in row.parent_options
                            if p.status == "VERIFIED" and p.relation == "EXACT_LEG"
                        }
                    )
                ),
                pattern=row.pattern_type,
                variant=row.variant,
                stage=row.stage,
                direction=row.pattern_direction,
                active_wave=projection.active_wave if projection else None,
                current=projection.current_leg_direction if projection else "UNKNOWN",
                advance=projection.advance_direction if projection else "UNKNOWN",
                quality=row.score.quality_score,
                coverage=row.score.coverage,
                weight=row.relative_weight,
                proof=root.status if root else "UNRESOLVED",
                near=near,
                tier=tier,
                reasons=tuple(dict.fromkeys(reasons)),
                endpoint=end,
                has_gap=gap,
                successors=successors,
                explained_through=prepared.raw_bars[next_index - 1].bar_id if end else None,
                unaccounted_from=prepared.raw_bars[next_index].bar_id
                if next_index < len(tape.bars)
                else None,
                levels=levels,
                remaining_bars=projection.max_event_bars if projection else None,
            )
        )
    limited = brief.reading.search.state == "TRUNCATED" or brief.status == "SEARCH_LIMITED"
    readings = tuple(representatives(checked, h, limited) for h in horizons)
    retained = {r.scenario_id for r in brief.index_decision.counts}
    retained.update(k for h in readings for k in h.representatives)
    retained.update(r.scenario_id for r in checked[:3])
    events = tuple(
        event for h in readings if (event := first_event(checked, h, brief.index_decision.periods))
    )
    contrasts = static_contrasts(checked)
    sides, comparisons = explain(
        pool, checked, readings, events, verified, settings.scoring.temperature, contrasts
    )
    retained.update(side.scenario_id for side in sides)
    retained.update(c.right for c in contrasts)
    saved = tuple(r for r in checked if r.scenario_id in retained)
    summary = WaveEvidence(
        policy=policy_id(settings),
        snapshot=brief.input_snapshot_id,
        coordinate=brief.price_coordinate_id,
        signal=brief.last_bar_id,
        cutoff=request.knowledge_cutoff,
        market=brief.reading.market.state,
        search=brief.status,
        pool=len(pool),
        reviewed=len(checked),
        omitted=len(checked) - len(saved),
        tiers=Counter(r.tier for r in checked),
        exclusions=Counter(reason for r in checked for reason in r.reasons),
        counts=saved,
        horizons=readings,
        sides=sides,
        comparisons=comparisons,
        events=events,
        contrasts=contrasts,
    )
    return summary, tuple(checked)
