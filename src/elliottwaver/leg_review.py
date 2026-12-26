"""Freeze each scoped question at its own clock; never upgrade the original tree."""

from elliottwaver.engine.leg_search import LegSearch, distribute, questions
from elliottwaver.schemas.leg_check import LegCheck, LegReview


def daily_questions(brief, pool, prepared, settings):
    evidence = brief.wave_evidence
    if not evidence or not pool:
        return ()
    if evidence.events:
        selected = [item.scenario_id for item in evidence.events[0].effects]
    elif evidence.contrasts:
        selected = [evidence.contrasts[0].left, evidence.contrasts[0].right]
    else:
        selected = list(dict.fromkeys(k for h in evidence.horizons for k in h.representatives))[:2]
        if not selected and evidence.counts[0].tier != "ENDED":
            selected = [pool[0].scenario_id]
    by_id = {r.scenario_id: r for r in pool}
    groups = [
        questions(
            by_id[key],
            prepared,
            evidence.cutoff,
            brief.mode == "LIVE",
            settings.search.max_subwave_depth,
        )
        for key in selected
    ]
    return tuple(distribute(groups))


def review_legs(
    brief,
    prepared,
    settings,
    requests,
    *,
    context,
    parents=(),
    parent_digest=None,
    parent_readable=None,
    weekly_scope=(),
    limit=None,
    previous=(),
):
    cutoff = brief.evidence_as_of or brief.as_of
    live = brief.mode == "LIVE"
    books = {b.timeframe: b for b in (*parents, prepared) if b is not None}
    sources = tuple(
        dict.fromkeys([*(b.snapshot_id for b in books.values()), *(q.snapshot for q in requests)])
    )
    searches = {}
    checks = []
    maximum = min(5000, settings.search.max_expansions)
    if limit is not None:
        maximum = min(limit, maximum)
    remaining = maximum - sum(c.spent for c in previous)
    for i, q in enumerate(requests):
        if i < len(previous):
            checks.append(previous[i])
            continue
        parent = books.get(q.timeframe)
        child = books.get("60m" if q.timeframe == "1d" else "15m")
        if not parent or not child:
            checks.append(
                LegCheck(
                    question=q.key,
                    child=child.snapshot_id if child else None,
                    status="MISSING_INPUT" if q.closed else "PENDING",
                    reason="MISSING_PREFIX" if q.closed else "OPEN_LEG",
                )
            )
            continue
        if q.timeframe not in searches:
            searches[q.timeframe] = LegSearch(parent, child, cutoff, live, settings)
        check = searches[q.timeframe].query(q, remaining // (len(requests) - i))
        checks.append(check)
        remaining -= check.spent
    reason = "NO_CLOSED_DISPUTE" if not checks else "SCOPED_ONLY"
    if context != "DAILY" and not parent_digest:
        reason = "INDEPENDENT_INTRADAY"
    return LegReview(
        context=context,
        signal_input=prepared.snapshot_id,
        cutoff=cutoff,
        parent_digest=parent_digest,
        parent_readable=parent_readable,
        sources=sources,
        questions=requests,
        checks=checks,
        budget=maximum,
        reason=reason,
        weekly_scope=weekly_scope,
    )


def initial_review(
    brief, prepared, settings, pool, background, background_context, weekly, relations
):
    if brief.wave_evidence:
        keys = {c.scenario_id for c in brief.wave_evidence.counts}
        weekly_scope = tuple(
            dict.fromkeys(
                (r.weekly_scenario_id, r.parent_wave_label, r.daily_scenario_id)
                for r in relations
                if r.status == "VERIFIED"
                and r.relation == "EXACT_LEG"
                and r.weekly_scenario_id
                and r.parent_wave_label
                and r.daily_scenario_id in keys
                and r.relative_degree
                and r.relative_degree.known_at <= brief.wave_evidence.cutoff
            )
        )
        requests = daily_questions(brief, pool, prepared, settings)
        return review_legs(
            brief,
            prepared,
            settings,
            requests,
            context="DAILY",
            parents=(weekly,),
            weekly_scope=weekly_scope,
        )
    if brief.timeframe == "15m" and prepared.instrument.asset_type == "INDEX":
        groups = []
        if background and background.timeframe == "60m" and background_context:
            groups = [
                questions(
                    r,
                    background,
                    brief.evidence_as_of or brief.as_of,
                    brief.mode == "LIVE",
                    settings.search.max_subwave_depth,
                )
                for r in background_context.ranked_before_display[:2]
            ]
        return review_legs(
            brief,
            prepared,
            settings,
            distribute(groups, 2),
            context="INTRADAY",
            parents=(background,),
            limit=2500,
        )
    return None
