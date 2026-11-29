"""Price-basis checks for separately acquired native CN index daily snapshots."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.eastmoney_daily import FEED, MARKET_IDS, PARSER
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Bar, Instrument, MarketDataBundle

PRIMARY_FEED = "sina-index"
REPRESENTATIVES = ("000688.SH", "000698.SH")
PRICE_FIELDS = ("open", "high", "low", "close")
POLICY = "sina-eastmoney-index-daily-v1"
MIN_COMPARISON_SESSIONS = 10
CAPTURE_CALENDAR_LOOKBACK_DAYS = 40
DECIMALS = 2
MAX_PRICE_DELTA = Decimal("0.005")


@dataclass(frozen=True)
class MatchedDailyBasis:
    sessions: tuple[date, ...]
    max_delta: Decimal


def native_rows(
    bundle: MarketDataBundle,
    instrument: Instrument,
    *,
    feed: str,
    start: date,
    end: date,
    receipt_cutoff: datetime,
    buffer_minutes: int,
) -> dict[date, tuple[Bar, Bar]]:
    """Validate the complete registered interval using both prices and actual receipts."""
    prov = bundle.provenance
    if (
        instrument.market != "CN"
        or instrument.asset_type != "INDEX"
        or bundle.timeframe != "1d"
        or bundle.instrument.instrument_id != instrument.instrument_id
        or bundle.instrument.canonical_symbol != instrument.canonical_symbol
        or bundle.instrument.exchange != instrument.exchange
        or bundle.instrument.market != instrument.market
        or bundle.instrument.timezone != instrument.timezone
        or not bundle.instrument.identity_verified
        or prov.feed != feed
        or prov.provider != feed
        or prov.adjustment != "none"
        or prov.session_profile != "cn_exchange_session"
        or prov.source_timeframe != "1d"
        or prov.aggregation != "none"
        or prov.factor_hash
        or bundle.factors
        or prov.fetched_at > receipt_cutoff
        or bundle.as_of > receipt_cutoff
    ):
        raise DataError("INDEX_DAILY_BASIS_UNVERIFIED: incompatible source, identity, or cutoff")
    if feed == FEED and (
        prov.parser_version != PARSER
        or prov.asset_id
        != f"{MARKET_IDS.get(instrument.exchange)}.{instrument.canonical_symbol.partition('.')[0]}"
        or f"EASTMONEY_NATIVE_DECIMALS:{DECIMALS}" not in prov.warnings
    ):
        raise DataError(
            "INDEX_DAILY_BASIS_UNVERIFIED: unregistered candidate identity or precision"
        )
    calendar = load_calendar(instrument, start, end)
    expected = {
        session.date: bar_window(session, instrument.market, buffer_minutes)
        for session in calendar.sessions
        if start <= session.date <= end
    }
    listed_sessions = tuple(day for day in bundle.sessions if start <= day <= end)
    if not expected or listed_sessions != tuple(expected):
        raise DataError("INDEX_DAILY_BASIS_UNVERIFIED: incomplete exchange-calendar coverage")
    paired = {}
    for raw, analysis in zip(bundle.raw_bars, bundle.bars, strict=True):
        day = raw.session_date
        if not start <= day <= end:
            continue
        if day not in expected or day in paired or analysis.session_date != day:
            raise DataError("INDEX_DAILY_BASIS_UNVERIFIED: misaligned native session")
        for bar in (raw, analysis):
            if (
                (bar.start_at, bar.end_at, bar.available_at) != expected[day]
                or not bar.is_final
                or bar.range_source != "OHLC"
                or bar.usable_at > bundle.as_of
                or not bar.end_at <= bar.observed_at <= prov.fetched_at
            ):
                raise DataError("INDEX_DAILY_BASIS_UNVERIFIED: incomplete or unobserved OHLC")
        if any(getattr(raw, field) != getattr(analysis, field) for field in PRICE_FIELDS):
            raise DataError("INDEX_DAILY_BASIS_UNVERIFIED: native and analysis prices disagree")
        paired[day] = raw, analysis
    if tuple(paired) != tuple(expected):
        raise DataError("INDEX_DAILY_BASIS_UNVERIFIED: missing a required daily session")
    return paired


def compare_daily_basis(
    primary: MarketDataBundle,
    candidate: MarketDataBundle,
    instrument: Instrument,
    *,
    start: date,
    end: date,
    receipt_cutoff: datetime,
    buffer_minutes: int,
) -> MatchedDailyBasis:
    scope = dict(start=start, end=end, receipt_cutoff=receipt_cutoff, buffer_minutes=buffer_minutes)
    left = native_rows(primary, instrument, feed=PRIMARY_FEED, **scope)
    right = native_rows(candidate, instrument, feed=FEED, **scope)
    if len(left) < MIN_COMPARISON_SESSIONS:
        raise DataError("INDEX_DAILY_BASIS_UNVERIFIED: too few overlapping daily sessions")
    maximum = max(
        abs(Decimal(str(getattr(a, field))) - Decimal(str(getattr(b, field))))
        for day in left
        for a, b in zip(left[day], right[day], strict=True)
        for field in PRICE_FIELDS
    )
    if maximum > MAX_PRICE_DELTA:
        raise DataError(f"INDEX_DAILY_PRICE_CONFLICT: OHLC differs by {maximum} index points")
    return MatchedDailyBasis(tuple(left), maximum)
