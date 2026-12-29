"""CLI entrypoints for daily analysis and research."""

import json
import re
import sqlite3
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import copy
from dataclasses import replace
from datetime import UTC, date, datetime
from functools import wraps
from importlib.metadata import PackageNotFoundError, version
from io import StringIO
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.style import Style
from rich.table import Table
from rich.text import Text
from typer.core import TyperCommand, TyperGroup

from elliottwaver import __version__
from elliottwaver.brief import attach_previous, build_brief
from elliottwaver.budget_reading import budget_reading
from elliottwaver.cli import multi_index, watchlists
from elliottwaver.cli.console_render import render_brief, render_brief_summary, render_result
from elliottwaver.cli.daily import (
    DAILY_HELP,
    LEGACY_INDEX_ENGINE_NOTICE,
    daily_config_path,
    daily_index_rules,
    daily_instrument,
    init_index,
    intraday_availability,
    with_index_feed_defaults,
)
from elliottwaver.cli.equity_independent import resolve_independent_plans
from elliottwaver.cli.index_context import attach_index_context, resolve_index_context
from elliottwaver.cli.leg_inputs import freeze_auxiliary, resolve_leg_inputs
from elliottwaver.cli.multi_index import Period, Task
from elliottwaver.cli.recap import recap_lines
from elliottwaver.cli.us_equity_desk import resolve_equity_desk
from elliottwaver.cli.us_index_desk import resolve_index_desk
from elliottwaver.config import (
    Settings,
    alpaca_credentials,
    large_degree_settings,
    load_settings,
    long_term_settings,
    massive_api_key,
    tushare_token,
)
from elliottwaver.data.alpaca_provider import AlpacaProvider
from elliottwaver.data.calendar import parse_as_of, session_date_at, snapshot_buffer_minutes
from elliottwaver.data.daily_readiness import (
    DailyBarUnavailable,
    DailySourceFailed,
    waiting_for_cn_index_daily,
)
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.router import (
    configured_instrument,
    continuous_feed,
    instrument_us_session,
    validate_snapshot_session,
)
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_book_receipts import SIPBookReceiptStore, capture_sip_book
from elliottwaver.data.us_coverage import us_coverage
from elliottwaver.data.us_history import import_us_history
from elliottwaver.data.us_index_series import US_INDEX_SERIES, index_series_status
from elliottwaver.data.us_market_evidence import USMarketEvidenceStore, select_official_close
from elliottwaver.data.us_market_status import USStatusStore, capture_sip_status
from elliottwaver.data.us_session_access import (
    PROFILE as US_EXCHANGE_HOURS_PROFILE,
)
from elliottwaver.data.us_session_access import (
    access_ledger,
    account_evidence_root,
    adopt_series,
    current_alpaca_account,
    protect_us_publication,
    select_us_session,
    withdraw_series,
)
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.decision_records import business_receipt, business_report, expired_record
from elliottwaver.engine.templates import TEMPLATES
from elliottwaver.equity_intraday_watch import attach_equity_intraday_watch
from elliottwaver.errors import DataError, ElliottWaverError, ExportError, InputError
from elliottwaver.evaluation.index_plans import (
    published_plan_transitions,
    summarize_developing_evidence,
    summarize_index_plans,
    summarize_plan_stability,
)
from elliottwaver.evaluation.replay import replay
from elliottwaver.forecast import ModelRegistry, load_model
from elliottwaver.history import HistoryStore, base_lineage_key
from elliottwaver.retention import after_publication
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Instrument,
    MarketDataBundle,
    USHistorySessionMode,
    USSessionMode,
    USStatusFeed,
)
from elliottwaver.service import AnalysisService, engine_rules_version, prepare_bundle
from elliottwaver.settlement import SettlementStore, settle_wave_conditions, support_matrix
from elliottwaver.timeframes import TIMEFRAMES, Timeframe, normalize_timeframe
from elliottwaver.us_equity_desk import attach_equity_desk
from elliottwaver.us_index_desk import attach_index_desk
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import (
    BRIEF_FORMATS,
    PublicationWindowElapsed,
    publish_brief,
    read_brief_report,
    read_brief_report_components,
    render_issued_brief,
)
from elliottwaver.visualization.brief_text import (
    grouping_followup_text,
    market_time_text,
    mode_text,
    previous_change_text,
    status_text,
    timeframe_text,
)
from elliottwaver.visualization.decision_text import watch_history
from elliottwaver.visualization.report_formatter import publish_report
from elliottwaver.visualization.report_index import report_entry, write_report_index


def guarded(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ElliottWaverError as exc:
            Console(stderr=True).print(f"{exc.code}: {exc}", markup=False)
            raise SystemExit(exc.exit_code) from exc
        except (ValidationError, ValueError) as exc:
            Console(stderr=True).print(f"INVALID_INPUT: {exc}", markup=False)
            raise SystemExit(2) from exc

    return wrapped


class _BriefHistoryUnavailable(DataError):
    def __init__(self, brief: Brief):
        super().__init__("本地历史库不可用，本次分析未发布新简报")
        self.brief = brief


@contextmanager
def _brief_history_access(brief: Brief):
    try:
        yield
    except (OSError, sqlite3.Error) as exc:
        raise _BriefHistoryUnavailable(brief) from exc


def _day(value):
    return date.fromisoformat(value) if value else None


def _anchor(value):
    if not value:
        return None, None
    text = str(value).strip()
    if len(text) == 10:
        return date.fromisoformat(text), None
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("anchor timestamp must include a timezone")
    return None, moment.astimezone(UTC)


def _effective_daily_rules(
    settings: Settings, instrument: Instrument, *, frozen: bool = False
) -> Settings:
    effective, superseded = daily_index_rules(settings, instrument, frozen=frozen)
    if superseded:
        Console(stderr=True).print(LEGACY_INDEX_ENGINE_NOTICE, markup=False)
    return effective


def _instrument_for_snapshot(
    symbol, settings, source=None, *, session=None, feed=None, purpose="issue"
):
    code = symbol.strip().upper()
    if source is not None:
        validate_snapshot_session(source.instrument, session)
    if source is not None and source.instrument.us_archive_calendar is not None:
        if source.instrument.canonical_symbol != code:
            raise InputError("Snapshot instrument does not match the requested archive symbol")
        return source.instrument
    if source is not None and source.instrument.continuous_calendar is not None:
        if source.instrument.canonical_symbol != code:
            raise InputError("Snapshot instrument does not match the requested continuous symbol")
        if code in settings.continuous_instruments:
            current = configured_instrument(code, settings.continuous_instruments)
            if current.instrument_id != source.instrument.instrument_id:
                raise InputError(
                    "Snapshot instrument differs from the currently configured continuous source"
                )
        return source.instrument
    instrument = configured_instrument(symbol, settings.continuous_instruments)
    if source is not None:
        if (
            instrument.canonical_symbol != source.instrument.canonical_symbol
            or instrument.market != source.instrument.market
        ):
            raise InputError("Snapshot security identity does not match the requested symbol")
        return source.instrument
    return select_us_session(
        instrument, settings, session, feed, now=datetime.now(UTC), purpose=purpose
    ).instrument


def _fetched_request(request, bundle, explicit_cutoff):
    if bundle.provenance.frozen_source:
        update = {"mode": "FROZEN_DATA_REPLAY"}
        if not explicit_cutoff:
            update["as_of"] = bundle.bars[-1].usable_at
        return request.model_copy(update=update)
    return request


def _refresh_report_entry(output: Path, settings: Settings) -> None:
    if output.parent.parent.name != "archive":
        return
    symbol_dir = output.parents[2]
    try:
        write_report_index(
            symbol_dir,
            current_report=output,
            night_reference=settings.data.us_index_night_tools.get(symbol_dir.name),
        )
    except OSError as exc:
        Console(stderr=True).print(f"报告已保存，入口页更新失败 · {exc}", markup=False)


def _show_report_entry(console: Console, output: Path) -> None:
    entry = report_entry(output)
    label = "报告入口" if entry != output else "报告目录"
    _show_report_path(console, entry, label)


def _show_report_path(console: Console, entry: Path, label: str) -> None:
    console.print(
        Text(f"{label} · {entry}", style=Style(link=entry.resolve().as_uri())),
        soft_wrap=True,
    )


@guarded
def run_analyze(
    symbol,
    *,
    snapshot=None,
    offline=False,
    as_of=None,
    start=None,
    end=None,
    anchor=None,
    feed=None,
    session=None,
    top_k=None,
    config=None,
    output_dir=None,
    format=None,
    renderer="plotly",
    json_output=False,
    refresh=False,
    open_browser=False,
    allow_stale=False,
    allow_gaps=False,
    long_term=False,
    large_degree=False,
    subwave_depth=None,
    timeframe=None,
):
    settings = load_settings(daily_config_path(config))
    store = SnapshotStore(settings.cache.directory)
    bundle = store.load(snapshot) if snapshot else None
    instrument = _instrument_for_snapshot(
        symbol,
        settings,
        bundle,
        session=session,
        feed=feed,
        purpose="replay" if as_of or end else "issue",
    )
    settings = _effective_daily_rules(settings, instrument, frozen=bool(snapshot or as_of or end))
    if subwave_depth is not None and subwave_depth not in {0, 1, 2}:
        raise InputError("--subwave-depth must be 0, 1, or 2")
    if long_term:
        settings = long_term_settings(settings)
    elif large_degree:
        settings = large_degree_settings(settings)
    if subwave_depth is not None:
        settings = settings.model_copy(
            update={
                "search": settings.search.model_copy(update={"max_subwave_depth": subwave_depth})
            }
        )
    if offline and not snapshot:
        raise InputError("--offline requires --snapshot <snapshot-id>")
    if snapshot:
        cutoff = (
            parse_as_of(
                as_of,
                instrument,
                datetime.now(UTC),
                snapshot_buffer_minutes(bundle, settings.data.delayed_access_buffer_minutes),
            )
            if as_of
            else bundle.as_of
        )
    else:
        cutoff = parse_as_of(
            as_of, instrument, datetime.now(UTC), settings.data.delayed_access_buffer_minutes
        )
    anchor_day, anchor_at = _anchor(anchor)
    request = AnalysisRequest(
        symbol=symbol,
        as_of=cutoff,
        start=_day(start),
        end=_day(end),
        anchor=anchor_day,
        anchor_at=anchor_at,
        feed=feed,
        session=session,
        top_k=top_k,
        allow_stale=allow_stale,
        allow_gaps=allow_gaps,
        mode="FROZEN_DATA_REPLAY" if snapshot or as_of or end else "LIVE",
        timeframe=normalize_timeframe(
            timeframe or (bundle.timeframe if snapshot else settings.analysis.timeframe)
        ),
    )
    service = AnalysisService(settings)
    if not snapshot:
        bundle = fetch_bundle(request, settings, refresh=refresh)
        request = _fetched_request(request, bundle, as_of)
        request = service.with_receipt_cutoff(request, datetime.now(UTC), bundle=bundle)
    bundle = prepare_bundle(request, bundle)
    store.save(bundle)
    result = service.analyze_bundle(request, bundle)
    formats = tuple(format.split(",")) if format is not None else settings.output.formats
    formats = tuple(x.strip() for x in formats if x.strip() and x.strip() != "json")
    with protect_us_publication(
        settings,
        bundle,
        live=request.mode == "LIVE",
        automatic=(session or settings.data.us_session) == "auto",
        now=datetime.now(UTC),
    ):
        output = publish_report(
            result,
            bundle,
            Path(output_dir) if output_dir else settings.output.directory,
            formats,
            renderer,
        )
    _refresh_report_entry(output, settings)
    if json_output:
        print(canonical_json(result))
    else:
        render_result(result)
        _show_report_entry(Console(), output)
        Console().print(f"快照：{bundle.snapshot_id}")
    if open_browser and "html" in formats:
        webbrowser.open((output / "chart.html").resolve().as_uri())
    if result.status == "INSUFFICIENT_DATA" or (result.status == "STALE_DATA" and not allow_stale):
        raise SystemExit(3)
    if result.mode == "LIVE":
        after_publication(output.parents[3], settings, datetime.now(UTC))
    return output


def _choose_brief_timeframe(requested, source, start, cutoff):
    if requested not in {None, "auto"}:
        chosen = normalize_timeframe(requested)
        return chosen, "显式选择"
    if source is not None and source.timeframe == "1w":
        return "1w", "快照本身为周线"
    if source is not None and source.timeframe.endswith("m"):
        return source.timeframe, "快照本身为分钟线"
    if start:
        start_day = _day(start)
        if start_day and (cutoff.date() - start_day).days > 5 * 365:
            return "1w", "请求跨度超过 5 年，自动使用周线"
    return "1d", "默认日线；长历史可用 --timeframe 1w"


def _brief_formats(format: str | None, settings: Settings) -> tuple[str, ...]:
    if format is None:
        return tuple(item for item in settings.output.formats if item in BRIEF_FORMATS)
    return tuple(item for value in format.split(",") if (item := value.strip()) not in {"", "json"})


def _run_brief_core(
    symbol,
    *,
    snapshot=None,
    reference_snapshot=None,
    regular_snapshot=None,
    exchange_snapshot=None,
    night_tool_snapshot=None,
    offline=False,
    as_of=None,
    start=None,
    end=None,
    anchor=None,
    feed=None,
    session=None,
    top_k=None,
    config=None,
    output_dir=None,
    format=None,
    renderer=None,
    refresh=False,
    allow_stale=False,
    allow_gaps=False,
    subwave_depth=None,
    weekly=True,
    window_check=True,
    model=None,
    model_registry=None,
    timeframe="auto",
    settings: Settings | None = None,
    snapshot_bundle: MarketDataBundle | None = None,
    market_cutoff: datetime | None = None,
    replay_end: datetime | None = None,
    replay_parent: str | None = None,
    replay_auxiliary: tuple[MarketDataBundle, ...] = (),
    recap: bool = False,
):
    if settings is None:
        settings = load_settings(daily_config_path(config))
    if subwave_depth is not None and subwave_depth not in {0, 1, 2}:
        raise InputError("--subwave-depth must be 0, 1, or 2")
    if subwave_depth is not None:
        settings = settings.model_copy(
            update={
                "search": settings.search.model_copy(update={"max_subwave_depth": subwave_depth})
            }
        )
    if renderer is None and settings.output.brief_charts and format is None:
        renderer = "plotly"
    if renderer is not None and renderer not in {"plotly", "svg"}:
        raise InputError("请选择 plotly 或 svg")
    if renderer and "html" not in _brief_formats(format, settings):
        if format is not None:
            raise InputError("图表需要 HTML，请使用 --format html 或去掉图表选项")
        format = ",".join((*_brief_formats(format, settings), "html"))
    store = SnapshotStore(settings.cache.directory)
    if offline and not snapshot:
        raise InputError("--offline requires --snapshot <snapshot-id>")
    source = snapshot_bundle
    if source is None and snapshot:
        source = store.load(snapshot)
    instrument = _instrument_for_snapshot(
        symbol,
        settings,
        source,
        session=session,
        feed=feed,
        purpose="replay" if as_of or end else "issue",
    )
    if instrument.continuous_calendar is not None:
        settings = _effective_daily_rules(settings, instrument, frozen=True)
    if as_of:
        cutoff = parse_as_of(
            as_of,
            instrument,
            datetime.now(UTC),
            snapshot_buffer_minutes(source, settings.data.delayed_access_buffer_minutes),
        )
    elif source is not None:
        cutoff = source.as_of
    else:
        cutoff = parse_as_of(
            None,
            instrument,
            market_cutoff or datetime.now(UTC),
            settings.data.delayed_access_buffer_minutes,
        )
    chosen, reason = _choose_brief_timeframe(timeframe, source, start, cutoff)
    if source is not None and source.timeframe == "1w" and chosen == "1d":
        raise InputError("周线快照不能降为日线；请使用 --timeframe 1w")
    anchor_day, anchor_at = _anchor(anchor)
    request = AnalysisRequest(
        symbol=symbol,
        as_of=cutoff,
        bar_end_at=replay_end,
        start=_day(start),
        end=_day(end),
        anchor=anchor_day,
        anchor_at=anchor_at,
        feed=feed,
        session=session,
        top_k=top_k,
        allow_stale=allow_stale,
        allow_gaps=allow_gaps,
        mode="FROZEN_DATA_REPLAY" if snapshot or as_of or end else "LIVE",
        timeframe=chosen,
    )
    frozen_aux = freeze_auxiliary(request, instrument, settings)

    regular_source = None
    if source is None:
        source = fetch_bundle(request, settings, refresh=refresh)
        request = _fetched_request(request, source, as_of)
        cutoff = request.as_of
        if request.mode == "LIVE" and source.instrument.us_equity_calendar:
            try:
                regular_source = fetch_bundle(
                    AnalysisRequest(
                        symbol=symbol,
                        as_of=cutoff,
                        timeframe="1d",
                        session="regular",
                        feed="sip",
                    ),
                    settings,
                )
            except (ElliottWaverError, OSError):
                pass
        request = AnalysisService(settings).with_receipt_cutoff(
            request, datetime.now(UTC), bundle=source
        )
    model_cutoff = cutoff
    profile = source.instrument.scoped_us_calendar
    if profile and request.mode == "LIVE":
        model_cutoff = request.knowledge_cutoff
    if end:
        decision_bundle = prepare_bundle(request, source)
        model_cutoff = min(cutoff, decision_bundle.bars[-1].usable_at)
    model_data = None
    models_data: tuple[dict, ...] = ()
    approved_at = None
    model_issue = None
    filters = dict(
        engine_version=engine_rules_version(settings),
        config_hash=settings.computation_hash,
        timeframe=chosen,
        asset_type=source.instrument.asset_type,
        feed=source.provenance.feed,
        adjustment=source.provenance.adjustment,
        market=source.instrument.market,
        symbol=source.instrument.canonical_symbol,
        session_profile=profile,
        instrument_id=source.instrument.instrument_id if profile else None,
        nominal_delay_minutes=source.provenance.nominal_session_delay_minutes if profile else None,
    )
    try:
        if (
            source.instrument.continuous_calendar is not None
            or source.instrument.us_archive_calendar
        ):
            model_issue = "该连续品种暂无已验证的概率模型" if model else None
        elif model:
            model_data = load_model(Path(model), operational=True)
            if not ModelRegistry._compatible(model_data, **filters):
                model_data = None
                model_issue = "模型与当前市场、周期或配置不兼容"
            elif model_data is not None:
                models_data = (model_data,)
        else:
            registry_path = (
                Path(model_registry)
                if model_registry
                else Path(settings.cache.directory) / "models"
            )
            active_models = ModelRegistry(registry_path).active_models_at(model_cutoff, **filters)
            if active_models:
                models_data = tuple(item["model"] for item in active_models)
                approved_at = max(
                    datetime.fromisoformat(item["approved_at"]) for item in active_models
                )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        model_data = None
        models_data = ()
        model_issue = "无法读取符合发布要求的概率模型"
    brief_options = dict(
        timeframe_reason=reason,
        cache_scope=None if refresh else ("recap" if recap else "brief"),
        include_weekly=weekly,
        check_windows=window_check,
        model=model_data,
        models=models_data,
        model_approved_at=approved_at,
        retrospective=bool(model and model_data),
        model_issue=model_issue,
    )
    run = build_brief(request, source, settings, summarize_short_history=True, **brief_options)
    if getattr(run.brief, "leg_review", None):
        run = resolve_leg_inputs(run, store, settings, recap, frozen_aux)
    if replay_parent is not None and request.mode != "FROZEN_DATA_REPLAY":
        raise InputError("仅可在冻结回放中指定前序")
    if replay_auxiliary:
        from elliottwaver.cli.leg_inputs import frozen_legs

        run = frozen_legs(run, replay_auxiliary, settings, store)
    if recap:
        return run, None
    formats = _brief_formats(format, settings)
    output_root = Path(output_dir) if output_dir else settings.output.directory
    with _brief_history_access(run.brief):
        history = HistoryStore(settings.cache.directory)
        desk = resolve_equity_desk(
            run,
            request,
            settings,
            history,
            store,
            regular_snapshot=regular_snapshot,
            exchange_snapshot=exchange_snapshot,
            regular_source=regular_source,
        )
        context = resolve_index_context(
            run,
            request,
            settings,
            history,
            store,
            reference_snapshot=reference_snapshot,
        )
        independent = resolve_independent_plans(run, history, store)
        index_desk = resolve_index_desk(
            run, request, settings, history, store, tool_snapshot=night_tool_snapshot
        )
    run = attach_equity_desk(run, desk)
    run = attach_index_desk(run, index_desk)
    live = request.mode == "LIVE"
    request_key = digest(
        [
            ("live-brief-v2" if request.evidence_as_of is not None else "live-brief-v1")
            if live
            else "frozen-brief-v1",
            request.model_copy(update={"evidence_as_of": None}),
            source.snapshot_id,
            *([run.prepared.snapshot_id] if not live or request.evidence_as_of is not None else []),
            *([run.brief.brief_digest] if not live else []),
            *([replay_parent] if replay_parent is not None else []),
            engine_rules_version(settings),
            settings.computation_hash,
            settings.index_guidance,
            run.brief.index_guidance.policy_hash if run.brief.index_guidance else None,
            brief_options,
            context.identity if context is not None else None,
            *([desk] if desk is not None else []),
            *([index_desk] if index_desk is not None else []),
            *([independent] if independent else []),
            *(
                [output_root.resolve(), sorted(set(formats)), "plotly"]
                if live and not run.brief.leg_review
                else []
            ),
            *([run.brief.wave_evidence.policy] if run.brief.wave_evidence else []),
        ]
    )
    with store.lock(digest(["brief-lineage", base_lineage_key(run.brief), run.brief.mode])):
        with _brief_history_access(run.brief):
            saved = (
                history.lookup_issuance(request_key)
                if live
                else history.lookup_frozen_report(request_key)
            )
        if saved is not None:
            issued_path, issued_digest = saved
            if not issued_path.exists() and expired_record(
                history.root, issued_path, issued_digest
            ):
                raise DataError(f"原简报已到期，判断已登记，不重复发行 · {issued_digest}")
            issued, result, weekly = read_brief_report_components(
                issued_path, expected_digest=issued_digest
            )
            if issued.mode != request.mode:
                raise DataError("brief retry archive mode does not match the request")
            run = replace(run, brief=issued, result=result, weekly_result=weekly)
            # Keep the original decision, evidence and issuance time across presentations.
            if live and issued.leg_review:
                issued_path = render_issued_brief(run, issued_path, output_root, formats, renderer)
            elif not live:
                issued_path = publish_brief(run, output_root, formats, renderer)
            _refresh_report_entry(issued_path, settings)
            return run, issued_path
        previous_source = None
        previous_result = None
        with _brief_history_access(run.brief):
            try:
                if replay_parent is None:
                    previous_row = history.previous(run.brief)
                else:
                    previous_row = history.by_digest(replay_parent) if replay_parent else None
                    if replay_parent and not previous_row:
                        raise DataError("前序原件不存在")
                previous = None
                if previous_row is not None:
                    previous, previous_result = history.load_report(previous_row)
                    if replay_parent and (
                        previous.symbol != run.brief.symbol
                        or previous.timeframe != run.brief.timeframe
                        or previous.mode != request.mode
                        or previous.retrospective
                        or previous.as_of > request.as_of
                    ):
                        raise DataError("前序原件与本次回放不匹配")
            except DataError:
                if replay_parent:
                    raise
                previous_row, previous, previous_result = None, None, None
        if previous_row is not None:
            try:
                previous_source = store.load(previous_row["source_snapshot_id"])
            except DataError:
                pass
        intraday_witnesses = {}
        if (
            (run.brief.us_equity_calendar or run.brief.us_native_index_calendar)
            and run.brief.timeframe == "1d"
            and previous
            and previous.index_guidance
        ):
            with _brief_history_access(run.brief):
                for track in previous.index_guidance.tracks:
                    if (
                        track.plan
                        and (
                            witness := history.latest_equity_lifecycle(
                                track.plan,
                                retrospective=run.brief.retrospective,
                                visible_by=run.brief.evidence_as_of or run.brief.as_of,
                            )
                        )
                        is not None
                    ):
                        intraday_witnesses[digest(track.plan)] = witness
        summary = run.brief
        for attempt in range(2):
            run = attach_previous(
                run,
                previous,
                previous_row["report_path"] if previous_row is not None else None,
                retained_readable_at=previous_row.get("readable_at") if previous_row else None,
                previous_source=previous_source,
                current_source=run.source,
                previous_result=previous_result,
                intraday_witnesses=intraday_witnesses,
            )
            run = attach_index_context(run, context, settings)
            run = attach_equity_intraday_watch(run, settings, independent)
            store.save(run.source)
            store.save(run.prepared)
            if run.weekly_prepared is not None:
                store.save(run.weekly_prepared)
            if run.background_prepared is not None and run.brief.leg_review:
                store.save(run.background_prepared)
            output = None
            try:
                # Reads can succeed while another WAL connection holds the writer.
                # Hold our reservation through registration, not just a probe.
                with (
                    protect_us_publication(
                        settings,
                        run.source,
                        live=request.mode == "LIVE",
                        automatic=(session or settings.data.us_session) == "auto",
                        now=datetime.now(UTC),
                    ),
                    history.publication_transaction() as db,
                ):
                    output = publish_brief(run, output_root, formats, renderer)
                    if run.brief.mode == "LIVE":
                        published, _ = read_brief_report(
                            output, expected_digest=run.brief.brief_digest
                        )
                        run = replace(run, brief=published)
                    history.register(run.brief, output, request_key=request_key, transaction=db)
            except PublicationWindowElapsed:
                if attempt:
                    raise
                run = build_brief(
                    request, source, settings, summarize_short_history=True, **brief_options
                )
                if run.brief.leg_review:
                    run = resolve_leg_inputs(run, store, settings, False, frozen_aux)
                run = attach_equity_desk(run, desk)
                run = attach_index_desk(run, index_desk)
                summary = run.brief
            except sqlite3.Error as exc:
                if output is not None:
                    raise ExportError(f"简报已保存，但历史登记失败 · {output}") from exc
                raise _BriefHistoryUnavailable(summary) from exc
            else:
                break
    _refresh_report_entry(output, settings)
    return run, output


def _brief_exit_code(status: str, *, allow_stale: bool = False) -> int:
    return 3 if status == "INSUFFICIENT_DATA" or (status == "STALE_DATA" and not allow_stale) else 0


def _show_previous_daily(
    console: Console, instrument: Instrument, settings: Settings, target: date
) -> None:
    root = settings.cache.directory
    try:
        history = HistoryStore(root, read_only=True)
        if not history.path.is_file():
            return
        rows = history.query(
            instrument.canonical_symbol,
            as_of=target,
            mode="LIVE",
            timeframe="1d",
            retrospective=False,
            session=instrument_us_session(instrument),
            visible_by=datetime.now(UTC),
            limit=-1,
        )
    except (OSError, sqlite3.Error):
        console.print("本地历史库不可用 · 无法显示上次有效日线报告。")
        return
    for row in rows:
        try:
            prior = history.load(row)
        except (DataError, OSError, TypeError, ValueError):
            continue
        if (
            prior.symbol != instrument.canonical_symbol
            or prior.mode != "LIVE"
            or prior.timeframe != "1d"
            or prior.market_asof > target
            or prior.retrospective
            or prior.us_equity_calendar != instrument.us_equity_calendar
            or prior.us_native_index_calendar != instrument.us_native_index_calendar
            or prior.status in {"INSUFFICIENT_DATA", "STALE_DATA"}
        ):
            continue
        try:
            directory = Path(row["report_path"])
            path = next(
                (
                    directory / name
                    for name in ("index.html", "report.md", "brief.json")
                    if (directory / name).is_file()
                ),
                None,
            )
            if path is None:
                continue
            link = path.resolve().as_uri()
        except OSError:
            continue
        console.print(
            Text(
                f"上次有效日线报告 · 行情截至 {prior.market_asof} · 本次未新发布 · {path}",
                style=Style(link=link),
            ),
            soft_wrap=True,
        )
        return


def _show_automatic_instrument(
    instrument: Instrument,
    settings: Settings,
    console: Console,
    *,
    session: USSessionMode | None,
    feed: str | None = None,
    native_pair: bool = False,
    task: Task | None = None,
    nominal_delay_minutes: int | None = None,
) -> tuple[int, Path | None, tuple[str, ...]]:
    settings = _effective_daily_rules(settings, instrument)
    report = None
    daily_day = None
    lines: tuple[str, ...] = ()
    current = task.cutoff if task else datetime.now(UTC)
    scan_frames = {"15m"}
    if (
        instrument.us_equity_calendar
        and settings.index_guidance.equity_independent_policy != "OBSERVATION_ONLY"
    ):
        scan_frames.add(settings.index_guidance.intraday_trigger_timeframe)

    def show_period(timeframe: Timeframe) -> int:
        nonlocal report, daily_day
        try:
            run, output = _run_brief_core(
                instrument.canonical_symbol,
                timeframe=timeframe,
                settings=settings,
                session=session,
                feed=feed,
                market_cutoff=current,
                refresh=task.refresh if task else False,
            )
        except _BriefHistoryUnavailable as exc:
            if task:
                return task.fail(timeframe, exc, exc.brief)
            render_brief_summary(
                exc.brief,
                is_index=instrument.asset_type == "INDEX",
                automatic=True,
                console=console,
            )
            console.print(f"{timeframe_text(timeframe)} · {exc}", markup=False)
            return exc.exit_code
        except ElliottWaverError as exc:
            if task:
                return task.fail(timeframe, exc)
            console.print(f"{timeframe_text(timeframe)}暂不可用 · {exc}", markup=False)
            if timeframe == "1d" and isinstance(exc, (DailyBarUnavailable, DailySourceFailed)):
                _show_previous_daily(console, instrument, settings, exc.readiness.expected_session)
            elif timeframe == "1d" and instrument.us_equity_calendar:
                console.print("原全时段预案维持冻结条件，后续证据待补。", markup=False)
                _show_previous_daily(
                    console, instrument, settings, session_date_at(instrument, datetime.now(UTC))
                )
            return exc.exit_code
        except Exception as exc:
            if task:
                return task.fail(timeframe, exc)
            raise
        if timeframe == "1d":
            daily_day = getattr(run.brief, "market_asof", None)
        if task:
            report = output
            code = _brief_exit_code(run.brief.status)
            task.periods[timeframe] = Period(
                "PUBLISHED", code, run.brief.status, run.brief, run, output
            )
            task.show_period(timeframe)
            return code
        render_brief_summary(
            run.brief,
            is_index=instrument.asset_type == "INDEX",
            automatic=True,
            console=console,
            budget_note=budget_reading(run.brief, settings.cache.directory),
        )
        if timeframe == "1d" and (
            waiting := waiting_for_cn_index_daily(
                run.source, settings.data.delayed_access_buffer_minutes
            )
        ):
            console.print(f"当日日线待更新 · {waiting.message()}", markup=False)
        report = output
        if timeframe == "1d" and run.brief.us_equity_calendar and run.brief.index_guidance:
            scan_frames.update(
                track.plan.confirmation_timeframe
                for track in run.brief.index_guidance.tracks
                if track.plan is not None
                and track.observation.state in {"WAITING", "NEAR", "TRIGGERED"}
            )
        return _brief_exit_code(run.brief.status)

    daily_exit = show_period("1d")
    console.print()
    for frame in sorted(scan_frames, key=lambda frame: (frame != "15m", int(frame[:-1]))):
        try:
            intraday = intraday_availability(
                instrument,
                current,
                settings.data.delayed_access_buffer_minutes
                if nominal_delay_minutes is None
                else nominal_delay_minutes,
                **({"minutes": int(frame[:-1])} if frame != "15m" else {}),
            )
        except DataError as exc:
            if task:
                return task.fail(frame, exc), report, lines
            console.print(f"无法确定交易时段 · {exc}", markup=False)
            return daily_exit or exc.exit_code, report, lines
        if intraday == "AVAILABLE":
            show_period(frame)
        elif task:
            task.periods[frame] = Period(intraday)
        elif intraday == "AWAITING_BAR":
            console.print(f"盘中行情待更新 · 首根 {timeframe_text(frame)}尚未到可用时间。")
        elif frame == "15m":
            if native_pair:
                console.print("当前原生点位源不检查盘中条件 · 等待下一条同系列行情。")
            else:
                console.print("当前为非交易时段。")
        if (
            frame == "15m"
            and intraday != "AVAILABLE"
            and not instrument.scoped_us_calendar
            and not instrument.continuous_calendar
            and instrument.asset_type in {"INDEX", "EQUITY"}
        ):
            try:
                run, _ = _run_brief_core(
                    instrument.canonical_symbol,
                    timeframe=frame,
                    settings=settings,
                    session=session,
                    feed=feed,
                    market_cutoff=current,
                    refresh=task.refresh if task else False,
                    recap=True,
                )
                lines = recap_lines(
                    run, current, settings.data.delayed_access_buffer_minutes, daily_day
                )
                store = SnapshotStore(settings.cache.directory)
                store.save(run.prepared)
                if run.background_prepared:
                    store.save(run.background_prepared)
                if task:
                    task.periods[frame] = Period(
                        "RECAP",
                        _brief_exit_code(run.brief.status),
                        run.brief.status,
                        run.brief,
                        run,
                        recap=lines,
                    )
                else:
                    console.print("\n".join(lines), markup=False)
            except (ElliottWaverError, OSError, ValueError) as exc:
                if task:
                    task.fail(frame, exc)
                else:
                    reason = str(exc) if isinstance(exc, ElliottWaverError) else type(exc).__name__
                    warning = f"分时复盘暂不可用 · {reason}"
                    console.print(warning, markup=False)
                    # Without a new daily report or a verified recap, keep the
                    # last successful landing page intact.
                    lines = (warning,) if report is not None else ()
    return daily_exit, report, lines


@guarded
def run_automatic(
    symbol: str, *, config: Path | None = None, session: USSessionMode | None = None
) -> None:
    _automatic(symbol, load_settings(daily_config_path(config)), session=session)


def _automatic(
    symbol: str, settings: Settings, *, session: USSessionMode | None, task: Task | None = None
) -> None:
    instrument = daily_instrument(symbol, settings.default_index, settings=settings)
    settings = with_index_feed_defaults(settings, instrument)
    console = Console(file=StringIO()) if task else Console()
    try:
        selected = select_us_session(
            instrument, settings, session, None, now=task.cutoff if task else datetime.now(UTC)
        )
    except DataError as exc:
        if (
            instrument.market == "US"
            and instrument.asset_type == "EQUITY"
            and str(exc).startswith(("US_23H_SOURCE_WITHDRAWN", "US_23H_SERIES_PAUSED"))
        ):
            prior_scope = instrument.model_copy(
                update={"us_equity_calendar": US_EXCHANGE_HOURS_PROFILE}
            )
            console.print("原全时段预案维持冻结条件，后续证据待补。", markup=False)
            _show_previous_daily(
                console, prior_scope, settings, session_date_at(prior_scope, datetime.now(UTC))
            )
        raise
    instrument = selected.instrument
    if selected.first_adoption:
        console.print("全时段行情已获证 · 本口径与原常规报告分开归档。", markup=False)
    canonical = instrument.canonical_symbol
    tool = settings.data.us_index_night_tools.get(canonical)
    tool_text = None
    if tool:
        console.print(f"{canonical} · 原生指数点位")
        series = US_INDEX_SERIES[canonical]
        role = "波动率期货 ETF" if series.reference_role == "VOLATILITY_FUTURES" else "ETF"
        # Publish the independent tool first so the native report can cite a
        # completed report at its own cutoff, without looking into the future.
        with console.capture() as captured:
            console.print(f"\n独立夜盘参考 · {tool}（{role}） · 不替代 {canonical} 点位")
            try:
                reference = select_us_session(
                    configured_instrument(tool, settings.continuous_instruments),
                    settings,
                    "exchange-23h",
                    "sip",
                    now=datetime.now(UTC),
                )
                _show_automatic_instrument(
                    reference.instrument,
                    settings,
                    console,
                    session="exchange-23h",
                    feed="sip",
                    task=Task(tool, task.cutoff, task.refresh) if task else None,
                    nominal_delay_minutes=(
                        reference.qualification.nominal_delay_minutes
                        if reference.qualification
                        else None
                    ),
                )
            except ElliottWaverError as exc:
                console.print(f"{tool} 全时段行情暂不可用 · {exc}", markup=False)
        tool_text = captured.get()
    daily_exit, report, recap = _show_automatic_instrument(
        instrument,
        settings,
        console,
        session=session,
        native_pair=bool(tool),
        task=task,
        nominal_delay_minutes=(
            selected.qualification.nominal_delay_minutes if selected.qualification else None
        ),
    )
    if not task and not daily_exit and report and (report / "issuance.json").is_file():
        after_publication(settings.output.directory, settings, datetime.now(UTC))
    entry = None
    if tool or recap:
        if tool_text:
            console.file.write(tool_text)
            console.file.flush()
        symbol_dir = settings.output.directory / canonical
        try:
            (symbol_dir / "archive").mkdir(parents=True, exist_ok=True)
            entry = write_report_index(
                symbol_dir, current_report=report, night_reference=tool, recap=recap
            )
        except OSError as exc:
            console.print(f"报告入口更新失败 · {exc}", markup=False)
    if entry is None:
        if report is not None:
            _show_report_entry(console, report)
    else:
        _show_report_path(console, entry, "报告入口")
    if daily_exit and not task:
        raise SystemExit(daily_exit)


@guarded
def run_brief(
    symbol=None,
    *,
    snapshot=None,
    reference_snapshot=None,
    regular_snapshot=None,
    exchange_snapshot=None,
    night_tool_snapshot=None,
    offline=False,
    as_of=None,
    start=None,
    end=None,
    anchor=None,
    feed=None,
    session=None,
    top_k=None,
    config=None,
    output_dir=None,
    format=None,
    renderer=None,
    json_output=False,
    refresh=False,
    open_browser=False,
    allow_stale=False,
    allow_gaps=False,
    subwave_depth=None,
    weekly=True,
    window_check=True,
    model=None,
    model_registry=None,
    timeframe="auto",
    details=False,
    charts=False,
):
    if charts or open_browser:
        renderer = renderer or "plotly"
    settings = load_settings(daily_config_path(config))
    if snapshot and symbol is not None:
        saved = SnapshotStore(settings.cache.directory).load(snapshot)
    else:
        saved = None
    instrument = (
        _instrument_for_snapshot(symbol, settings, saved)
        if saved is not None
        and (
            saved.instrument.continuous_calendar is not None
            or saved.instrument.us_archive_calendar is not None
        )
        else daily_instrument(symbol, settings.default_index, settings=settings)
    )
    settings = with_index_feed_defaults(settings, instrument)
    settings = _effective_daily_rules(settings, instrument, frozen=bool(snapshot or as_of or end))
    formats = _brief_formats(format, settings)
    if open_browser and format is None and "html" not in formats:
        formats = (*formats, "html")
        format = ",".join(formats)
    run, output = _run_brief_core(
        instrument.canonical_symbol,
        snapshot=snapshot,
        reference_snapshot=reference_snapshot,
        regular_snapshot=regular_snapshot,
        exchange_snapshot=exchange_snapshot,
        night_tool_snapshot=night_tool_snapshot,
        offline=offline,
        as_of=as_of,
        start=start,
        end=end,
        anchor=anchor,
        feed=feed,
        session=session,
        top_k=top_k,
        settings=settings,
        output_dir=output_dir,
        format=format,
        renderer=renderer,
        refresh=refresh,
        allow_stale=allow_stale,
        allow_gaps=allow_gaps,
        subwave_depth=subwave_depth,
        weekly=weekly,
        window_check=window_check,
        model=model,
        model_registry=model_registry,
        timeframe=timeframe,
        snapshot_bundle=saved,
    )
    if json_output:
        print(canonical_json(run.brief))
    else:
        note = budget_reading(run.brief, settings.cache.directory)
        if (
            instrument.asset_type == "INDEX"
            and run.brief.timeframe in {"1d", "15m"}
            and not details
        ):
            render_brief_summary(run.brief, is_index=True, config=config, budget_note=note)
        else:
            render_brief(run.brief, run.result, budget_note=note)
        _show_report_entry(Console(), output)
    if renderer or (format is None and settings.output.brief_charts):
        from elliottwaver.visualization.brief_charts import export_charts

        copies = export_charts(output, SnapshotStore(settings.cache.directory), renderer)
        if copies[0].parent != output.resolve() and not json_output:
            print("补图 · " + " · ".join(map(str, copies)))
        if open_browser:
            webbrowser.open(
                (
                    copies[0]
                    if copies[0].parent != output.resolve()
                    else output.resolve() / "index.html"
                ).as_uri()
            )
    exit_code = _brief_exit_code(run.brief.status, allow_stale=allow_stale)
    if exit_code:
        raise SystemExit(exit_code)
    if (
        (output / "issuance.json").is_file()
        and run.brief.mode == "LIVE"
        and not run.brief.retrospective
    ):
        after_publication(output.parents[3], settings, datetime.now(UTC))
    return output


def _read_watchlist(path, settings: Settings | None = None):
    entries = []
    seen = set()
    try:
        lines = Path(path).read_text().splitlines()
    except (OSError, UnicodeError) as exc:
        raise InputError(f"Unable to read watchlist: {path}") from exc
    for line in lines:
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        try:
            symbol = configured_instrument(
                value, settings.continuous_instruments if settings else {}
            ).canonical_symbol
        except InputError as exc:
            entries.append((value, exc))
            continue
        if symbol not in seen:
            seen.add(symbol)
            entries.append((symbol, None))
    return entries


@guarded
def run_watchlist(
    file,
    *,
    output_dir="reports/watchlist",
    as_of=None,
    timeframe="auto",
    config=None,
    json_output=False,
    allow_gaps=False,
    weekly=True,
    window_check=True,
    subwave_depth=None,
    model=None,
    model_registry=None,
    retries=1,
    workers=1,
    retry_delay=0.5,
    refresh=False,
):
    if retries not in {0, 1, 2, 3, 4, 5}:
        raise InputError("--retries must be between 0 and 5")
    if workers not in {1, 2, 4, 8}:
        raise InputError("--workers must be 1, 2, 4, or 8")
    if retry_delay < 0:
        raise InputError("--retry-delay must be non-negative")
    entries = _read_watchlist(file, load_settings(daily_config_path(config)))

    def run_one(entry):
        symbol, route_error = entry
        if route_error is not None:
            return {
                "symbol": symbol,
                "status": "ERROR",
                "brief_digest": None,
                "market_asof": None,
                "feed": None,
                "adjustment": None,
                "timeframe": None,
                "mode": None,
                "path": None,
                "error": f"{route_error.code}: {route_error}",
                "attempts": 0,
                "exit_code": route_error.exit_code,
            }
        attempts = 0
        last_error = None
        for attempt in range(retries + 1):
            attempts = attempt + 1
            try:
                run, output = _run_brief_core(
                    symbol,
                    as_of=as_of,
                    config=config,
                    output_dir=output_dir,
                    format="json",
                    refresh=refresh,
                    allow_gaps=allow_gaps,
                    subwave_depth=subwave_depth,
                    weekly=weekly,
                    window_check=window_check,
                    model=model,
                    model_registry=model_registry,
                    timeframe=timeframe,
                )
                exit_code = _brief_exit_code(run.brief.status)
                return {
                    "symbol": symbol,
                    "status": run.brief.status,
                    "brief_digest": run.brief.brief_digest,
                    "market_asof": str(run.brief.market_asof),
                    "feed": run.brief.feed,
                    "adjustment": run.brief.adjustment,
                    "timeframe": run.brief.timeframe,
                    "mode": run.brief.mode,
                    "path": str(output),
                    "error": "数据不足或陈旧" if exit_code else None,
                    "exit_code": exit_code,
                    "attempts": attempts,
                }
            except SystemExit as exc:
                return {
                    "symbol": symbol,
                    "status": "INSUFFICIENT_DATA",
                    "brief_digest": None,
                    "market_asof": None,
                    "feed": None,
                    "adjustment": None,
                    "timeframe": None,
                    "mode": None,
                    "path": None,
                    "error": "数据不足或陈旧",
                    "attempts": attempts,
                    "exit_code": int(exc.code or 3),
                }
            except ElliottWaverError as exc:
                last_error = {
                    "symbol": symbol,
                    "status": "ERROR",
                    "brief_digest": None,
                    "market_asof": None,
                    "feed": None,
                    "adjustment": None,
                    "timeframe": None,
                    "mode": None,
                    "path": None,
                    "error": f"{exc.code}: {exc}",
                    "attempts": attempts,
                    "exit_code": exc.exit_code,
                }
            except Exception as exc:  # noqa: BLE001
                last_error = {
                    "symbol": symbol,
                    "status": "ERROR",
                    "brief_digest": None,
                    "market_asof": None,
                    "feed": None,
                    "adjustment": None,
                    "timeframe": None,
                    "mode": None,
                    "path": None,
                    "error": f"{type(exc).__name__}: {exc}",
                    "attempts": attempts,
                    "exit_code": 6,
                }
            if attempt < retries and retry_delay:
                time.sleep(retry_delay)
        return last_error

    if workers == 1:
        records = [run_one(entry) for entry in entries]
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            records = list(executor.map(run_one, entries))
    first_exit = next(
        (record["exit_code"] for record in records if record.get("exit_code")),
        0,
    )
    if json_output:
        print(canonical_json(records))
    else:
        table = Table("标的", "状态", "来源", "行情截止", "摘要", "尝试", "错误")
        for record in records:
            table.add_row(
                record["symbol"],
                record["status"],
                record.get("feed") or "—",
                record["market_asof"] or "—",
                (record["brief_digest"] or "—")[:12],
                str(record["attempts"]),
                record["error"] or "—",
            )
        Console().print(table)
    if first_exit:
        raise SystemExit(first_exit)
    if (
        records
        and not model
        and all(
            x["mode"] == "LIVE" and (Path(x["path"]) / "issuance.json").is_file() for x in records
        )
    ):
        after_publication(
            Path(output_dir), load_settings(daily_config_path(config)), datetime.now(UTC)
        )
    return records


@guarded
def run_settle(
    reports,
    *,
    cache_root=None,
    snapshot=None,
    output=None,
    config=None,
    json_output=False,
):
    settings = load_settings(Path(config) if config else None)
    root = Path(cache_root) if cache_root else settings.cache.directory
    source_path = Path(reports)
    requested_digest = None
    if not source_path.exists() and re.fullmatch("[0-9a-f]{64}", str(reports)):
        requested_digest = str(reports)
        store = HistoryStore(root, read_only=True)
        found = store.by_digest(requested_digest) if store.path.exists() else None
        if not found:
            raise InputError("未找到对应的简报摘要")
        source_path = Path(found["report_path"]) / "brief.json"
    if source_path.is_file() or (
        source_path.name == "brief.json" and expired_record(root, source_path.parent)
    ):
        if source_path.name != "brief.json":
            raise InputError("Settlement requires a brief.json file or a report directory")
        paths = [source_path]
    elif source_path.is_dir():
        paths = sorted(source_path.rglob("brief.json"))
    else:
        raise InputError(f"Settlement report path does not exist: {source_path}")
    paths = [path for path in paths if not any(part.startswith(".brief-") for part in path.parts)]
    if not paths:
        raise InputError(f"No published briefs found: {source_path}")
    store = SettlementStore(root)
    snapshots = SnapshotStore(root)
    records = []
    plan_rows = {}
    intraday_plan_rows = {}
    equity_watches = {}
    wave_watches = {}
    issuance_keys = []
    guidance_runs = []
    guidance_receipts = {}
    cancellations = {}
    seen = set()
    exit_code = 0
    settlement_source = None
    for brief_path in paths:
        try:
            brief, _ = business_report(root, brief_path.parent, expected_digest=requested_digest)
            if brief.brief_digest in seen:
                continue
            seen.add(brief.brief_digest)
            if snapshot and settlement_source is None:
                settlement_source = snapshots.load(snapshot)
            source = settlement_source or snapshots.load(brief.source_snapshot_id)
            store.register_brief(brief, brief_path.parent)
            for row in store.settle_brief(brief, brief_path.parent, source):
                records.append(
                    {
                        "symbol": row["symbol"],
                        "brief_digest": row["brief_digest"],
                        "market_asof": row["market_asof"],
                        "event_id": row["event_id"],
                        "scope": row["scope"],
                        "status": row["status"],
                        "latest_revision": row["latest_revision"],
                        "initial": row["initial"],
                        "latest": row["latest"],
                    }
                )
            for row in store.settle_equity_intraday_guidance(
                brief,
                brief_path.parent,
                source,
                receipt_cutoff=(
                    max(source.as_of, source.provenance.fetched_at)
                    if brief.mode == "LIVE"
                    else None
                ),
            ):
                key = row["plan_digest"]
                rank = (brief.as_of, source.as_of, brief.brief_digest)
                if key not in intraday_plan_rows or rank >= intraday_plan_rows[key][0]:
                    intraday_plan_rows[key] = (rank, row)
            if brief.evolution:
                receipt = business_receipt(root, brief_path.parent, brief)
                for wave in settle_wave_conditions(brief, source, receipt):
                    key = wave["watch_id"]
                    order = (brief.as_of, brief.brief_digest)
                    if key not in wave_watches or order > wave_watches[key][0]:
                        wave_watches[key] = (order, wave)
            if observations := store.settle_equity_watch(brief, brief_path.parent, source):
                equity_watches[observations["watch_id"]] = observations
            if brief.index_guidance is not None:
                if brief.mode == "LIVE" and source.snapshot_id == brief.source_snapshot_id:
                    if visible := business_receipt(root, brief_path.parent, brief):
                        guidance_receipts[brief.brief_digest] = max(source.as_of, visible)
                guidance_runs.append((brief, source))
                for track in brief.index_guidance.tracks:
                    group = (
                        brief.symbol,
                        brief.mode,
                        brief.feed,
                        brief.adjustment,
                        brief.index_guidance.policy_hash,
                        brief.config_hash,
                        brief.engine_version,
                        brief.price_coordinate_id,
                        track.horizon,
                        track.holding_sessions,
                    )
                    issuance_keys.append((group, brief.last_bar_end_at))
        except (ElliottWaverError, OSError, ValueError) as exc:
            exit_code = exit_code or (exc.exit_code if isinstance(exc, ElliottWaverError) else 3)
            records.append(
                {
                    "brief_path": str(brief_path),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    result = {"schema_version": "1.0", "records": records}
    intraday_plans = [record for _, record in intraday_plan_rows.values()]
    equity_plans = [row for row in intraday_plans if not row.get("native_index_calendar")]
    native_plans = [row for row in intraday_plans if row.get("native_index_calendar")]
    if equity_plans:
        result["equity_intraday_plans"] = equity_plans
    if wave_watches:
        result["wave_observations"] = [w for _, w in wave_watches.values()]
    if equity_watches:
        result["equity_intraday_observations"] = list(equity_watches.values())
    if native_plans:
        result["native_index_intraday_plans"] = native_plans
    if guidance_runs:
        archive = {brief.brief_digest: brief for brief, _ in guidance_runs}
        for brief in archive.values():
            for identity, event in published_plan_transitions(brief, archive):
                if event.reason not in {"STRUCTURE_REPLACED", "POLICY_CHANGED"}:
                    continue
                earlier = cancellations.get(identity)
                if earlier is None or event.observable_at < earlier.observable_at:
                    cancellations[identity] = event
        for brief, source in guidance_runs:
            for row in store.settle_index_guidance(
                brief,
                source,
                cancellations=cancellations,
                receipt_cutoff=guidance_receipts.get(brief.brief_digest),
            ):
                key = row["plan_digest"]
                previous = plan_rows.get(key)
                rank = (brief.as_of, source.as_of, brief.brief_digest)
                if previous is None or rank >= previous[0]:
                    plan_rows[key] = (rank, row)
        plans = [row for _, row in plan_rows.values()]
        result.update(
            index_plans=plans,
            index_plan_statistics=summarize_index_plans(plans, issuance_keys),
            index_confirmation_research=summarize_developing_evidence(guidance_runs),
            index_plan_stability=summarize_plan_stability(guidance_runs),
        )
    if output:
        atomic_write(Path(output), canonical_json(result) + "\n")
    if json_output:
        print(canonical_json(result))
    else:
        table = Table("标的", "行情截止", "事件", "作用域", "状态", "修订", "最新结果")
        for record in records:
            if "error" in record:
                table.add_row("—", "—", "—", "—", "ERROR", "—", record["error"])
                continue
            latest = record["latest"] or {}
            table.add_row(
                record["symbol"],
                record["market_asof"],
                record["event_id"],
                record["scope"],
                record["status"],
                str(record["latest_revision"]),
                str(latest.get("outcome") or "—"),
            )
        Console().print(table)
        if wave_watches:
            observations = Table("数法观察（独立于预案）", "首次日期", "短线", "波段", "触及栏")
            for _, w in wave_watches.values():
                observations.add_row(
                    w["watch_id"][:10],
                    str(w["terms"].origin_session),
                    w["short_state"],
                    w["swing_state"],
                    "、".join(t.raw_bar_id for t in w["touches"]) or "—",
                )
            Console().print(observations)
        if guidance_runs or intraday_plans:
            alerts = Table("预案", "期限", "状态", "最后观测会话")
            from elliottwaver.visualization.brief_text import PLAN_STATE_TEXT

            for row in [*(plans if guidance_runs else ()), *intraday_plans]:
                obs = row["observation"]
                alerts.add_row(
                    row["plan_id"],
                    "短线" if row["horizon"] == "SHORT" else "波段",
                    PLAN_STATE_TEXT[obs["state"]] if obs["quality"] == "OK" else "数据待核",
                    obs["through_session"] or "—",
                )
            Console().print(alerts)
    if exit_code:
        raise SystemExit(exit_code)
    return result


@guarded
def run_support_matrix(
    *,
    model_summary=None,
    model_registry=None,
    brief_report=None,
    test_receipts=None,
    us23h_seal=None,
    us23h_audit=None,
    us23h_offline_ledger=None,
    us23h_test_root=None,
    us23h_wheel=None,
    us23h_install_receipt=None,
    us23h_shadow_result=None,
    us23h_shadow_seal=None,
    us23h_recognition_result=None,
    us23h_historical_result=None,
    at=None,
    output=None,
    json_output=False,
):
    summary = json.loads(Path(model_summary).read_text()) if model_summary else None
    when = None
    if at is not None:
        try:
            when = datetime.fromisoformat(at)
            if when.utcoffset() is None:
                raise ValueError
        except ValueError as exc:
            raise InputError("--at requires an ISO 8601 timestamp with timezone") from exc
    brief, _ = read_brief_report(Path(brief_report)) if brief_report else (None, None)
    matrix = support_matrix(
        summary,
        registry=ModelRegistry(Path(model_registry)) if model_registry else None,
        brief=brief,
        at=when,
        test_receipts=Path(test_receipts) if test_receipts else None,
        us23h_seal=us23h_seal,
        us23h_audit=us23h_audit,
        us23h_offline_ledger=us23h_offline_ledger,
        us23h_test_root=us23h_test_root,
        us23h_wheel=us23h_wheel,
        us23h_install_receipt=us23h_install_receipt,
        us23h_shadow_result=us23h_shadow_result,
        us23h_shadow_seal=us23h_shadow_seal,
        us23h_recognition_result=us23h_recognition_result,
        us23h_historical_result=us23h_historical_result,
    )
    if output:
        atomic_write(Path(output), canonical_json(matrix) + "\n")
    if json_output:
        print(canonical_json(matrix))
    else:
        table = Table("资产", "周期", "事件", "模型状态", "适用模型", "未通过原因")
        for row in matrix["rows"]:
            table.add_row(
                row["asset_type"],
                row["timeframe"],
                row["event_id"],
                row["model_status"],
                "是" if row["applicable_model"] else "否",
                row["reason"] or "—",
            )
        Console().print(table)
        summary_table = Table("美股全时段", "证据类型", "状态")
        for row in matrix["us23h"]["engineering"]:
            summary_table.add_row(row["gate"], "定向离线", row["status"])
        summary_table.add_row(
            "T13", "全量离线与安装回执", matrix["us23h"]["full_offline_and_package"]
        )
        for subject in matrix["us23h"]["account_and_forward"]["subjects"]:
            for row in subject["market_data"]:
                summary_table.add_row(subject["scope"]["symbol"], row["phase"], row["state"])
            summary_table.add_row(
                subject["scope"]["symbol"],
                "5 / 20 日成熟",
                "AUDIT_REPORTED" if subject["reported_maturity"] else "UNVERIFIED",
            )
        summary_table.add_row(
            "账户与前向", "封存对账摘要", matrix["us23h"]["account_and_forward"]["status"]
        )
        research = matrix["us23h"]["research"]
        historical = matrix["us23h"]["historical_effects"]
        if historical["status"] != "NOT_LINKED":
            accuracy = historical["accuracy"]
            summary_table.add_row(
                "冻结历史",
                "共同收盘方向",
                f"可判 {accuracy['assessed']} / {accuracy['registered']}，不代表模型批准",
            )
        if shadow := research["execution_result"]:
            summary_table.add_row("影子执行", shadow["scope"], shadow["reported_result"])
        if recognition := research["recognition_result"]:
            summary_table.add_row("独立盲标", f"{recognition['cases']} 案", recognition["state"])
        Console().print(summary_table)
    return matrix


@guarded
def run_history(
    symbol=None,
    *,
    as_of=None,
    mode=None,
    timeframe=None,
    session=None,
    config=None,
    acknowledge=None,
    json_output=False,
):
    settings = load_settings(daily_config_path(config))
    instrument = daily_instrument(symbol, settings.default_index, settings=settings)
    settings = with_index_feed_defaults(settings, instrument)
    if session != "archive":
        instrument = select_us_session(
            instrument, settings, session, None, now=datetime.now(UTC), purpose="history"
        ).instrument
    daily_history = symbol is None and mode is None
    lineage = False if daily_history else None
    mode_value = {"live": "LIVE", "frozen": "FROZEN_DATA_REPLAY"}.get(mode, mode)
    if daily_history:
        mode_value = "LIVE"
    timeframe_value = normalize_timeframe(timeframe) if timeframe else None
    as_of_day = _day(as_of)
    store = HistoryStore(settings.cache.directory)
    canonical = instrument.canonical_symbol
    if acknowledge is not None and not store.acknowledge_reminder(
        canonical, acknowledge, mode=mode_value
    ):
        raise InputError("No matching single-index reminder")
    rows = store.query(
        canonical,
        as_of=as_of_day,
        include_pending=instrument.asset_type == "INDEX" and timeframe_value in {None, "1d"},
        mode=mode_value,
        timeframe=timeframe_value,
        retrospective=lineage,
        session="archive" if session == "archive" else instrument_us_session(instrument),
        **(
            {
                "feed": continuous_feed(
                    settings.continuous_instruments[canonical].adapter, instrument
                )
            }
            if instrument.continuous_calendar is not None
            else {}
        ),
    )
    records = []
    for row in rows:
        try:
            brief = store.load(row)
            primary = brief.cards[0].name if brief.cards else "无候选"
            records.append(
                {
                    "brief_digest": row["brief_digest"],
                    "timeframe": brief.timeframe,
                    "market_asof": row["market_asof"],
                    "as_of": row["as_of"],
                    "last_bar_end_at": brief.last_bar_end_at.isoformat()
                    if brief.last_bar_end_at
                    else None,
                    "last_bar_local": market_time_text(brief.last_bar_end_at, brief)
                    if brief.last_bar_end_at
                    else None,
                    "last_bar_id": brief.last_bar_id,
                    "mode": row["mode"],
                    **(
                        {"us_equity_calendar": brief.us_equity_calendar}
                        if brief.us_equity_calendar
                        else {}
                    ),
                    **(
                        {"us_native_index_calendar": brief.us_native_index_calendar}
                        if brief.us_native_index_calendar
                        else {}
                    ),
                    **(
                        {
                            "us_archive_profile": brief.us_archive_profile,
                            "us_archive_series": brief.us_archive_series,
                        }
                        if brief.us_archive_profile
                        else {}
                    ),
                    "status": brief.status,
                    "primary": primary,
                    **({"us_index_desk": brief.us_index_desk} if brief.us_index_desk else {}),
                    **(
                        {"equity_intraday_watch": brief.equity_intraday_watch}
                        if brief.equity_intraday_watch
                        else {}
                    ),
                    **(
                        {"equity_independent_tracks": brief.equity_independent_tracks}
                        if brief.equity_independent_tracks
                        else {}
                    ),
                    **(
                        {
                            "index_decision": brief.index_decision,
                            "watch_history": watch_history(brief),
                        }
                        if brief.index_decision
                        else {}
                    ),
                    "previous_change": brief.previous.change if brief.previous else None,
                    "path": None if row.get("expired") else row["report_path"],
                    "report_state": "EXPIRED" if row.get("expired") else "AVAILABLE",
                    **({"evolution": brief.evolution} if brief.evolution else {}),
                    **(
                        {"grouping_alternatives": brief.grouping_alternatives}
                        if brief.grouping_alternatives
                        else {}
                    ),
                    **(
                        {"grouping_followups": brief.previous.grouping_followups}
                        if brief.previous and brief.previous.grouping_followups
                        else {}
                    ),
                    **(
                        {
                            "index_context": brief.index_context,
                            "intraday_alerts": store.intraday_alerts(
                                canonical, brief_digest=brief.brief_digest
                            ),
                        }
                        if brief.index_context is not None
                        else {}
                    ),
                    **(
                        {
                            "index_guidance": brief.index_guidance,
                            "reminders": store.reminders(
                                canonical, brief_digest=brief.brief_digest
                            ),
                        }
                        if brief.index_guidance is not None
                        else {"index_guidance_state": "NOT_RECORDED"}
                        if instrument.asset_type == "INDEX"
                        else {}
                    ),
                }
            )
        except DataError as exc:
            records.append(
                {
                    "brief_digest": row["brief_digest"],
                    "timeframe": row.get("timeframe"),
                    "market_asof": row["market_asof"],
                    "as_of": row["as_of"],
                    "last_bar_end_at": row.get("last_bar_end_at"),
                    "last_bar_local": None,
                    "last_bar_id": row.get("last_bar_id"),
                    "mode": row["mode"],
                    "status": "UNREADABLE",
                    "primary": None,
                    "previous_change": None,
                    "path": None if row.get("expired") else row["report_path"],
                    "report_state": "UNREADABLE",
                    "error": str(exc),
                }
            )
    pending = (
        store.pending_intraday_alerts(
            canonical,
            mode=mode_value,
            as_of=as_of_day,
            retrospective=lineage,
            session=instrument_us_session(instrument),
        )
        if timeframe_value in {None, "15m"} and instrument.asset_type == "INDEX"
        else []
    )
    if json_output:
        if pending:
            if records:
                records[0]["pending_intraday_alerts"] = pending
            else:
                records.append({"pending_intraday_alerts": pending})
        print(canonical_json(records))
    else:
        console = Console()
        if daily_history:
            console.print(f"{canonical} · 日常分析历史", markup=False)
        table = Table("周期", "行情截止", "模式", "状态", "主选", "与上次相比", "报告")
        for record in records:
            link = Text("已到期" if record["report_state"] == "EXPIRED" else "不可读")
            if record["report_state"] == "AVAILABLE":
                directory = Path(record["path"]).resolve()
                report = directory / "index.html"
                if not report.is_file():
                    report = directory
                link = Text("打开", style=Style(link=report.as_uri()))
            table.add_row(
                timeframe_text(record["timeframe"]) if record["timeframe"] else "—",
                record["last_bar_local"] or record["market_asof"],
                mode_text(record["mode"]),
                "报告不可读" if record["status"] == "UNREADABLE" else status_text(record["status"]),
                record["primary"] or "—",
                previous_change_text(record["previous_change"])
                if record["previous_change"]
                else "—",
                link,
            )
        if records:
            console.print(table)
            for record in records[:3] + records[50:]:
                from elliottwaver.visualization.wave_text import change_lines

                for line in change_lines(record.get("evolution")):
                    console.print("  解释演化 · " + line, markup=False)
                for text in record.get("watch_history", ()):
                    console.print(f"  观察复核 · {text}", markup=False)
                for item in record.get("grouping_followups", ()):
                    if item.status in {"INVALIDATED", "AMBIGUOUS"}:
                        stamp = record["last_bar_local"] or record["market_asof"]
                        console.print(f"{stamp} · {grouping_followup_text(item)}", markup=False)
            if records[0]["report_state"] == "AVAILABLE":
                _show_report_entry(console, Path(records[0]["path"]))
        reminders = (
            store.reminders(canonical, mode=mode_value, as_of=as_of_day, retrospective=lineage)
            if timeframe_value in {None, "1d"}
            else ()
        )
        if reminders:
            from elliottwaver.visualization.brief_text import PLAN_REASON_TEXT

            alerts = Table("本地提醒", "周期", "条件变化", "首次可见", "已查看")
            for item in reminders:
                alerts.add_row(
                    item["transition_id"],
                    "短线" if item["horizon"] == "SHORT" else "波段",
                    PLAN_REASON_TEXT.get(item["reason"], item["reason"]),
                    market_time_text(datetime.fromisoformat(item["first_seen_at"]), canonical),
                    item["acknowledged_at"] or "—",
                )
            console.print(alerts)
        if pending:
            pending_table = Table("未查看的盘中提醒", "周期", "触发可见时刻")
            for alert in pending:
                pending_table.add_row(
                    alert["transition_id"],
                    "短线" if alert["horizon"] == "SHORT" else "波段",
                    market_time_text(datetime.fromisoformat(alert["observable_at"]), canonical),
                )
            console.print(pending_table)
        if not records:
            message = "没有找到历史摘要。"
            if daily_history:
                message += " 可运行 elliottwaver brief 生成收盘判断。"
            console.print(message)
    return records


@guarded
def run_demo(
    symbol="AAPL",
    *,
    bearish=False,
    output_dir="reports/demo",
    renderer="plotly",
    format="html,md",
    json_output=False,
    config=None,
    timeframe=None,
):
    settings = load_settings(Path(config) if config else None)
    bundle = demo_bundle(
        symbol, bearish=bearish, timeframe=timeframe or settings.analysis.timeframe
    )
    request = AnalysisRequest(
        symbol=symbol,
        as_of=bundle.as_of,
        timeframe=bundle.timeframe,
        mode="FROZEN_DATA_REPLAY" if settings.analysis.engine_profile == "classical_v1" else "LIVE",
    )
    bundle = prepare_bundle(request, bundle)
    SnapshotStore(settings.cache.directory).save(bundle)
    result = AnalysisService(settings).analyze_bundle(request, bundle)
    output = publish_report(
        result,
        bundle,
        Path(output_dir),
        tuple(x.strip() for x in format.split(",") if x.strip() != "json"),
        renderer,
    )
    _refresh_report_entry(output, settings)
    if json_output:
        print(canonical_json(result))
    else:
        render_result(result)
        _show_report_entry(Console(), output)
        Console().print(f"快照：{bundle.snapshot_id}")
    return output


@guarded
def run_fetch(
    symbol,
    *,
    start=None,
    end=None,
    as_of=None,
    feed=None,
    session=None,
    config=None,
    refresh=False,
    long_term=False,
    large_degree=False,
    timeframe=None,
):
    settings = load_settings(daily_config_path(config))
    if long_term:
        settings = long_term_settings(settings)
    elif large_degree:
        settings = large_degree_settings(settings)
    instrument = _instrument_for_snapshot(
        symbol,
        settings,
        session=session,
        feed=feed,
        purpose="replay" if as_of or end else "capture",
    )
    cutoff = parse_as_of(
        as_of, instrument, datetime.now(UTC), settings.data.delayed_access_buffer_minutes
    )
    request = AnalysisRequest(
        symbol=symbol,
        as_of=cutoff,
        start=_day(start),
        end=_day(end),
        feed=feed,
        session=session,
        mode="FROZEN_DATA_REPLAY" if as_of or end else "LIVE",
        timeframe=timeframe or settings.analysis.timeframe,
    )
    bundle = fetch_bundle(request, settings, refresh=refresh)
    effective = _fetched_request(request, bundle, as_of)
    if effective.as_of != request.as_of:
        bundle = prepare_bundle(effective, bundle)
        SnapshotStore(settings.cache.directory).save(bundle)
    request = effective
    print(
        canonical_json(
            {
                "snapshot_id": bundle.snapshot_id,
                "symbol": bundle.instrument.canonical_symbol,
                "asset_type": bundle.instrument.asset_type,
                "feed": bundle.provenance.feed,
                "adjustment": bundle.provenance.adjustment,
                "market_asof": bundle.bars[-1].session_date,
                "as_of": bundle.as_of.isoformat(),
                "last_available_at": bundle.bars[-1].usable_at.isoformat(),
                "mode": request.mode,
                "first": bundle.bars[0].session_date,
                "last": bundle.bars[-1].session_date,
                "first_bar_start_at": bundle.bars[0].start_at.isoformat(),
                "last_bar_start_at": bundle.bars[-1].start_at.isoformat(),
                "last_bar_end_at": bundle.bars[-1].end_at.isoformat(),
                "coverage_start": bundle.provenance.coverage_start.isoformat()
                if bundle.provenance.coverage_start
                else None,
                "coverage_end": bundle.provenance.coverage_end.isoformat()
                if bundle.provenance.coverage_end
                else None,
                "coverage_reason": bundle.provenance.coverage_reason or None,
                "session_profile": bundle.provenance.session_profile,
                "source_timeframe": bundle.provenance.source_timeframe or None,
                "aggregation": bundle.provenance.aggregation or None,
                "price_coordinate_id": bundle.provenance.price_coordinate_id,
                "unknown_gap_count": len(missing_intervals(bundle)),
                **(
                    {"native_index_boundary_points": bundle.native_index_boundary_points}
                    if bundle.instrument.us_native_index_calendar
                    else {}
                ),
                **(
                    {
                        "native_index_series": index_series_status(
                            bundle.instrument.canonical_symbol,
                            bundle.provenance.feed,
                            native=bool(bundle.instrument.us_native_index_calendar),
                        )
                    }
                    if bundle.instrument.market == "US" and bundle.instrument.asset_type == "INDEX"
                    else {}
                ),
                **(
                    {
                        "verified_no_trade_count": sum(
                            not row.excluded_prints and not row.halt_evidence_ids
                            for row in bundle.no_trade_intervals
                        ),
                        "filtered_trade_interval_count": sum(
                            bool(row.excluded_prints) and not row.halt_evidence_ids
                            for row in bundle.no_trade_intervals
                        ),
                        "halt_covered_interval_count": sum(
                            bool(row.halt_evidence_ids) for row in bundle.no_trade_intervals
                        ),
                    }
                    if bundle.instrument.us_equity_calendar
                    else {}
                ),
                "bars": len(bundle.bars),
                "timeframe": bundle.timeframe,
            }
        )
    )


@guarded
def run_inspect(snapshot, *, config=None):
    settings = load_settings(daily_config_path(config))
    bundle = SnapshotStore(settings.cache.directory).load(snapshot)
    print(
        canonical_json(
            {
                "snapshot_id": bundle.snapshot_id,
                "instrument": bundle.instrument,
                "asset_type": bundle.instrument.asset_type,
                "bars": len(bundle.bars),
                "first": bundle.bars[0].session_date,
                "last": bundle.bars[-1].session_date,
                "first_bar_start_at": bundle.bars[0].start_at.isoformat(),
                "last_bar_start_at": bundle.bars[-1].start_at.isoformat(),
                "last_bar_end_at": bundle.bars[-1].end_at.isoformat(),
                "last_available_at": bundle.bars[-1].usable_at.isoformat(),
                "unknown_gap_count": len(missing_intervals(bundle)),
                **(
                    {
                        "verified_no_trade_count": sum(
                            not row.excluded_prints and not row.halt_evidence_ids
                            for row in bundle.no_trade_intervals
                        ),
                        "filtered_trade_interval_count": sum(
                            bool(row.excluded_prints) and not row.halt_evidence_ids
                            for row in bundle.no_trade_intervals
                        ),
                        "halt_covered_interval_count": sum(
                            bool(row.halt_evidence_ids) for row in bundle.no_trade_intervals
                        ),
                        "official_close_evidence": bundle.us_official_closes,
                        "halt_intervals": bundle.us_halts,
                    }
                    if bundle.instrument.us_equity_calendar
                    else {}
                ),
                "provenance": bundle.provenance,
                **(
                    {
                        "session_coverage": us_coverage(
                            bundle,
                            market=bundle.as_of,
                            all_frames=True,
                            buffer_minutes=settings.data.delayed_access_buffer_minutes,
                        )
                    }
                    if bundle.instrument.us_session_profile
                    else {}
                ),
            }
        )
    )


@guarded
def run_fetch_us_close(symbol, day, *, start_at=None, end_at=None, config=None):
    settings = load_settings(daily_config_path(config))
    now = datetime.now(UTC)
    selection = select_us_session(
        configured_instrument(symbol, settings.continuous_instruments),
        settings,
        "exchange-23h",
        "sip",
        now=now,
        purpose="capture",
    )
    instrument = selection.instrument

    def cutoff(value):
        if value is None:
            return None
        if len(value) == 10:
            raise InputError("Close slice bounds require a timestamp with an explicit timezone")
        return parse_as_of(value, instrument, now)

    target = _day(day)
    source = AlpacaProvider(settings.data, feed="sip")
    if selection.qualification is not None:
        source = source.with_extended_clock(
            selection.qualification.clock, proof_account=selection.qualification.account_binding
        )
    verified, rows = source.fetch_official_closes(
        instrument, target, now, start_at=cutoff(start_at), end_at=cutoff(end_at)
    )
    store = USMarketEvidenceStore(
        account_evidence_root(settings.cache.directory, getattr(source, "account_binding", None))
    )
    changed = store.save_closes(rows)
    all_rows = store.closes(verified, target, target, now)
    state, close = select_official_close(all_rows, target, now, observed_by=datetime.now(UTC))
    print(
        canonical_json(
            {
                "symbol": verified.canonical_symbol,
                "session_date": target,
                "source": "alpaca-sip-listing-close-v1",
                "read_count": len(rows),
                "updated_receipts": changed,
                "state": state,
                "official_close": close,
            }
        )
    )


@guarded
def run_capture_us_status(symbol, *, seconds=30, feed="sip", config=None):
    settings = load_settings(daily_config_path(config))
    instrument = _instrument_for_snapshot(
        symbol, settings, session="exchange-23h", feed="sip", purpose="capture"
    )
    provider = AlpacaProvider(settings.data, feed="sip")
    instrument = provider.verify_instrument(instrument)
    result = capture_sip_status(
        instrument,
        USStatusStore(
            account_evidence_root(
                settings.cache.directory, getattr(provider, "account_binding", None)
            )
        ),
        settings.data,
        seconds=seconds,
        feed=feed,
    )
    print(
        canonical_json(
            {"symbol": instrument.canonical_symbol, "source": "alpaca-sip-status-v2", **result}
        )
    )


@guarded
def run_capture_us_book(symbol, *, ledger=None, samples=1, every_seconds=1.0, config=None):
    settings = load_settings(daily_config_path(config))
    instrument = _instrument_for_snapshot(
        symbol, settings, session="exchange-23h", feed="sip", purpose="capture"
    )
    provider = AlpacaProvider(settings.data, feed="sip")
    verified = provider.verify_instrument(instrument)
    store = SIPBookReceiptStore(ledger or settings.cache.directory / "us-sip-book.sqlite3")
    result = capture_sip_book(
        verified,
        store,
        provider.http.get_packet,
        samples=samples,
        every_seconds=every_seconds,
    )
    print(
        canonical_json(
            {
                "symbol": verified.canonical_symbol,
                "asset_id": verified.instrument_id,
                "ledger": store.path,
                **result,
            }
        )
    )


@guarded
def run_replay(
    snapshot,
    *,
    start=None,
    end=None,
    step=1,
    output="reports/replay.jsonl",
    config=None,
    allow_gaps=False,
):
    settings = load_settings(daily_config_path(config))
    bundle = SnapshotStore(settings.cache.directory).load(snapshot)
    if bundle.instrument.continuous_calendar is not None:
        settings = _effective_daily_rules(settings, bundle.instrument, frozen=True)
    destination = Path(output)
    # Stream into a temporary artifact before switching the selected generation.
    import os
    import tempfile

    from elliottwaver.evaluation.replay_artifact import publish_replay_artifact

    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".replay-", dir=destination.parent)
    count = 0
    grid_counts = {}
    try:
        with os.fdopen(fd, "w") as stream:
            for result in replay(
                bundle,
                AnalysisService(settings),
                start=_day(start),
                end=_day(end),
                step=step,
                allow_gaps=allow_gaps,
                grid_counts=grid_counts,
            ):
                stream.write(canonical_json(result) + "\n")
                count += 1
            stream.flush()
            os.fsync(stream.fileno())
        if count == 0 and not grid_counts.get("sampled"):
            raise InputError("No eligible sessions in the replay interval")
        publication_status = publish_replay_artifact(
            destination,
            Path(name),
            {
                "schema_version": "1.0",
                "mode": "FROZEN_DATA_REPLAY",
                "source_snapshot_id": bundle.snapshot_id,
                "engine_version": engine_rules_version(settings),
                "config_hash": settings.computation_hash,
                "start": start,
                "end": end,
                "step": step,
                "allow_gaps": allow_gaps,
                "reports": count,
                **({"scoped_slot_audit": grid_counts} if grid_counts else {}),
                **(
                    {
                        "session_profile": bundle.instrument.scoped_us_calendar,
                        "receipt_policy": "NOMINAL_FROZEN_ONLY",
                    }
                    if bundle.instrument.scoped_us_calendar
                    else {}
                ),
                **(
                    {"us_native_index_calendar": bundle.instrument.us_native_index_calendar}
                    if bundle.instrument.us_native_index_calendar
                    else {}
                ),
                **(
                    {"us_equity_calendar": bundle.instrument.us_equity_calendar}
                    if bundle.instrument.us_equity_calendar
                    else {}
                ),
            },
        )
    finally:
        Path(name).unlink(missing_ok=True)
    print(
        canonical_json(
            {
                "mode": "FROZEN_DATA_REPLAY",
                "reports": count,
                **({"scoped_slot_audit": grid_counts} if grid_counts else {}),
                "output": str(destination),
                "publication_status": publication_status,
            }
        )
    )


@guarded
def run_doctor(market=None, *, config=None):
    packages = {}
    for package in (
        "pydantic",
        "numpy",
        "pandas",
        "pyarrow",
        "typer",
        "plotly",
        "exchange-calendars",
        "akshare",
        "alpaca-py",
        "kaleido",
    ):
        try:
            packages[package] = version(package)
        except PackageNotFoundError:
            packages[package] = None
    try:
        alpaca_credentials()
        credentials = True
    except InputError:
        credentials = False
    try:
        tushare_token()
        tushare_credentials = True
    except InputError:
        tushare_credentials = False
    try:
        massive_api_key()
        massive_credentials = True
    except InputError:
        massive_credentials = False
    config_path = daily_config_path(config)
    settings = load_settings(config_path)
    if market is None:
        market = (
            daily_instrument(None, settings.default_index).market
            if settings.default_index
            else "US"
        )
    market = market.upper()
    if market not in {"CN", "US"}:
        raise InputError("市场应为 CN 或 US。")
    index_feed = (
        settings.data.cn_index_intraday_feed if market == "CN" else settings.data.us_index_feed
    )
    print(
        json.dumps(
            {
                "elliottwaver": __version__,
                "market": market,
                "default_index": settings.default_index,
                "config": str(config_path) if config_path else None,
                "packages": packages,
                "alpaca_credentials_configured": credentials,
                "tushare_token_configured": tushare_credentials,
                "massive_api_key_configured": massive_credentials,
                "cn_equity_intraday_feed": settings.data.cn_equity_intraday_feed,
                "cn_index_intraday_feed": settings.data.cn_index_intraday_feed or None,
                "us_index_feed": settings.data.us_index_feed or None,
                **(
                    {
                        "us_native_index_series": {
                            symbol: index_series_status(
                                symbol,
                                settings.data.us_index_feed,
                                settings.data.us_index_night_tools.get(symbol),
                                native=(
                                    symbol == "VIX"
                                    and settings.data.us_session == "native"
                                    and settings.data.us_index_feed == "yahoo-index"
                                ),
                            )
                            for symbol in US_INDEX_SERIES
                        }
                    }
                    if market == "US"
                    else {}
                ),
                "network_smoke": "NOT_RUN",
                "supported_timeframes": TIMEFRAMES,
                "index_timeframes": list(TIMEFRAMES) if index_feed else ["1d", "1w"],
                "supported_patterns": [template.name for template in TEMPLATES],
                "bj_live": "INDEX_ONLY",
                "calibrated_probability": "UNAVAILABLE",
            },
            ensure_ascii=False,
            indent=2,
        )
    )


DAILY_COMMANDS = "日常分析"
ANALYSIS_COMMANDS = "深入分析与本地数据"
RESEARCH_COMMANDS = "批量与研究"
ADVANCED_OPTIONS = "高级选项"


class SymbolCommandGroup(TyperGroup):
    def resolve_command(self, ctx, args):
        token = args[0]
        if not token.startswith("-") and self.get_command(ctx, token) is None:
            return "", self.get_command(ctx, "scan"), args
        return super().resolve_command(ctx, args)


class BriefCommand(TyperCommand):
    def format_help(self, ctx, formatter):
        if ctx.meta.get("brief_help_all"):
            return super().format_help(ctx, formatter)
        summary = copy(self)
        summary.params = [
            param
            for param in self.params
            if getattr(param, "rich_help_panel", None) != ADVANCED_OPTIONS
        ]
        return TyperCommand.format_help(summary, ctx, formatter)


def _show_all_brief_options(ctx: typer.Context, value: bool) -> None:
    if value and not ctx.resilient_parsing:
        ctx.meta["brief_help_all"] = True
        typer.echo(ctx.get_help())
        raise typer.Exit()


app = typer.Typer(
    cls=SymbolCommandGroup,
    no_args_is_help=False,
    help="ElliottWaver 波浪分析。\n\n"
    + DAILY_HELP
    + " 多指数可输入 科创50 SPX，或 add 后直接运行，@组名 查询分组。",
    subcommand_metavar="代码 | 命令",
)
data_app = typer.Typer(no_args_is_help=True)
app.add_typer(data_app, name="data", help="获取或查看行情快照。", rich_help_panel=ANALYSIS_COMMANDS)

reports_app = typer.Typer(no_args_is_help=True)
app.add_typer(
    reports_app, name="reports", help="从简报离线补图。", rich_help_panel=ANALYSIS_COMMANDS
)


@reports_app.command("chart")
@guarded
def reports_chart(
    directory: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
    config: Path | None = None,
    renderer: str | None = None,
    open_browser: bool = typer.Option(False, "--open"),
):
    from elliottwaver.visualization.brief_charts import export_charts

    settings = load_settings(daily_config_path(config))
    paths = export_charts(directory, SnapshotStore(settings.cache.directory), renderer)
    for path in paths:
        print(path)
    if open_browser:
        webbrowser.open(paths[0].as_uri())


us23h_app = typer.Typer(no_args_is_help=True)
app.add_typer(
    us23h_app,
    name="us23h",
    help="封存和核对美股全时段前向证据。",
    rich_help_panel=RESEARCH_COMMANDS,
)


@us23h_app.command("seal")
@guarded
def us23h_seal_command(
    protocol: Annotated[Path, typer.Option(exists=True, dir_okay=False)],
    wheel: Annotated[Path, typer.Option(exists=True, dir_okay=False)],
    output: Annotated[Path, typer.Option(dir_okay=False)],
    config: Path | None = None,
    unbound: Annotated[
        bool, typer.Option(help="只做未绑定账户的工程验收，不能授予自动时段资格。")
    ] = False,
):
    from elliottwaver.evaluation.us23h_acceptance import US23HForwardPlan, seal_us23h_acceptance

    settings = load_settings(daily_config_path(config))
    plan = US23HForwardPlan.model_validate_json(protocol.read_bytes())
    account = None if unbound else current_alpaca_account()
    if account is None and not unbound:
        raise InputError("封存实际账户前请配置 Alpaca 凭证，离线联调可显式使用 --unbound")
    try:
        seal = seal_us23h_acceptance(plan, settings, wheel, output, account_binding=account)
    except FileExistsError as exc:
        raise InputError("前向登记已存在，不能覆盖原封存") from exc
    print(
        canonical_json(
            {
                "seal_id": seal.seal_id,
                "grid_digest": seal.grid_digest,
                "account_bound": bool(account),
                "output": output,
            }
        )
    )


@us23h_app.command("audit")
@guarded
def us23h_audit_command(
    seal: Annotated[Path, typer.Option(exists=True, dir_okay=False)],
    reports: Annotated[Path, typer.Option(exists=True, file_okay=False)],
    output: Annotated[Path, typer.Option(dir_okay=False)],
    captures: Annotated[Path | None, typer.Option(exists=True, dir_okay=False)] = None,
    closure_receipts: Annotated[Path | None, typer.Option(exists=True, file_okay=False)] = None,
    config: Path | None = None,
):
    from pydantic import TypeAdapter

    from elliottwaver.evaluation.us23h_acceptance import (
        US23HForwardSeal,
        reconcile_us23h_acceptance,
    )

    settings = load_settings(daily_config_path(config))
    registration = US23HForwardSeal.model_validate_json(seal.read_bytes())
    snapshot_ids = TypeAdapter(list[str]).validate_json(captures.read_bytes()) if captures else ()
    audit = reconcile_us23h_acceptance(
        registration,
        settings,
        report_directory=reports,
        snapshots=SnapshotStore(settings.cache.directory),
        capture_ids=snapshot_ids,
        output=output,
        closure_receipts=closure_receipts,
    )
    print(
        canonical_json(
            {
                "seal_id": registration.seal_id,
                "audit_digest": audit["audit_digest"],
                "output": output,
            }
        )
    )


@us23h_app.command("clock", help="在封存的维护或周末窗口核对本机 CLI 开市判断。")
@guarded
def us23h_clock_command(
    symbol: str,
    seal: Annotated[Path, typer.Option(exists=True, dir_okay=False)],
    output_dir: Annotated[Path, typer.Option(file_okay=False)],
    config: Path | None = None,
):
    from elliottwaver.evaluation.us23h_acceptance import US23HForwardSeal, capture_us23h_closure

    settings = load_settings(daily_config_path(config))
    registration = US23HForwardSeal.model_validate_json(seal.read_bytes())
    receipt = capture_us23h_closure(registration, settings, symbol.upper(), output_dir)
    print(canonical_json(receipt))


@us23h_app.command("capture", help="在封存窗口内保存指定账户的行情资格证据。")
@guarded
def us23h_capture_command(
    symbol: str,
    seal: Annotated[Path, typer.Option(exists=True, dir_okay=False)],
    timeframe: Annotated[str, typer.Option(help="选择 1m、1d 或 1w。")] = "1m",
    config: Path | None = None,
):
    from elliottwaver.evaluation.us23h_acceptance import US23HForwardSeal, capture_us23h_source

    settings = load_settings(daily_config_path(config))
    registration = US23HForwardSeal.model_validate_json(seal.read_bytes())
    print(canonical_json([capture_us23h_source(registration, settings, symbol.upper(), timeframe)]))


@us23h_app.command("qualify", help="重算原始收讫凭证，登记该标的的自动全时段资格。")
@guarded
def us23h_qualify_command(
    symbol: str,
    seal: Annotated[Path, typer.Option(exists=True, dir_okay=False)],
    reports: Annotated[Path, typer.Option(exists=True, file_okay=False)],
    captures: Annotated[Path, typer.Option(exists=True, dir_okay=False)],
    output: Annotated[Path, typer.Option(dir_okay=False)],
    config: Path | None = None,
    closure_receipts: Annotated[Path | None, typer.Option(exists=True, file_okay=False)] = None,
):
    from pydantic import TypeAdapter

    from elliottwaver.evaluation.us23h_acceptance import US23HForwardSeal, qualify_us23h_source

    settings = load_settings(daily_config_path(config))
    registration = US23HForwardSeal.model_validate_json(seal.read_bytes())
    proof = qualify_us23h_source(
        registration,
        settings,
        symbol.upper(),
        report_directory=reports,
        snapshots=SnapshotStore(settings.cache.directory),
        closure_receipts=closure_receipts,
        capture_ids=TypeAdapter(list[str]).validate_json(captures.read_bytes()),
        output=output,
    )
    print(
        canonical_json(
            {
                "state": "QUALIFIED",
                "symbol": proof.symbol,
                "verified_day": proof.verified_day,
                "audit_digest": proof.audit_digest,
            }
        )
    )


@us23h_app.command("adopt", help="已有历史的工作区明确开始使用已核实的自动全时段口径。")
@guarded
def us23h_adopt_command(symbol: str, config: Path | None = None):
    settings = load_settings(daily_config_path(config))
    ledger = adopt_series(settings, symbol, now=datetime.now(UTC))
    print(
        canonical_json({"state": "ADOPTED", "symbol": ledger.symbol, "old_history_preserved": True})
    )


@us23h_app.command("withdraw", help="停止该标的的新全时段发行，保留既有历史和冻结预案。")
@guarded
def us23h_withdraw_command(
    symbol: str, reason: Annotated[str, typer.Option()], config: Path | None = None
):
    settings = load_settings(daily_config_path(config))
    ledger = withdraw_series(settings.cache.directory, symbol, reason, now=datetime.now(UTC))
    print(
        canonical_json(
            {
                "state": "WITHDRAWN",
                "symbol": ledger.symbol,
                "withdrawn_at": ledger.withdrawn,
                "old_history_preserved": True,
            }
        )
    )


@us23h_app.command("status", help="查看标的的本地自动时段资格及历史撤回记录。")
@guarded
def us23h_status_command(symbol: str, config: Path | None = None):
    settings = load_settings(daily_config_path(config))
    ledger = access_ledger(settings.cache.directory, symbol)
    instrument = configured_instrument(symbol, settings.continuous_instruments)
    reason = None
    try:
        selection = select_us_session(instrument, settings, None, None, now=datetime.now(UTC))
        effective = instrument_us_session(selection.instrument)
        clock = (
            (
                selection.qualification.clock
                if selection.qualification
                else settings.data.sip_clock()
            )
            if selection.instrument.us_equity_calendar
            else None
        )
    except DataError as exc:
        effective, reason, clock = "PAUSED", str(exc), None
    print(
        canonical_json(
            {
                "symbol": ledger.symbol if ledger else symbol.upper(),
                "state": "WITHDRAWN"
                if ledger and ledger.withdrawn
                else "ADOPTED"
                if ledger and ledger.adopted
                else "QUALIFIED"
                if ledger
                else "NOT_QUALIFIED",
                "configured_session": settings.data.us_session,
                "effective_session": effective,
                "effective_source_clock": clock,
                "reason": reason,
                "verified_day": ledger.qualification.verified_day
                if ledger and ledger.qualification
                else None,
                "changes": [
                    {"action": change.action, "at": change.at, "reason": change.reason}
                    for change in ledger.changes
                ]
                if ledger
                else [],
            }
        )
    )


def _show_version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback(invoke_without_command=True)
@guarded
def global_options(
    ctx: typer.Context,
    config: Annotated[Path | None, typer.Option(help="默认自选的配置路径。")] = None,
    output_dir: Annotated[Path | None, typer.Option(help="默认自选的报告目录。")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="默认自选输出 JSON。")] = False,
    refresh: bool = typer.Option(False, help="强制刷新默认自选。"),
    show_version: bool = typer.Option(
        False,
        "--version",
        callback=_show_version,
        is_eager=True,
        help="显示程序版本。",
    ),
) -> None:
    """处理全局选项。"""
    if ctx.invoked_subcommand is not None and (config or output_dir or json_output or refresh):
        raise InputError("指定代码或命令时，请将选项放在代码或命令之后")
    if ctx.invoked_subcommand is None:
        if watchlists.read(config).default:
            return multi_index.execute(
                [], config, output_dir, json_output, refresh, None, datetime.now(UTC)
            )
        default = load_settings(daily_config_path(config)).default_index
        if default:
            symbol = daily_instrument(None, default).canonical_symbol
            if json_output or refresh or output_dir:
                return multi_index.execute(
                    [symbol], config, output_dir, json_output, refresh, None, datetime.now(UTC)
                )
            run_automatic(symbol, config=config)
        elif json_output or refresh or output_dir:
            raise InputError("请先设置默认指数或添加自选指数")
        else:
            typer.echo(ctx.get_help())


@app.command("scan", hidden=True, help="按市场时段自动分析指定股票或指数。")
@guarded
def scan_command(
    symbols: Annotated[list[str], typer.Argument()],
    config: Path | None = None,
    session: USSessionMode | None = None,
    output_dir: Path | None = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
    refresh: bool = False,
):
    if (
        len(symbols) == 1
        and not symbols[0].startswith("@")
        and not (output_dir or json_output or refresh)
    ):
        return run_automatic(symbols[0], config=config, session=session)
    multi_index.execute(
        symbols, config, output_dir, json_output, refresh, session, datetime.now(UTC)
    )


@app.command("rebuild", help="从核验过的多指数归档重建首页。", rich_help_panel=DAILY_COMMANDS)
@guarded
def rebuild_command(config: Path | None = None, output_dir: Path | None = None):
    from elliottwaver.multi_archive import Archive

    archive = Archive(output_dir or load_settings(daily_config_path(config)).output.directory)
    archive.rebuild()
    typer.echo(archive.root / "index.html")


@app.command("show", help="只读查看已保存的多指数报告。", rich_help_panel=DAILY_COMMANDS)
@guarded
def show_command(
    group: Annotated[str | None, typer.Argument()] = None,
    run: str | None = None,
    config: Path | None = None,
    output_dir: Path | None = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
):
    multi_index.show(group, run, config, output_dir, json_output)


@app.command("add", help="添加默认指数，支持 --file 导入清单。", rich_help_panel=DAILY_COMMANDS)
@guarded
def add_command(
    symbols: Annotated[list[str] | None, typer.Argument()] = None,
    file: Path | None = None,
    config: Path | None = None,
):
    tokens = list(symbols or [])
    if file:
        try:
            tokens.extend(
                line.strip()
                for line in file.read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            )
        except OSError as exc:
            raise InputError(f"无法读取 {file}") from exc
    typer.echo(watchlists.edit(config, "add", tokens))


@app.command("remove", help="从默认自选移除。", rich_help_panel=DAILY_COMMANDS)
@guarded
def remove_command(symbols: Annotated[list[str], typer.Argument()], config: Path | None = None):
    typer.echo(watchlists.edit(config, "remove", symbols))


@app.command("list", help="查看自选与分组。", rich_help_panel=DAILY_COMMANDS)
@guarded
def list_command(config: Path | None = None):
    typer.echo(watchlists.describe(watchlists.read(config), config))


@app.command("group", help="查看或替换指数分组。", rich_help_panel=DAILY_COMMANDS)
@guarded
def group_command(
    name: str,
    symbols: Annotated[list[str] | None, typer.Argument()] = None,
    config: Path | None = None,
    delete: bool = False,
    benchmark: str | None = None,
    style: str | None = None,
):
    if not symbols and not delete and benchmark is None and style is None:
        typer.echo(watchlists.describe(watchlists.read(config), config, name))
    else:
        typer.echo(
            watchlists.edit(
                config,
                "delete" if delete else "group",
                symbols or [],
                name=name,
                benchmark=benchmark,
                style=style,
            )
        )


@app.command("init", help="为单项命令设置可选的默认指数。", rich_help_panel=DAILY_COMMANDS)
@guarded
def init_command(
    symbol: str,
    config: Annotated[Path | None, typer.Option(help="沿用指定文件的配置。")] = None,
    yes: bool = typer.Option(False, "--yes", help="保存设置，跳过交互确认。"),
):
    init_index(symbol, config=config, yes=yes)


@app.command("analyze", help="查看单周期的完整数浪与规则。", rich_help_panel=ANALYSIS_COMMANDS)
def analyze_command(
    symbol: str,
    snapshot: str | None = None,
    offline: bool = False,
    as_of: str | None = None,
    start: str | None = None,
    end: str | None = None,
    anchor: str | None = None,
    feed: str | None = None,
    session: USSessionMode | None = None,
    top_k: int | None = None,
    config: Path | None = None,
    output_dir: Path | None = None,
    format: str | None = None,
    renderer: str = "plotly",
    json_output: bool = typer.Option(False, "--json"),
    refresh: bool = False,
    open_browser: bool = typer.Option(False, "--open"),
    allow_stale: bool = False,
    allow_gaps: bool = False,
    long_term: bool = False,
    large_degree: bool = False,
    subwave_depth: int | None = None,
    timeframe: str | None = None,
):
    run_analyze(**locals())


@app.command(
    "brief",
    cls=BriefCommand,
    help="查看收盘波浪判断、短线与波段预案。\n\n"
    "直接运行 elliottwaver brief，或附上指数代码临时查看。"
    "首次可用 elliottwaver init 000688.SH 设置默认指数。",
    rich_help_panel=DAILY_COMMANDS,
)
def brief_command(
    symbol: str | None = typer.Argument(None, help="临时指定标的。省略时使用默认指数。"),
    details: bool = typer.Option(False, "--details", help="查看完整终端简报和规则复核。"),
    open_browser: bool = typer.Option(False, "--open", help="用浏览器打开 HTML 图表。"),
    refresh: bool = typer.Option(False, "--refresh", help="重新向行情源请求数据。"),
    json_output: bool = typer.Option(False, "--json", help="在终端输出结构化 JSON。"),
    format: str | None = typer.Option(None, help="选择保存格式。json 表示只保存 JSON 文件。"),
    help_all: bool = typer.Option(
        False,
        "--help-all",
        is_eager=True,
        callback=_show_all_brief_options,
        help="显示快照、日期、周期和模型等高级选项。",
    ),
    snapshot: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    reference_snapshot: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    regular_snapshot: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    exchange_snapshot: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    night_tool_snapshot: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    offline: bool = typer.Option(False, rich_help_panel=ADVANCED_OPTIONS),
    as_of: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    start: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    end: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    anchor: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    feed: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    session: Annotated[USSessionMode | None, typer.Option(rich_help_panel=ADVANCED_OPTIONS)] = None,
    top_k: int | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    config: Annotated[Path | None, typer.Option(rich_help_panel=ADVANCED_OPTIONS)] = None,
    output_dir: Annotated[Path | None, typer.Option(rich_help_panel=ADVANCED_OPTIONS)] = None,
    renderer: str | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    charts: bool = typer.Option(False, "--charts", help="附带离线主周期与周线图表。"),
    allow_stale: bool = typer.Option(False, rich_help_panel=ADVANCED_OPTIONS),
    allow_gaps: bool = typer.Option(False, rich_help_panel=ADVANCED_OPTIONS),
    subwave_depth: int | None = typer.Option(None, rich_help_panel=ADVANCED_OPTIONS),
    model: Annotated[Path | None, typer.Option(rich_help_panel=ADVANCED_OPTIONS)] = None,
    model_registry: Annotated[Path | None, typer.Option(rich_help_panel=ADVANCED_OPTIONS)] = None,
    weekly: bool = typer.Option(True, rich_help_panel=ADVANCED_OPTIONS),
    window_check: bool = typer.Option(True, rich_help_panel=ADVANCED_OPTIONS),
    timeframe: str = typer.Option("auto", rich_help_panel=ADVANCED_OPTIONS),
):
    del help_all
    run_brief(**locals())


@app.command(
    "intraday",
    help="查看 15 分钟波浪判断与 60 分钟背景，指数另核对日线预案。",
    rich_help_panel=DAILY_COMMANDS,
)
def intraday_command(
    symbol: str | None = typer.Argument(None, help="指定股票或指数。省略时使用默认指数。"),
    details: bool = typer.Option(False, "--details", help="查看完整终端简报。"),
    open_browser: bool = typer.Option(False, "--open", help="用浏览器打开 HTML 图表。"),
    refresh: bool = typer.Option(False, "--refresh", help="重新向行情源请求数据。"),
    json_output: bool = typer.Option(False, "--json", help="在终端输出结构化 JSON。"),
    session: Annotated[USSessionMode | None, typer.Option(rich_help_panel=ADVANCED_OPTIONS)] = None,
    config: Annotated[Path | None, typer.Option(help="使用指定配置文件。")] = None,
):
    run_brief(**locals(), timeframe="15m")


@app.command("watchlist", help="为一组标的生成摘要。", rich_help_panel=RESEARCH_COMMANDS)
def watchlist_command(
    file: Path,
    output_dir: Path = Path("reports/watchlist"),
    as_of: str | None = None,
    timeframe: str = "auto",
    config: Path | None = None,
    json_output: bool = typer.Option(False, "--json"),
    allow_gaps: bool = False,
    weekly: bool = True,
    window_check: bool = True,
    subwave_depth: int | None = None,
    model: Path | None = None,
    model_registry: Path | None = None,
    retries: int = 1,
    workers: int = 1,
    retry_delay: float = 0.5,
    refresh: bool = False,
):
    run_watchlist(**locals())


@app.command("settle", help="用行情快照核对已发行预案。", rich_help_panel=RESEARCH_COMMANDS)
def settle_command(
    reports: Path,
    cache_root: Path | None = None,
    snapshot: str | None = None,
    output: Path | None = None,
    config: Path | None = None,
    json_output: bool = typer.Option(False, "--json"),
):
    run_settle(**locals())


@app.command("support-matrix", help="查看研究与模型支持状态。", rich_help_panel=RESEARCH_COMMANDS)
def support_matrix_command(
    model_summary: Path | None = None,
    model_registry: Path | None = None,
    brief_report: Path | None = None,
    test_receipts: Path | None = None,
    us23h_seal: Path | None = None,
    us23h_audit: Path | None = None,
    us23h_offline_ledger: Path | None = None,
    us23h_test_root: Path | None = None,
    us23h_wheel: Path | None = None,
    us23h_install_receipt: Path | None = None,
    us23h_shadow_result: Path | None = None,
    us23h_shadow_seal: Path | None = None,
    us23h_recognition_result: Path | None = None,
    us23h_historical_result: Path | None = None,
    at: str | None = None,
    output: Path | None = None,
    json_output: bool = typer.Option(False, "--json"),
):
    run_support_matrix(**locals())


@app.command("history", help="查询最近判断和预案变化。", rich_help_panel=DAILY_COMMANDS)
def history_command(
    symbol: str | None = typer.Argument(None, help="临时指定标的。省略时查看默认指数。"),
    as_of: str | None = typer.Option(None, help="只查看此日期及以前的行情判断。"),
    mode: str | None = typer.Option(None, help="按 live 或 frozen 筛选。"),
    timeframe: str | None = typer.Option(None, help="只查看指定周期。"),
    session: Annotated[
        USHistorySessionMode | None, typer.Option(help="选择美股行情时段口径。")
    ] = None,
    config: Annotated[Path | None, typer.Option(help="使用指定配置文件。")] = None,
    acknowledge: str | None = typer.Option(None, help="把指定变化记录标记为已查看。"),
    json_output: bool = typer.Option(False, "--json", help="输出 JSON，含各条报告的完整路径。"),
):
    run_history(**locals())


@app.command("demo", help="用合成行情体验分析。", rich_help_panel=ANALYSIS_COMMANDS)
def demo_command(
    symbol: str = "AAPL",
    bearish: bool = False,
    output_dir: Path = Path("reports/demo"),
    renderer: str = "plotly",
    format: str = "html,md",
    json_output: bool = typer.Option(False, "--json"),
    config: Path | None = None,
    timeframe: str | None = None,
):
    run_demo(**locals())


@app.command("doctor", help="检查本地依赖和配置。", rich_help_panel=ANALYSIS_COMMANDS)
def doctor_command(
    market: str | None = typer.Option(None, help="指定 CN 或 US。默认检查已设指数所属市场。"),
    config: Annotated[Path | None, typer.Option(help="使用指定配置文件。")] = None,
):
    run_doctor(market, config=config)


@app.command("replay", help="用已保存的行情逐步回放。", rich_help_panel=RESEARCH_COMMANDS)
def replay_command(
    snapshot: str,
    start: str | None = None,
    end: str | None = None,
    step: int = 1,
    output: Path = Path("reports/replay.jsonl"),
    config: Path | None = None,
    allow_gaps: bool = False,
):
    run_replay(**locals())


@data_app.command("fetch")
def fetch_command(
    symbol: str,
    start: str | None = None,
    end: str | None = None,
    as_of: str | None = None,
    feed: str | None = None,
    session: USSessionMode | None = None,
    config: Path | None = None,
    refresh: bool = False,
    long_term: bool = False,
    large_degree: bool = False,
    timeframe: str | None = None,
):
    run_fetch(**locals())


@data_app.command("inspect")
def inspect_command(snapshot: str, config: Path | None = None):
    run_inspect(**locals())


@data_app.command("import-us-history", help="校验本地美股历史清单并生成只读分析快照。")
@guarded
def import_us_history_command(
    manifest: Path, timeframe: str | None = None, config: Path | None = None
):
    settings = load_settings(daily_config_path(config))
    result = import_us_history(
        manifest,
        SnapshotStore(settings.cache.directory),
        timeframe=normalize_timeframe(timeframe) if timeframe else None,
    )
    print(
        canonical_json(
            {
                "mode": "FROZEN_DATA_REPLAY",
                "snapshot_id": result.snapshot_id,
                "symbol": result.instrument.canonical_symbol,
                "feed": result.provenance.feed,
                "session_profile": result.provenance.session_profile,
                "timeframe": result.timeframe,
                "as_of": result.as_of,
                "bars": len(result.bars),
                "history_origin": result.provenance.us_history,
            }
        )
    )


@data_app.command("fetch-us-close", help="归档美股上市市场的正式收盘或更正回执。")
def fetch_us_close_command(
    symbol: str,
    day: str,
    start_at: str | None = None,
    end_at: str | None = None,
    config: Path | None = None,
):
    run_fetch_us_close(**locals())


@data_app.command("capture-us-status", help="限时接收并归档单只美股的 SIP 停复牌状态。")
def capture_us_status_command(
    symbol: str, seconds: int = 30, feed: USStatusFeed = "sip", config: Path | None = None
):
    run_capture_us_status(**locals())


@data_app.command("capture-us-book", help="采集并归档单只美股的 SIP 最优买卖报价原文及实收时钟。")
def capture_us_book_command(
    symbol: str,
    ledger: Path | None = None,
    samples: int = 1,
    every_seconds: float = 1.0,
    config: Path | None = None,
):
    run_capture_us_book(**locals())


if __name__ == "__main__":
    app()
