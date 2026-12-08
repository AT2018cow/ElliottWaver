"""Alpaca Market Data v2 REST adapter with complete, bounded pagination."""

from copy import copy
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from elliottwaver.config import DataConfig, alpaca_asset_endpoint, alpaca_credentials
from elliottwaver.data.calendar import bar_window, latest_analyzable, load_calendar
from elliottwaver.data.http import HTTPClient
from elliottwaver.data.periods import (
    aggregate_intraday,
    expected_starts,
    intraday_windows,
    target_session,
)
from elliottwaver.data.quality import normalize_bars, stale_intraday_error
from elliottwaver.data.router import canonical_us_symbol
from elliottwaver.data.us_market_evidence import listing_sip, sip_close_print
from elliottwaver.data.us_market_status import USStatusStore, halt_minute_coverage
from elliottwaver.data.us_session_access import alpaca_account_binding
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import (
    Bar,
    Instrument,
    MarketDataBundle,
    NoTradeInterval,
    Provenance,
    USMinuteCoverage,
    USOfficialClose,
    USSIPClock,
)
from elliottwaver.util import digest

INTRADAY_PARSER_VERSION = "alpaca-rest-v2-intraday-receipts"
EXTENDED_MINUTE_PARSER_VERSION = "alpaca-rest-v2-23h-minute-v1"
MAX_GAP_TRADE_QUERIES = 24
# Alpaca Market Data FAQ, minute rows that update neither open/close nor high/low.
_PRICE_EXCLUDED_COMMON = frozenset(
    {"C", "H", "I", "M", "N", "P", "Q", "R", "U", "V", "Z", "4", "7", "9"}
)
_PRICE_EXCLUDED_TAPE = {"A": {"B"}, "B": {"B"}, "C": {"G", "W"}}


def _excluded_from_minute_prices(row: dict) -> bool:
    tape = row.get("z")
    codes = row.get("c")
    return (
        isinstance(tape, str)
        and tape in _PRICE_EXCLUDED_TAPE
        and isinstance(codes, list)
        and all(isinstance(code, str) for code in codes)
        and bool((_PRICE_EXCLUDED_COMMON | _PRICE_EXCLUDED_TAPE[tape]).intersection(codes))
    )


class AlpacaProvider:
    def __init__(self, config: DataConfig, *, feed: str = "sip", http=None):
        if feed not in {"sip", "iex"}:
            raise ValueError("feed must be explicitly sip or iex")
        self.config, self.feed = config, feed
        self.account_binding: str | None = None
        if http is None:
            key, secret = alpaca_credentials()
            self.account_binding = alpaca_account_binding(key, secret)
            http = HTTPClient(
                config,
                {
                    "APCA-API-KEY-ID": key.get_secret_value(),
                    "APCA-API-SECRET-KEY": secret.get_secret_value(),
                },
            )
        self.http = http
        self._status_store: USStatusStore | None = None
        self._status_cutoff: datetime | None = None
        self._extended_clock = config.sip_clock()
        assert self._extended_clock is not None

    def with_extended_clock(
        self, clock: USSIPClock, *, proof_account: str | None
    ) -> "AlpacaProvider":
        if clock.access == "REALTIME_SIP" and (
            not proof_account or self.account_binding != proof_account
        ):
            raise DataError(
                "US_23H_SERIES_PAUSED: SIP clock authorization belongs to another account"
            )
        adapted = copy(self)
        adapted._extended_clock = clock
        return adapted

    def with_status_evidence(self, store: USStatusStore, knowledge_cutoff: datetime):
        """Use the caller's evidence clock without retiming captured status updates."""
        adapted = copy(self)
        adapted._status_store = store
        adapted._status_cutoff = knowledge_cutoff
        return adapted

    def _pages(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        adjustment: str,
        asof: date,
        timeframe="1Day",
        *,
        arrivals: list[datetime] | None = None,
    ):
        params = {
            "symbols": symbol,
            "timeframe": timeframe,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "adjustment": adjustment,
            "feed": self.feed,
            "asof": asof.isoformat(),
            "sort": "asc",
            "limit": 10000,
        }
        rows = []
        tokens = set()
        for _ in range(1000):
            try:
                payload = self.http.get_json("https://data.alpaca.markets/v2/stocks/bars", params)
            except StopIteration as exc:
                raise SourceError("Alpaca pagination ended before the final page") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("bars"), dict):
                raise SourceError("Malformed Alpaca bars response")
            page = payload["bars"].get(symbol, [])
            if not isinstance(page, list):
                raise SourceError("Malformed Alpaca symbol page")
            rows.extend(page)
            if arrivals is not None:
                arrivals.extend([datetime.now(UTC)] * len(page))
            token = payload.get("next_page_token")
            if token is None or token == "":
                return rows
            if not isinstance(token, str):
                raise SourceError("Malformed Alpaca page token")
            if token in tokens:
                raise SourceError("Repeated Alpaca page token; refusing an incomplete response")
            tokens.add(token)
            params = {**params, "page_token": token}
        raise SourceError("Alpaca pagination exceeded its safety limit")

    def verify_instrument(self, instrument: Instrument) -> Instrument:
        asset = self.http.get_json(
            f"{alpaca_asset_endpoint()}/v2/assets/{instrument.provider_symbol}"
        )
        asset_id = asset.get("id") if isinstance(asset, dict) else None
        if not isinstance(asset_id, str) or not asset_id or asset.get("class") != "us_equity":
            raise DataError("ASSET_IDENTITY_UNAVAILABLE: Alpaca did not verify a US equity")
        asset_symbol = canonical_us_symbol(asset.get("symbol"))
        if asset_symbol != instrument.provider_symbol:
            raise DataError(
                "ASSET_IDENTITY_MISMATCH: requested "
                f"{instrument.provider_symbol}, asset endpoint returned {asset.get('symbol')!r}"
            )
        return instrument.model_copy(
            update={
                "instrument_id": f"alpaca:{asset_id}",
                "exchange": asset.get("exchange") or "UNKNOWN",
                "name": asset.get("name") or "",
                "identity_verified": True,
                "provider_symbol": asset_symbol,
            }
        )

    def _trade_pages(
        self,
        instrument: Instrument,
        begin: datetime,
        end: datetime,
        target: date,
        *,
        max_pages: int = 1000,
    ):
        params = {
            "start": begin.isoformat(),
            "end": end.isoformat(),
            "feed": self.feed,
            "asof": target.isoformat(),
            "limit": 10000,
            "sort": "asc",
        }
        url = f"https://data.alpaca.markets/v2/stocks/{instrument.provider_symbol}/trades"
        tokens: set[str] = set()
        for _ in range(max_pages):
            page = self.http.get_json(url, params)
            received_at = datetime.now(UTC)
            if (
                not isinstance(page, dict)
                or page.get("symbol") != instrument.provider_symbol
                or not isinstance(page.get("trades"), list)
                or "next_page_token" not in page
            ):
                raise SourceError("Unverifiable Alpaca trade coverage response")
            yield page["trades"], received_at, digest([params, page])
            token = page["next_page_token"]
            if token is None or token == "":
                return
            if not isinstance(token, str) or token in tokens:
                raise SourceError("Unverifiable Alpaca trade pagination")
            tokens.add(token)
            params = {**params, "page_token": token}
        raise SourceError("Alpaca trade pagination exceeded its safety limit")

    def _trade_minutes(
        self, instrument: Instrument, begin: datetime, end: datetime, target: date
    ) -> tuple[set[datetime], dict[datetime, int], str]:
        minutes_with_trades: set[datetime] = set()
        excluded: dict[datetime, int] = {}
        receipts: list[str] = []
        for trades, _, receipt in self._trade_pages(instrument, begin, end, target):
            for row in trades:
                try:
                    at = datetime.fromisoformat(row["t"].replace("Z", "+00:00"))
                    if at.tzinfo is None or not begin <= at <= end:
                        raise ValueError("trade timestamp outside requested bounds")
                    if at < end:
                        minute = at.astimezone(UTC).replace(second=0, microsecond=0)
                        if _excluded_from_minute_prices(row):
                            excluded[minute] = excluded.get(minute, 0) + 1
                        else:
                            minutes_with_trades.add(minute)
                except (AttributeError, KeyError, TypeError, ValueError) as exc:
                    raise SourceError("Unverifiable Alpaca trade timestamp") from exc
            receipts.append(receipt)
        url = f"https://data.alpaca.markets/v2/stocks/{instrument.provider_symbol}/trades"
        return minutes_with_trades, excluded, digest(["alpaca-sip-minute-v1", url, receipts])

    def fetch_official_closes(
        self,
        instrument: Instrument,
        day: date,
        as_of: datetime,
        *,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> tuple[Instrument, tuple[USOfficialClose, ...]]:
        """Read a bounded close/correction slice, using actual per-page receipts."""
        if self.feed != "sip" or instrument.us_equity_calendar is None:
            raise DataError("US_OFFICIAL_CLOSE_REQUIRES_SIP_AND_EXCHANGE_SESSION")
        session = load_calendar(instrument, day, day).session(day)
        core_close = next(row.close_at for row in session.phases if row.phase == "REGULAR")
        delay = timedelta(minutes=self._extended_clock.nominal_delay_minutes)
        visible = min(as_of, datetime.now(UTC)) - delay
        begin = start_at or core_close
        end = end_at or min(core_close + timedelta(minutes=2), visible)
        if begin < core_close or end > session.close_at or end - begin > timedelta(minutes=15):
            raise DataError("US_OFFICIAL_CLOSE_INVALID_WINDOW: choose at most 15 post-core minutes")
        if not begin < end <= visible:
            raise DataError("US_OFFICIAL_CLOSE_NOT_DUE: the requested SIP window is not available")
        instrument = self.verify_instrument(instrument)
        listing_sip(instrument)
        prices = {}
        for trades, received, _ in self._trade_pages(instrument, begin, end, day, max_pages=30):
            for row in trades:
                try:
                    at = datetime.fromisoformat(row["t"].replace("Z", "+00:00"))
                    if at.tzinfo is None or not begin <= at <= end:
                        raise ValueError("trade timestamp outside requested close window")
                except (AttributeError, KeyError, ValueError, TypeError) as exc:
                    raise SourceError("Unverifiable Alpaca official-close query response") from exc
                if at == end:
                    continue
                if price := sip_close_print(instrument, day, core_close, row, received):
                    prices.setdefault(price.evidence_id, price)
        return instrument, tuple(
            sorted(prices.values(), key=lambda row: (row.source_at, row.evidence_id))
        )

    def _no_trade_intervals(self, instrument, grid, bars, delay, target, prior_empty=()):
        occupied = {bar.start_at for bar in bars}
        retained = {
            row.start_at: row
            for row in prior_empty
            if row.start_at not in occupied
            and grid.get(row.start_at) == (row.session_date, row.end_at)
            and row.available_at == row.end_at + delay
        }
        groups: list[list[datetime]] = []
        for opened, (day, _) in grid.items():
            if opened in occupied or opened in retained:
                continue
            if groups and grid[groups[-1][-1]] == (day, opened):
                groups[-1].append(opened)
            else:
                groups.append([opened])
        evidence = list(retained.values())
        unverified = len(groups) > MAX_GAP_TRADE_QUERIES
        # Verify the most recent gaps first, especially a sparse terminal minute.
        for group in reversed(groups[-MAX_GAP_TRADE_QUERIES:]):
            start, end = group[0], grid[group[-1]][1]
            try:
                traded, excluded, receipt = self._trade_minutes(instrument, start, end, target)
            except SourceError:
                unverified = True
                continue
            received = datetime.now(UTC)
            evidence.extend(
                NoTradeInterval(
                    start_at=opened,
                    end_at=grid[opened][1],
                    session_date=grid[opened][0],
                    available_at=grid[opened][1] + delay,
                    observed_at=received,
                    receipt_sha256=receipt,
                    excluded_prints=excluded.get(opened, 0),
                )
                for opened in group
                if opened not in traded and grid[opened][1] + delay <= received
            )
            unverified |= any(opened in traded for opened in group)
        return tuple(sorted(evidence, key=lambda row: row.start_at)), unverified

    def fetch_extended_minutes(
        self,
        instrument: Instrument,
        start: date,
        end: date,
        as_of: datetime,
        *,
        prior_empty: tuple[NoTradeInterval, ...] = (),
        require_terminal: bool = True,
    ) -> MarketDataBundle | USMinuteCoverage:
        if self.feed != "sip":
            raise DataError("US_23H_FEED_UNAVAILABLE: this adapter requires Alpaca SIP")
        calendar = load_calendar(instrument, start, end)
        delay = timedelta(minutes=self._extended_clock.nominal_delay_minutes)
        cutoff = min(as_of, datetime.now(UTC)) - delay
        grid = {
            opened: (session.date, closed)
            for session in calendar.sessions
            if start <= session.date <= end and session.open_at < cutoff
            for opened, closed in intraday_windows(session, 1)
            if closed <= cutoff
        }
        if not grid:
            raise DataError("US_23H_AWAITING_BAR: no completed minute is due in this window")
        instrument = self.verify_instrument(instrument)
        target, final_end = grid[next(reversed(grid))]
        begin = next(iter(grid))

        def fetch_side(adjustment):
            arrivals: list[datetime] = []
            rows = self._pages(
                instrument.provider_symbol,
                begin,
                final_end,
                adjustment,
                target,
                "1Min",
                arrivals=arrivals,
            )
            bars = []
            for row, received in zip(rows, arrivals, strict=True):
                try:
                    stamp = datetime.fromisoformat(row["t"].replace("Z", "+00:00"))
                    if stamp.tzinfo is None:
                        raise ValueError("timestamp has no timezone")
                    if stamp not in grid:
                        continue
                    day, closed = grid[stamp]
                    bars.append(
                        Bar(
                            start_at=stamp,
                            end_at=closed,
                            session_date=day,
                            observed_at=received,
                            available_at=closed + delay,
                            open=row["o"],
                            high=row["h"],
                            low=row["l"],
                            close=row["c"],
                            volume=row["v"],
                            source_revision=digest(row),
                        )
                    )
                except (AttributeError, KeyError, TypeError, ValueError) as exc:
                    raise SourceError("Malformed Alpaca extended minute record") from exc
            # Repeated identical rows within pagination keep the first actual receipt.
            return normalize_bars(sorted(bars, key=lambda bar: bar.observed_at, reverse=True))

        raw_bars = fetch_side("raw")
        bars = fetch_side("all")
        if [bar.start_at for bar in raw_bars] != [bar.start_at for bar in bars]:
            raise DataError("ALIGNMENT_ERROR: Alpaca 23h raw and adjusted minute grids differ")
        expected = tuple(grid)
        halts = (
            self._status_store.intervals(
                instrument,
                begin,
                as_of,
                observed_by=min(self._status_cutoff or as_of, datetime.now(UTC)),
            )
            if self._status_store is not None
            else ()
        )
        status_minutes = halt_minute_coverage(grid, {bar.start_at for bar in bars}, halts, delay)
        resolved_ids = {halt.evidence_id for halt in halts}
        reusable = tuple(row for row in prior_empty if set(row.halt_evidence_ids) <= resolved_ids)
        existing = {row.start_at for row in reusable}
        empty, gaps_unverified = self._no_trade_intervals(
            instrument,
            grid,
            bars,
            delay,
            target,
            (*reusable, *(row for row in status_minutes if row.start_at not in existing)),
        )
        empty_starts = {row.start_at for row in empty}
        if not bars and (require_terminal or not empty):
            raise stale_intraday_error(instrument, None)
        last_covered = max(({bars[-1].start_at} if bars else set()) | empty_starts)
        if require_terminal and last_covered != expected[-1]:
            raise stale_intraday_error(instrument, bars[-1])
        factor_hash = digest([bar.bar_id for bar in bars])
        identity = dict(
            instrument=instrument,
            as_of=as_of,
            sessions=calendar.dates,
            no_trade_intervals=empty,
            us_halts=halts,
            provenance=Provenance(
                provider="alpaca",
                feed=self.feed,
                adjustment="provider_all",
                price_coordinate_id=digest(
                    ["alpaca", self.feed, instrument.us_equity_calendar, target, factor_hash]
                ),
                basis_date=bars[-1].session_date if bars else empty[-1].session_date,
                session_profile=instrument.us_equity_calendar,
                calendar_version=calendar.version,
                parser_version=EXTENDED_MINUTE_PARSER_VERSION,
                source_timeframe="1m",
                aggregation="none",
                coverage_start=bars[0].session_date if bars else empty[0].session_date,
                coverage_end=bars[-1].session_date if bars else empty[-1].session_date,
                asset_id=instrument.instrument_id,
                alpaca_account_binding=self.account_binding,
                nominal_session_delay_minutes=self._extended_clock.nominal_delay_minutes,
                us_sip_clock=self._extended_clock,
                fetched_at=datetime.now(UTC),
                requested_start=start,
                requested_end=end,
                factor_hash=factor_hash,
                amount_currency="USD",
                warnings=("此行情使用交易日历的时段范围筛选，SIP 成交保留其汇总行情身份。",)
                + (("US_23H_NO_TRADE_UNVERIFIED",) if gaps_unverified else ()),
            ),
        )
        if not bars:
            return USMinuteCoverage(expected_bar_starts=expected, **identity)
        return MarketDataBundle(
            timeframe="1m",
            bars=bars,
            raw_bars=raw_bars,
            expected_bar_starts=tuple(at for at in expected if at <= last_covered),
            **identity,
        )

    def fetch(
        self, instrument: Instrument, start: date, end: date, as_of: datetime, timeframe="1d"
    ) -> MarketDataBundle:
        if instrument.us_equity_calendar is not None:
            if timeframe != "1m":
                raise DataError("US_23H_REQUIRES_MINUTES: fetch native 1m for aggregation")
            result = self.fetch_extended_minutes(instrument, start, end, as_of)
            if isinstance(result, USMinuteCoverage):
                raise stale_intraday_error(instrument, None)
            return result
        calendar = load_calendar(instrument, start, end)
        target = latest_analyzable(
            calendar, instrument, as_of, self.config.delayed_access_buffer_minutes, through=end
        )
        instrument = self.verify_instrument(instrument)
        zone = ZoneInfo(instrument.timezone)
        begin = datetime.combine(start, time.min, zone).astimezone(UTC)
        cutoff = min(
            datetime.combine(target + timedelta(days=1), time.min, zone).astimezone(UTC),
            datetime.now(UTC) - timedelta(minutes=self.config.delayed_access_buffer_minutes),
        )
        raw = self._pages(instrument.provider_symbol, begin, cutoff, "raw", target)
        adjusted = self._pages(instrument.provider_symbol, begin, cutoff, "all", target)
        observed = datetime.now(UTC)

        def convert(rows):
            bars = []
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("t"), str):
                    raise SourceError("Malformed Alpaca bar record")
                try:
                    stamp = datetime.fromisoformat(row["t"].replace("Z", "+00:00"))
                except ValueError as exc:
                    raise SourceError("Malformed Alpaca bar timestamp") from exc
                if stamp.tzinfo is None:
                    raise SourceError("Alpaca timestamp lacks a timezone")
                day = stamp.astimezone(zone).date()
                if not start <= day <= target:
                    continue
                if day not in calendar.dates:
                    raise DataError(f"Alpaca returned a bar outside the verified calendar: {day}")
                opened, closed, available = bar_window(
                    calendar.session(day), "US", self.config.delayed_access_buffer_minutes
                )
                if available > as_of:
                    continue
                try:
                    bar = Bar(
                        start_at=opened,
                        end_at=closed,
                        available_at=available,
                        session_date=day,
                        observed_at=observed,
                        open=row["o"],
                        high=row["h"],
                        low=row["l"],
                        close=row["c"],
                        volume=row["v"],
                        source_revision=digest(row),
                    )
                except (KeyError, ValueError) as exc:
                    raise SourceError(f"Malformed Alpaca bar at {row['t']}") from exc
                bars.append(bar)
            return normalize_bars(bars)

        raw_bars, bars = convert(raw), convert(adjusted)
        if [bar.start_at for bar in raw_bars] != [bar.start_at for bar in bars]:
            raise DataError("ALIGNMENT_ERROR: Alpaca raw and all bars do not align by timestamp")
        if not bars or bars[-1].session_date != target:
            raise DataError(f"STALE_DATA: Alpaca {self.feed} lacks the required {target} session")
        coordinate = digest(["alpaca", self.feed, "all", target, adjusted])
        daily, raw_daily = (), ()
        expected = ()
        profile = "provider_native_daily"
        if timeframe.endswith("m"):
            target = target_session(
                calendar,
                instrument,
                as_of,
                timeframe,
                end,
                self.config.delayed_access_buffer_minutes,
            )
            daily, raw_daily = bars, raw_bars
            minute_start = max(start, target - timedelta(days=126))
            native = "1Min" if timeframe == "1m" else "5Min"
            duration = 1 if timeframe == "1m" else 5
            begin = datetime.combine(minute_start, time.min, zone).astimezone(UTC)
            cutoff = min(as_of, datetime.now(UTC)) - timedelta(
                minutes=self.config.delayed_access_buffer_minutes
            )

            def convert_minutes(rows, received_at):
                result = []
                for row in rows:
                    opened = datetime.fromisoformat(row["t"].replace("Z", "+00:00"))
                    if opened.tzinfo is None:
                        raise SourceError("Alpaca timestamp lacks a timezone")
                    closed = opened + timedelta(minutes=duration)
                    day = opened.astimezone(zone).date()
                    if not minute_start <= day <= target or day not in calendar.dates:
                        continue
                    session = calendar.session(day)
                    available = closed + timedelta(
                        minutes=self.config.delayed_access_buffer_minutes
                    )
                    if opened < session.open_at or closed > session.close_at or available > as_of:
                        continue
                    result.append(
                        Bar(
                            start_at=opened,
                            end_at=closed,
                            available_at=available,
                            session_date=day,
                            observed_at=received_at,
                            open=row["o"],
                            high=row["h"],
                            low=row["l"],
                            close=row["c"],
                            volume=row["v"],
                            source_revision=digest(row),
                        )
                    )
                return normalize_bars(result)

            raw_rows = self._pages(instrument.provider_symbol, begin, cutoff, "raw", target, native)
            raw_received = datetime.now(UTC)
            adjusted_rows = self._pages(
                instrument.provider_symbol, begin, cutoff, "all", target, native
            )
            observed = datetime.now(UTC)
            raw_native = convert_minutes(raw_rows, raw_received)
            adjusted_native = convert_minutes(adjusted_rows, observed)
            raw_bars = aggregate_intraday(
                raw_native,
                calendar,
                instrument,
                timeframe,
                as_of,
                self.config.delayed_access_buffer_minutes,
            )
            bars = aggregate_intraday(
                adjusted_native,
                calendar,
                instrument,
                timeframe,
                as_of,
                self.config.delayed_access_buffer_minutes,
            )
            expected = expected_starts(
                calendar,
                instrument,
                as_of,
                timeframe,
                buffer_minutes=self.config.delayed_access_buffer_minutes,
                through=end,
                since=minute_start,
            )
            if not bars or not expected or bars[-1].start_at != expected[-1]:
                raise DataError("STALE_INTRADAY: Alpaca lacks the required final RTH bar")
            profile = "us_rth_open_aligned"
            coordinate = digest(
                ["alpaca", self.feed, "all", timeframe, target, [b.bar_id for b in bars]]
            )
        return MarketDataBundle(
            instrument=instrument,
            timeframe=timeframe,
            as_of=as_of,
            bars=bars,
            raw_bars=raw_bars,
            sessions=calendar.dates,
            daily_context=daily,
            raw_daily_context=raw_daily,
            expected_bar_starts=expected,
            provenance=Provenance(
                provider="alpaca",
                feed=self.feed,
                adjustment="provider_all",
                price_coordinate_id=coordinate,
                basis_date=target,
                parser_version=INTRADAY_PARSER_VERSION if timeframe.endswith("m") else "1",
                source_timeframe="1m"
                if timeframe == "1m"
                else "5m"
                if timeframe.endswith("m")
                else "1d",
                aggregation="none"
                if timeframe in {"1m", "1d"}
                else f"{'1m' if timeframe == '1m' else '5m'}->{timeframe}",
                coverage_start=bars[0].session_date if bars else None,
                coverage_end=bars[-1].session_date if bars else None,
                coverage_reason=(
                    "REQUESTED_START_BEFORE_PROVIDER_COVERAGE"
                    if bars and start < bars[0].session_date
                    else ""
                ),
                session_profile=profile,
                calendar_version=calendar.version,
                fetched_at=observed,
                requested_start=start,
                requested_end=end,
                factor_hash=digest(adjusted),
                amount_currency="USD",
                warnings=("历史复权采用本次下载版本，历史截断不构成PIT证明",)
                + (("IEX is a single-exchange feed",) if self.feed == "iex" else ()),
            ),
        )
