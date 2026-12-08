"""Native spot-index and independent ETF readings admitted at one cutoff."""

from dataclasses import replace

from elliottwaver.brief import BriefRun
from elliottwaver.data.calendar import load_calendar, session_date_at, snapshot_buffer_minutes
from elliottwaver.data.periods import bar_available
from elliottwaver.data.us_index_series import US_INDEX_SERIES
from elliottwaver.errors import DataError
from elliottwaver.evaluation.session_grid import SessionEvidence, calendar_slots
from elliottwaver.schemas.us_index_desk import USIndexDesk, USSeriesReading
from elliottwaver.util import digest


def is_native_index(bundle):
    inst = bundle.instrument
    return (
        inst.market == "US"
        and inst.asset_type == "INDEX"
        and (
            inst.canonical_symbol in US_INDEX_SERIES
            or (inst.us_archive_calendar and inst.us_archive_calendar.index_definition)
        )
    )


def is_independent_tool(bundle, symbol):
    inst, prov = bundle.instrument, bundle.provenance
    return (
        inst.market == "US"
        and inst.asset_type == "EQUITY"
        and inst.currency == "USD"
        and inst.identity_verified
        and inst.canonical_symbol == symbol
        and inst.us_equity_calendar is not None
        and prov.feed == "sip"
        and inst.instrument_id.startswith("alpaca:")
    )


def _reading(bundle, in_archive, brief, *, market, receipt, role):
    prov, inst = bundle.provenance, bundle.instrument
    analysis, raw = bundle.bars[-1], bundle.raw_bars[-1]
    at, ready = raw.end_at, bar_available(analysis, raw, receipt is not None)
    if at > market or ready > (receipt or market):
        return None
    value, witness = raw.close, raw.bar_id
    evidence = (
        "CLOSE_ONLY"
        if "CLOSE_ONLY" in {raw.range_source, analysis.range_source}
        else "BAR_OHLC"
        if raw.range_source == analysis.range_source == "OHLC"
        else "RANGE_UNVERIFIED"
    )
    native = role == "NATIVE_INDEX"
    scope = inst.us_session_profile or prov.session_profile or "provider-regular"
    registration = inst.us_archive_calendar.index_definition if inst.us_archive_calendar else None
    definition = (
        "LAST_ELIGIBLE_TRADE_IN_BAR"
        if not native
        else "LAST_COMPLETE_IN_WINDOW_MINUTE"
        if (
            inst.us_native_index_calendar
            or (registration and registration.close_rule == "LAST_COMPLETE_IN_WINDOW_MINUTE")
        )
        and bundle.timeframe == "1d"
        else "PROVIDER_NATIVE_CLOSE"
        if bundle.timeframe in {"1d", "1w"}
        else "LAST_POINT_IN_COMPLETE_BAR"
    )
    if native and inst.us_session_profile:
        points = [
            row
            for row in bundle.native_index_boundary_points
            if (
                at < row.source_at <= market
                and row.nominal_at <= market
                and (receipt is None or row.observed_at <= receipt)
            )
        ]
        if points:
            point = points[-1]
            at, ready, value, witness, evidence, definition = (
                point.source_at,
                max(point.nominal_at, point.observed_at) if receipt else point.nominal_at,
                point.price,
                point.row_sha256,
                "BOUNDARY_POINT",
                "PUBLISHED_BOUNDARY_POINT",
            )
    clock_matches = brief is not None and brief.last_bar_id in {raw.bar_id, analysis.bar_id}
    return USSeriesReading(
        role=role,
        symbol=inst.canonical_symbol,
        series_id=(
            prov.us_history.series_id
            if prov.us_history and inst.us_archive_calendar
            else registration.publisher_series_id
            if native and registration
            else US_INDEX_SERIES[inst.canonical_symbol].publisher_series_id
            if native
            else inst.instrument_id
        ),
        unit="INDEX_POINTS" if native else "USD",
        feed=prov.feed,
        scope=scope,
        timeframe=bundle.timeframe,
        snapshot_id=bundle.snapshot_id,
        observation_id=witness,
        market_at=at,
        available_at=ready,
        value=value,
        evidence=evidence,
        price_definition=definition,
        wave_state=brief.status if clock_matches else "INSUFFICIENT_DATA",
        direction=(
            brief.cards[0].next_leg_bias
            if clock_matches and brief.cards and brief.status in {"OK", "SEARCH_LIMITED"}
            else None
        ),
        archived_brief=in_archive,
    )


def publication_reading(bundle, *, market, receipt, default_delay):
    inst = bundle.instrument
    day = session_date_at(inst, market)
    native = inst.us_native_index_calendar is not None or inst.us_archive_calendar is not None
    try:
        calendar = load_calendar(inst, day, day, clip_to_coverage=True)
    except DataError:
        return ("WINDOW_UNVERIFIED" if native else "REGULAR_FEED_ONLY"), None
    if day in calendar.unverified_sessions or day > calendar.verified_through:
        return ("WINDOW_UNVERIFIED" if native else "REGULAR_FEED_ONLY"), None
    delay = snapshot_buffer_minutes(bundle, default_delay)
    evidence = SessionEvidence(bundle)
    slots = []
    future = None
    for slot in calendar_slots(
        calendar,
        day,
        calendar.verified_through,
        bundle.timeframe,
        delay,
        week_start=inst.week_start,
    ):
        if not slot.verified:
            break
        if slot.day == day and slot.nominal_at <= market:
            slots.append(slot)
        if slot.nominal_at > market:
            future = slot.nominal_at
            break
    if not native:
        return "REGULAR_FEED_ONLY", future
    if calendar.session_at(market) is None:
        return "OUTSIDE_PUBLICATION_WINDOW", future
    if not slots:
        return "OPEN_SLOT_NOT_DUE", future
    # On a split publication day the preceding segment cannot stand in for a
    # slot that has not yet closed in the segment that just opened.
    session = calendar.session_at(market)
    segment_open = next(start for start, end in session.trading_segments if start <= market < end)
    slot = slots[-1]
    if slot.start < segment_open:
        return "OPEN_SLOT_NOT_DUE", future
    witnessed = evidence.observe(slot, market_by=market, received_by=receipt)
    return ("PUBLISHED" if witnessed.status == "PRICED" else "EXPECTED_PRICE_MISSING"), future


def build_index_desk(
    run, request, settings, *, tool_symbol, tool_source=None, tool_brief=None, archived=None
):
    if not is_native_index(run.prepared):
        return None
    brief = run.brief
    market = request.as_of
    receipt = request.evidence_as_of
    if origin := run.source.provenance.us_history:
        receipt = origin.receipts_at(run.source.as_of, market, receipt)
    native = _reading(
        run.prepared, None, brief, market=market, receipt=receipt, role="NATIVE_INDEX"
    )
    if native is None:
        return None
    state, next_at = publication_reading(
        run.prepared,
        market=market,
        receipt=receipt,
        default_delay=settings.data.delayed_access_buffer_minutes,
    )
    condition = next(
        (
            rule
            for rule in (brief.cards[0].conditions if brief.cards else ())
            if rule.kind in {"CONFIRMATION", "INVALIDATION", "STAGE_EXIT"}
            and rule.coordinate_id == brief.price_coordinate_id
            and rule.active_from <= (receipt or market)
            and (rule.side == "CLOSE" or native.evidence == "BAR_OHLC")
        ),
        None,
    )
    tool = None
    if tool_source is not None and is_independent_tool(tool_source, tool_symbol):
        tool = _reading(
            tool_source, archived, tool_brief, market=market, receipt=receipt, role="NIGHT_TOOL"
        )
    return USIndexDesk(
        market_cutoff=market,
        receipt_cutoff=receipt,
        native=native,
        native_publication=state,
        next_native_at=next_at,
        next_native_condition=condition,
        tool_symbol=tool_symbol,
        tool_role=US_INDEX_SERIES[brief.symbol].reference_role if tool_symbol else None,
        tool_state="AVAILABLE"
        if tool
        else "NO_VISIBLE_TOOL_EVIDENCE"
        if tool_symbol
        else "NOT_CONFIGURED",
        tool=tool,
    )


def attach_index_desk(run: BriefRun, desk: USIndexDesk | None) -> BriefRun:
    if desk is None:
        return run
    brief = run.brief.model_copy(
        update={
            "us_index_desk": desk,
            "us_index_archive_receipt_cutoff": desk.receipt_cutoff
            if run.brief.mode == "FROZEN_DATA_REPLAY" and run.source.provenance.us_history
            else None,
        }
    )
    identity = digest(brief.model_dump(mode="json", exclude={"brief_digest", "generated_at"}))
    return replace(run, brief=brief.model_copy(update={"brief_digest": identity}))
