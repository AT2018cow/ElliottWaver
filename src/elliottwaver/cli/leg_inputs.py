"""Resolve only locally issued evidence visible to this decision."""

import sqlite3
from dataclasses import replace

from elliottwaver.cli.index_context import read_issuance_from_row
from elliottwaver.engine.period_evidence import compatible_source
from elliottwaver.errors import ElliottWaverError
from elliottwaver.history import HistoryStore
from elliottwaver.leg_review import review_legs
from elliottwaver.util import digest


def _incompatible_feed(current, prior):
    # Only canonical, directly recorded source names from the current schema.
    # Other feeds and earlier schemas still need the snapshot identity check.
    known = {"sina-index", "tencent-cn-index", "yahoo-index", "massive-index"}
    return (
        current.mode == prior.mode == "LIVE"
        and current.schema_version == prior.schema_version == "1.4"
        and current.feed in known
        and prior.feed in known
        and current.adjustment in {"none", "basis_date_qfq"}
        and prior.adjustment in {"none", "basis_date_qfq"}
        and (current.feed, current.adjustment) != (prior.feed, prior.adjustment)
    )


def prior_inputs(b, history, store, timeframe, before, frozen=None):
    if not history.path.exists():
        return
    for row, verified in (
        ((r, None) for r in frozen)
        if frozen is not None
        else history.iter_visible(
            b.symbol,
            mode=b.mode,
            timeframe=timeframe,
            retrospective=b.retrospective,
            visible_by=before,
            limit=50,
            session="native"
            if b.us_native_index_calendar
            else "exchange-23h"
            if b.us_equity_calendar
            else "regular",
        )
    ):
        try:
            prior = verified or history.load(row)
            visible = read_issuance_from_row(row, prior)
            if (
                prior.retrospective != b.retrospective
                or not visible
                or max(visible, prior.evidence_as_of or prior.as_of) > before
            ):
                continue
            if _incompatible_feed(b, prior):
                continue
            bundle = store.load(prior.input_snapshot_id)
            if bundle.timeframe != timeframe or bundle.instrument.canonical_symbol != b.symbol:
                continue
            yield prior, visible, bundle
        except (ElliottWaverError, OSError, ValueError):
            continue


def freeze_auxiliary(request, instrument, settings):
    """A bound on eligible rows before this request starts fetching data."""
    if (
        request.mode != "LIVE"
        or request.timeframe != "1d"
        or settings.analysis.engine_profile != "classical_v1"
    ):
        return ()
    history = HistoryStore(settings.cache.directory, read_only=True)
    if not history.path.exists():
        return ()
    try:
        return tuple(
            history.query(
                instrument.canonical_symbol,
                mode="LIVE",
                timeframe="15m",
                visible_by=request.as_of,
                limit=50,
            )
        )
    except (sqlite3.Error, OSError, ValueError, ElliottWaverError):
        return ()


def resolve_leg_inputs(run, store, settings, recap=False, frozen=()):
    b = run.brief
    legs = b.leg_review
    if not legs:
        return run
    history = HistoryStore(settings.cache.directory, read_only=True)
    try:
        if legs.context == "DAILY":
            if b.mode != "LIVE" or not legs.questions:
                return run
            # Do not inspect a later fetch even if processing this symbol took longer.
            for prior, _, minutes in prior_inputs(b, history, store, "15m", b.as_of, frozen):
                if not compatible_source(run.prepared, minutes) or not prior.leg_review:
                    continue
                hourly = next(
                    (
                        bundle
                        for s in prior.leg_review.sources
                        if s != minutes.snapshot_id and (bundle := store.load(s)).timeframe == "60m"
                    ),
                    None,
                )
                if not hourly or not compatible_source(minutes, hourly):
                    continue
                if not any(
                    hourly.bars[0].start_at.date() <= q.left.pivot.extreme_at.date()
                    and hourly.bars[-1].end_at >= q.right.extreme_bar_end_at
                    for q in legs.questions
                    if q.right.extreme_bar_end_at
                ):
                    continue
                legs = review_legs(
                    b,
                    run.prepared,
                    settings,
                    legs.questions,
                    context="DAILY",
                    parents=(run.weekly_prepared, hourly, minutes),
                    weekly_scope=legs.weekly_scope,
                )
                break
        elif run.background_prepared and b.mode == "LIVE":
            cutoff = b.evidence_as_of or b.as_of
            for prior, visible, daily in prior_inputs(b, history, store, "1d", cutoff):
                if (
                    not prior.leg_review
                    or prior.market_asof > b.market_asof
                    or not compatible_source(daily, run.prepared)
                    or daily.instrument.scoped_us_calendar
                    != run.prepared.instrument.scoped_us_calendar
                    or prior.mode != "LIVE"
                    or prior.retrospective != b.retrospective
                    or not prior.leg_review.questions
                ):
                    continue
                requests = (*legs.questions, *prior.leg_review.questions[:2])
                legs = review_legs(
                    b,
                    run.prepared,
                    settings,
                    requests,
                    context="INTRADAY",
                    parents=(daily, run.background_prepared),
                    parent_digest=prior.brief_digest,
                    parent_readable=visible,
                    previous=legs.checks,
                ).model_copy(update={"reason": f"DAILY_PARENT/{prior.market_asof.isoformat()}"})
                break
    except (sqlite3.Error, ElliottWaverError, OSError, ValueError):
        legs = legs.model_copy(update={"reason": "AUXILIARY_UNAVAILABLE"})
    if recap:
        return replace(run, recap_legs=legs.model_copy(update={"context": "RECAP"}))
    if legs == b.leg_review:
        return run
    return with_legs(run, legs)


def frozen_legs(run, auxiliary, settings, store):
    b = run.brief
    if b.mode != "FROZEN_DATA_REPLAY" or not b.leg_review or b.timeframe != "1d":
        raise ValueError("补证需要冻结回放日线")
    for child in auxiliary:
        store.save(child)
    legs = review_legs(
        b,
        run.prepared,
        settings,
        b.leg_review.questions,
        context="DAILY",
        parents=(run.weekly_prepared, *auxiliary),
        weekly_scope=b.leg_review.weekly_scope,
    )
    return with_legs(run, legs)


def with_legs(run, legs):
    b = run.brief
    changed = b.model_copy(update={"leg_review": legs})
    return replace(
        run,
        brief=changed.model_copy(
            update={
                "brief_digest": digest(
                    changed.model_dump(mode="json", exclude={"generated_at", "brief_digest"})
                )
            }
        ),
    )
