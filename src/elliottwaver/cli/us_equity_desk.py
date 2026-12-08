"""Resolve independent desk inputs for automatic and explicit brief commands."""

from pathlib import Path

from elliottwaver.brief import BriefRun
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError, ElliottWaverError, InputError
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.us_equity_desk import build_equity_desk, compatible_equity_reference, equity_scope


def resolve_equity_desk(
    run: BriefRun,
    request: AnalysisRequest,
    settings: Settings,
    history: HistoryStore,
    store: SnapshotStore,
    *,
    regular_snapshot: str | None = None,
    exchange_snapshot: str | None = None,
    regular_source: MarketDataBundle | None = None,
):
    scope = equity_scope(run.source)
    if scope is None:
        if regular_snapshot or exchange_snapshot:
            raise InputError("Equity session context snapshots require a listed U.S. stock or ETF")
        return None
    if request.mode == "LIVE" and (regular_snapshot or exchange_snapshot):
        raise InputError("Explicit context snapshots are only available in frozen replay")
    brief = run.brief

    def archived(which, frame, cutoff):
        for row in history.query(
            brief.symbol,
            mode=brief.mode,
            timeframe=frame,
            retrospective=brief.retrospective,
            visible_by=cutoff,
            session="regular" if which == "REGULAR" else "exchange-23h",
            limit=12,
        ):
            try:
                previous = history.load(row)
                source = store.load(previous.source_snapshot_id)
            except (ElliottWaverError, OSError, ValueError, KeyError):
                continue
            if (
                previous.as_of <= min(cutoff, request.as_of)
                and (previous.evidence_as_of or previous.as_of) <= cutoff
                and compatible_equity_reference(run.source, source, which)
            ):
                yield previous, Path(row["report_path"]), source

    regular = store.load(regular_snapshot) if regular_snapshot else None
    exchange = store.load(exchange_snapshot) if exchange_snapshot else None
    known = request.knowledge_cutoff
    references = {}
    for which, frames in (("REGULAR", ("1d", "1w")), ("EXCHANGE_23H", ("15m", "60m", "1d", "1w"))):
        for frame in frames:
            if (
                (which, frame) == (scope, brief.timeframe)
                or (which == "REGULAR" and regular)
                or (which == "EXCHANGE_23H" and exchange)
            ):
                continue
            if prior := next(archived(which, frame, known), None):
                references[(which, frame)] = prior
    if regular is None and regular_source is not None:
        if compatible_equity_reference(run.source, regular_source, "REGULAR"):
            regular = regular_source
    if regular is None and ("REGULAR", "1d") in references and ("REGULAR", "1w") not in references:
        references[("REGULAR", "1w")] = references[("REGULAR", "1d")]
    prior_night = None
    if scope == "EXCHANGE_23H" and brief.timeframe.endswith("m"):
        day = session_date_at(run.source.instrument, request.as_of)
        try:
            opened = load_calendar(run.source.instrument, day, day).session(day).open_at
        except DataError:
            opened = None
        if opened is not None and opened <= known:
            if prior := next(archived("EXCHANGE_23H", brief.timeframe, opened), None):
                prior_night = prior[0], prior[2]
    return build_equity_desk(
        run,
        request,
        settings,
        regular=regular,
        exchange=exchange,
        archived=references,
        previous_night=prior_night,
        save_snapshot=store.save,
    )
