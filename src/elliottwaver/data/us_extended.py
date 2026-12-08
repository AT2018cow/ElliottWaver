"""Acquire bounded, restartable windows of the selected U.S. exchange-hours series."""

import json
from datetime import date, datetime, timedelta
from itertools import chain
from pathlib import Path
from uuid import uuid4

from elliottwaver.config import Settings
from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION, AlpacaProvider
from elliottwaver.data.calendar import (
    Session,
    TradingCalendar,
    anchor_session_date,
    load_calendar,
    session_date_at,
)
from elliottwaver.data.periods import (
    NoCompletePeriods,
    as_weekly,
    expected_starts,
    intraday_windows,
    resample_bundle,
    resample_empty_minutes,
    target_session,
)
from elliottwaver.data.quality import stale_intraday_error
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.source_cache import (
    SourceBlock,
    SourceBlockStore,
    compatible_provider_basis,
    matching_provider_basis,
)
from elliottwaver.data.us_equity_calendar import ARCA_23H_FIRST_SESSION
from elliottwaver.data.us_market_evidence import USMarketEvidenceStore
from elliottwaver.data.us_market_status import USStatusStore, halt_minute_coverage
from elliottwaver.data.us_session_access import USSessionQualification, account_evidence_root
from elliottwaver.errors import DataError, InputError, SourceError
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Instrument,
    MarketDataBundle,
    USHaltInterval,
    USMinuteCoverage,
    USSIPClock,
)
from elliottwaver.timeframes import minutes
from elliottwaver.util import atomic_write, canonical_json, digest

DEFAULT_INTRADAY_DAYS = 35
CHUNK_SESSIONS = 4


class _AdjustedBasisChanged(DataError):
    """An existing and a refetched price bridge disagree on the adjustment factor."""


def _generation(path: Path, default: str) -> tuple[str, str | None]:
    try:
        row = json.loads(path.read_text())
    except FileNotFoundError:
        return default, None
    except (ValueError, OSError) as exc:
        raise DataError("Unreadable 23-hour source generation index") from exc
    if not isinstance(row, dict) or set(row) != {"active", "pending"}:
        raise DataError("Invalid 23-hour source generation index")
    active, pending = row["active"], row["pending"]
    if active is None or any(
        not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key)
        for key in (active, pending)
        if key is not None
    ):
        raise DataError("Invalid 23-hour source generation identity")
    return active, pending


def _covers_session(
    block: SourceBlock | None,
    session: Session,
    end_at: datetime,
    *,
    require_all: bool,
    us_halts: tuple[USHaltInterval, ...],
    delay: timedelta,
) -> bool:
    if block is None:
        return False
    windows = [slot for slot in intraday_windows(session, 1) if slot[1] <= end_at]
    ids = {halt.evidence_id for halt in us_halts}
    halted = halt_minute_coverage(
        {opened: (session.date, closed) for opened, closed in windows},
        {bar.start_at for bar in block.bars},
        us_halts,
        delay,
    )
    known = {
        (row.start_at, row.end_at)
        for row in chain(
            block.bars,
            (row for row in block.no_trade_intervals if set(row.halt_evidence_ids) <= ids),
            halted,
        )
    }
    return bool(windows) and (set(windows) <= known if require_all else windows[-1] in known)


def _acquire_window(
    instrument: Instrument,
    source: SourceBlockStore,
    key: str,
    calendar: TradingCalendar,
    interval: tuple[Session, ...],
    first: date,
    last: date,
    cutoff: datetime,
    client,
    *,
    clock: USSIPClock,
    renew_proofs: bool,
    knowledge_cutoff: datetime,
) -> set[tuple[date, date]]:
    blocks = source.latest_blocks(key, start=first, end=last)
    if configure_status := getattr(client, "with_status_evidence", None):
        client = configure_status(
            USStatusStore(
                account_evidence_root(source.root, getattr(client, "account_binding", None))
            ),
            knowledge_cutoff,
        )
    fetch_minutes = getattr(client, "fetch_extended_minutes", None)
    prior = (
        tuple(row for block in blocks.values() for row in block.no_trade_intervals)
        if not renew_proofs
        else ()
    )
    try:
        updated = (
            fetch_minutes(
                instrument,
                first,
                last,
                cutoff,
                prior_empty=prior,
                # Archive a valid prefix even if a terminal bar is still due.
                # Assembly below still refuses to issue an incomplete target.
                require_terminal=False,
            )
            if fetch_minutes is not None
            else client.fetch(instrument, first, last, cutoff, timeframe="1m")
        )
        priced = updated if isinstance(updated, MarketDataBundle) else None
        if (
            updated.instrument.canonical_symbol != instrument.canonical_symbol
            or (
                instrument.identity_verified
                and instrument.instrument_id != updated.instrument.instrument_id
            )
            or updated.instrument.us_equity_calendar != instrument.us_equity_calendar
            or updated.provenance.feed != "sip"
            or updated.provenance.parser_version != EXTENDED_MINUTE_PARSER_VERSION
            or updated.provenance.adjustment != "provider_all"
            or updated.provenance.alpaca_account_binding != getattr(client, "account_binding", None)
            or (
                updated.provenance.us_sip_clock != clock
                and (updated.provenance.us_sip_clock is not None or clock.access == "REALTIME_SIP")
            )
            or updated.timeframe != "1m"
            or updated.as_of != cutoff
            or any(
                not first <= row.session_date <= last
                for row in chain(
                    priced.bars if priced is not None else (), updated.no_trade_intervals
                )
            )
        ):
            raise DataError("US_23H_SOURCE_MISMATCH: provider did not return the selected series")
        own = {s.date for s in interval}
        for day, block in blocks.items():
            if not any(bar.usable_at <= cutoff for bar in block.bars):
                continue
            if priced is None:
                raise DataError(
                    f"PRICE_BASIS_UNVERIFIED: empty response conflicts with prices at {day}"
                )
            checked = matching_provider_basis(block, priced)
            if checked is False:
                raise _AdjustedBasisChanged(
                    f"PRICE_BASIS_CHANGED: Alpaca adjustment changed at {day}"
                )
            if checked is None and day not in own:
                raise DataError(f"PRICE_BASIS_UNVERIFIED: no price overlap at {day}")
        if priced is not None and not compatible_provider_basis(blocks, priced, first, last):
            raise DataError("PRICE_BASIS_UNVERIFIED: 23-hour raw/adjusted history conflicts")
        source.store_bundle(
            key,
            updated,
            sessions=tuple(s.date for s in interval),
            source_timeframe="1m",
            session_profile=updated.provenance.session_profile,
            parser_version=EXTENDED_MINUTE_PARSER_VERSION,
            calendar_version=calendar.version,
        )
        days = sorted({row.session_date for row in priced.bars}) if priced is not None else []
        seams = {(a, b) for a, b in zip(days, days[1:], strict=False) if a in own or b in own}
        source.record_basis_seams(key, seams)
        return seams
    except (SourceError, DataError) as exc:
        source.record_failure(key, tuple(s.date for s in interval), str(exc))
        raise


def _fetch_windows(
    request: AnalysisRequest,
    instrument: Instrument,
    source: SourceBlockStore,
    key: str,
    calendar: TradingCalendar,
    sessions: tuple[Session, ...],
    final: datetime,
    provider,
    *,
    clock: USSIPClock,
    refresh: bool,
) -> MarketDataBundle:
    buffer = clock.nominal_delay_minutes
    delay = timedelta(minutes=buffer)
    requested_period = "1d" if request.timeframe == "1w" else request.timeframe
    bars, raw, no_trades = [], [], []
    template = None
    incomplete = False
    priced_history: list[date] = []
    verified_seams = source.basis_seams(key, sessions[0].date, sessions[-1].date)
    evidence_root = account_evidence_root(source.root, getattr(provider, "account_binding", None))
    status_store = USStatusStore(evidence_root)

    def status_for(session: Session) -> tuple[USHaltInterval, ...]:
        current = source.instrument_for(key) if status_store.path.is_file() else None
        if current is None:
            return ()
        return status_store.intervals(
            current, session.open_at, request.as_of, observed_by=request.knowledge_cutoff
        )

    for offset in range(0, len(sessions), CHUNK_SESSIONS):
        interval = sessions[offset : offset + CHUNK_SESSIONS]
        first, last = interval[0].date, interval[-1].date
        at_tail = last == sessions[-1].date
        close = final if at_tail else interval[-1].close_at
        blocks = source.latest_blocks(key, start=first, end=last)
        us_halts = status_for(interval[0])
        priced = [s.date for s in interval if s.date in blocks and blocks[s.date].bars]
        bridge_days = priced_history[-1:] + priced
        missing_seam = any(
            (a, b) not in verified_seams for a, b in zip(bridge_days, bridge_days[1:], strict=False)
        )
        if (
            (refresh and at_tail)
            or missing_seam
            or not all(
                _covers_session(
                    blocks.get(s.date),
                    s,
                    close if s.date == last else s.close_at,
                    require_all=requested_period == "1d",
                    us_halts=us_halts,
                    delay=delay,
                )
                for s in interval
            )
        ):
            earliest_bridge = sessions[max(0, offset - CHUNK_SESSIONS)].date
            left = sessions[max(0, offset - 1)].date
            if priced_history and earliest_bridge <= priced_history[-1] < left:
                left = priced_history[-1]
            after = offset + len(interval)
            right = last
            if after < len(sessions):
                following = sessions[after].date
                if source.latest_blocks(key, start=following, end=following):
                    right = following
            boundary = close if right == last else calendar.session(right).close_at
            verified_seams |= _acquire_window(
                instrument,
                source,
                key,
                calendar,
                interval,
                left,
                right,
                boundary + delay,
                provider,
                clock=clock,
                renew_proofs=refresh,
                knowledge_cutoff=request.knowledge_cutoff,
            )
            us_halts = status_for(interval[0])
        bounded = TradingCalendar(interval, calendar.version, calendar.verified_through)
        native = source.assemble(
            key,
            instrument=instrument,
            calendar=bounded,
            timeframe="1m",
            source_timeframe="1m",
            as_of=close + delay,
            start=first,
            end=last,
            buffer_minutes=buffer,
            require_terminal=at_tail,
            us_halts=us_halts,
            snapshot_as_of=request.as_of if us_halts else None,
            allow_minute_coverage=True,
        )
        if native is None:
            if at_tail:
                raise stale_intraday_error(instrument, None)
            incomplete = True
            continue
        if isinstance(native, USMinuteCoverage):
            no_trades.extend(resample_empty_minutes(native, bounded, requested_period, buffer))
            continue
        priced_history.extend(sorted({row.session_date for row in native.bars}))
        part = native
        try:
            if requested_period != "1m":
                part = resample_bundle(
                    native, requested_period, buffer_minutes=buffer, calendar=bounded
                )
        except NoCompletePeriods as exc:
            if at_tail and not exc.no_trades:
                raise
            no_trades.extend(exc.no_trades)
            continue
        bars.extend(part.bars)
        raw.extend(part.raw_bars)
        no_trades.extend(part.no_trade_intervals)
        template = part
    if any(
        pair not in verified_seams for pair in zip(priced_history, priced_history[1:], strict=False)
    ):
        raise DataError("PRICE_BASIS_UNVERIFIED: no verified bridge across a historical price gap")
    start, end = sessions[0].date, sessions[-1].date
    expected = (
        expected_starts(
            calendar,
            instrument,
            final + delay,
            requested_period,
            buffer_minutes=buffer,
            through=end,
            since=start,
        )
        if minutes(requested_period)
        else ()
    )
    if max((row.end_at for row in chain(bars, no_trades)), default=None) != final:
        raise DataError("US_23H_INCOMPLETE_BAR: latest target bar lacks complete minute coverage")
    if template is None:
        if len(no_trades) == (len(expected) if expected else len(sessions)):
            raise DataError("US_23H_NO_PRICE_BARS: 已归档无合格成交证明，没有可供数浪的 K 线。")
        raise DataError("US_23H_INCOMPLETE_BAR: no fully priced target bar and coverage has gaps")
    warning = "US_23H_HISTORICAL_COVERAGE_INCOMPLETE"
    if not incomplete and expected:
        incomplete = len(expected) != len(bars) + len(no_trades)
    elif not incomplete:
        incomplete = len(sessions) != len(bars) + len(no_trades)
    lineage = [key, requested_period, start, end]
    price_digest = digest([[row.bar_id for row in raw], [row.bar_id for row in bars]])
    latest_receipt = max(row.observed_at for row in chain(raw, bars, no_trades))
    provenance = template.provenance.model_copy(
        update={
            "price_coordinate_id": digest([lineage, price_digest]),
            "factor_hash": price_digest,
            "provider_adjustment_generation": key,
            "fetched_at": latest_receipt,
            "calendar_version": calendar.version,
            "nominal_session_delay_minutes": buffer,
            "us_sip_clock": clock,
            "requested_start": start,
            "requested_end": end,
            "coverage_start": bars[0].session_date,
            "coverage_end": bars[-1].session_date,
            "coverage_reason": warning if incomplete else "US_23H_SESSION_CHUNKS",
            "warnings": (
                "交易所时段仅用于划定 SIP 汇总行情的时间范围。",
                *((warning,) if incomplete else ()),
            ),
        }
    )
    combined = MarketDataBundle(
        instrument=template.instrument,
        as_of=request.as_of,
        timeframe=requested_period,
        bars=tuple(bars),
        raw_bars=tuple(raw),
        no_trade_intervals=tuple(no_trades),
        us_official_closes=USMarketEvidenceStore(evidence_root).closes(
            template.instrument, start, end, request.as_of
        ),
        us_halts=status_store.intervals(
            template.instrument,
            sessions[0].open_at,
            request.as_of,
            observed_by=request.knowledge_cutoff,
        ),
        expected_bar_starts=expected,
        provenance=provenance,
        sessions=calendar.dates,
    )
    if request.timeframe != "1w":
        return combined
    weekly = as_weekly(combined)
    if weekly.bars[-1].end_at != final:
        raise DataError("US_23H_INCOMPLETE_BAR: latest week lacks complete session coverage")
    return weekly


def fetch_extended_equity(
    request: AnalysisRequest,
    settings: Settings,
    instrument: Instrument,
    *,
    refresh: bool = False,
    provider=None,
    qualification: USSessionQualification | None = None,
    sealed_capture: tuple[USSIPClock, str] | None = None,
) -> MarketDataBundle:
    """Use one native minute series for all periods and keep the regular cache separate."""
    if sealed_capture is not None and (
        qualification or request.mode != "LIVE" or request.start is None
    ):
        raise InputError(
            "sealed SIP capture requires a live request bounded by its registered week"
        )
    end = request.end or session_date_at(instrument, request.as_of)
    history = (
        DEFAULT_INTRADAY_DAYS
        if minutes(request.timeframe)
        else 366 * settings.analysis.history_years
    )
    start = end - timedelta(days=history)
    anchor = anchor_session_date(request, instrument)
    for day in (request.start, anchor):
        if day is not None:
            start = min(start, day - timedelta(days=settings.analysis.warmup_bars * 2))
    if sealed_capture is not None:
        start = request.start
    start = max(start, ARCA_23H_FIRST_SESSION)
    calendar = load_calendar(instrument, start, end)
    clock = (
        sealed_capture[0]
        if sealed_capture
        else (qualification.clock if qualification else settings.data.sip_clock())
    )
    assert clock is not None
    buffer = clock.nominal_delay_minutes
    delay = timedelta(minutes=buffer)
    cutoff = request.as_of
    if request.bar_end_at is not None:
        cutoff = min(cutoff, request.bar_end_at + delay)
    target = target_session(calendar, instrument, cutoff, request.timeframe, end, buffer)
    if request.start is not None and request.start > target:
        raise InputError("Analysis start follows the latest available 23-hour session")
    sessions = tuple(row for row in calendar.sessions if start <= row.date <= target)
    if not sessions:
        raise DataError("US_23H_AWAITING_BAR: no eligible session in the requested range")
    duration = minutes(request.timeframe)
    final = (
        next(
            end_at
            for _, end_at in reversed(tuple(intraday_windows(sessions[-1], duration)))
            if end_at + delay <= cutoff
        )
        if duration
        else sessions[-1].close_at
    )
    provider = provider or AlpacaProvider(settings.data, feed="sip")
    binding = getattr(provider, "account_binding", None)
    if sealed_capture is not None or clock.access == "REALTIME_SIP":
        proof_account = (
            sealed_capture[1]
            if sealed_capture
            else (qualification.account_binding if qualification else None)
        )
        if (
            not proof_account
            or proof_account != binding
            or not instrument.identity_verified
            or (
                qualification is not None
                and (
                    qualification.instrument_id != instrument.instrument_id
                    or qualification.symbol != instrument.canonical_symbol
                )
            )
            or not (configure_clock := getattr(provider, "with_extended_clock", None))
        ):
            raise DataError("US_23H_SERIES_PAUSED: the selected real-time SIP scope is unverified")
        provider = configure_clock(clock, proof_account=proof_account)
    if instrument.identity_verified:
        # A qualified ticker must still resolve to the same listing before using cached prices.
        verified = provider.verify_instrument(instrument)
        if verified.instrument_id != instrument.instrument_id:
            raise DataError("US_23H_SERIES_PAUSED: 当前资产 ID 与全时段资格不符")
    source_key = digest(
        [
            "us-exchange-hours-source-v2",
            instrument.canonical_symbol,
            instrument.us_equity_calendar,
            EXTENDED_MINUTE_PARSER_VERSION,
            "sip",
            "1m",
            "provider_all",
            buffer,
            *([clock.version, clock.access] if clock.access == "REALTIME_SIP" else []),
            *([binding] if binding is not None else []),
        ]
    )
    source = SourceBlockStore(settings.cache.directory)
    state = source.root / f"source-generation-{source_key}.json"
    with source.lock(source_key):
        active, pending = _generation(state, source_key)
        key = pending or active
        try:
            result = _fetch_windows(
                request,
                instrument,
                source,
                key,
                calendar,
                sessions,
                final,
                provider,
                clock=clock,
                refresh=refresh,
            )
        except _AdjustedBasisChanged:
            # Preserve the previous readable generation while the new coordinate is backfilled.
            pending = digest([source_key, uuid4().hex])
            atomic_write(state, canonical_json({"active": active, "pending": pending}))
            result = _fetch_windows(
                request,
                instrument,
                source,
                pending,
                calendar,
                sessions,
                final,
                provider,
                clock=clock,
                refresh=False,
            )
        SnapshotStore(settings.cache.directory).save(result)
        if pending is not None:
            atomic_write(state, canonical_json({"active": pending, "pending": None}))
    return result
