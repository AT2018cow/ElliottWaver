"""Resolve the optional night tool without substituting it for native evidence."""

from datetime import datetime

from elliottwaver.brief import build_brief
from elliottwaver.data.us_index_series import US_INDEX_SERIES
from elliottwaver.errors import DataError, ElliottWaverError, InputError
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle
from elliottwaver.us_index_desk import build_index_desk, is_independent_tool, is_native_index


def resolve_index_desk(run, request, settings, history, store, *, tool_snapshot=None):
    if not is_native_index(run.prepared):
        if tool_snapshot:
            raise InputError("--night-tool-snapshot requires a registered US spot index")
        return None
    if tool_snapshot and request.mode != "FROZEN_DATA_REPLAY":
        raise InputError("--night-tool-snapshot requires a frozen index replay")
    symbol = run.brief.symbol
    tool = settings.data.us_index_night_tools.get(symbol)
    source = brief = archived = None
    if tool_snapshot:
        if symbol not in US_INDEX_SERIES or (
            run.prepared.instrument.us_archive_calendar is not None
            and run.prepared.instrument.us_archive_calendar.index_definition is not None
            and run.prepared.instrument.us_archive_calendar.index_definition.publisher_series_id
            != symbol
        ):
            raise InputError(
                "This independently archived index does not have a registered night tool"
            )
        tool = US_INDEX_SERIES[symbol].reference_etf
        raw = store.load(tool_snapshot)
        if not is_independent_tool(raw, tool):
            raise InputError(
                f"Night tool snapshot must be the registered full-hours {tool} SIP series"
            )
        cutoff = min(request.as_of, raw.as_of)
        replay = AnalysisRequest(
            symbol=tool, as_of=cutoff, timeframe=raw.timeframe, mode="FROZEN_DATA_REPLAY"
        )
        try:
            source = prepare_bundle(replay, raw)
            if raw.timeframe.endswith("m") and len(source.bars) >= 60:
                analysis = build_brief(
                    replay,
                    raw,
                    settings,
                    include_weekly=False,
                    check_windows=False,
                    summarize_short_history=True,
                )
                brief, source = analysis.brief, analysis.prepared
            store.save(source)
        except DataError:
            # Quote-only results are still useful if analysis cannot be formed.
            pass
    elif tool:
        candidates = []
        for row in history.query(
            tool,
            mode=run.brief.mode,
            session="exchange-23h",
            retrospective=False,
            visible_by=request.knowledge_cutoff,
            limit=24,
        ):
            try:
                prior = history.load(row)
                if (
                    prior.as_of > request.as_of
                    or not prior.timeframe.endswith("m")
                    or prior.last_bar_end_at > request.as_of
                ):
                    continue
                candidate = store.load(prior.input_snapshot_id)
                if is_independent_tool(candidate, tool):
                    stamp = datetime.fromisoformat(row["last_bar_end_at"])
                    candidates.append((stamp, prior, candidate))
            except (ElliottWaverError, OSError, ValueError, TypeError, KeyError):
                continue
        if candidates:
            _, brief, source = max(candidates, key=lambda row: row[0])
            archived = brief.brief_digest
    return build_index_desk(
        run,
        request,
        settings,
        tool_symbol=tool,
        tool_source=source,
        tool_brief=brief,
        archived=archived,
    )
