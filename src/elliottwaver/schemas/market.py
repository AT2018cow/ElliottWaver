from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from elliottwaver.data.us_index_calendar import VIX_GTH, VIX_RTH
from elliottwaver.timeframes import Timeframe, minutes, normalize_timeframe
from elliottwaver.util import digest

Market = Literal["CN", "US", "CONTINUOUS"]
AssetType = Literal["EQUITY", "INDEX", "CONTINUOUS"]
USEquityCalendar = Literal["nyse-arca-23h-v1"]
USNativeIndexCalendar = Literal["cboe-vix-spot-v6"]
USSessionMode = Literal["regular", "exchange-23h", "native", "auto"]
USHistorySessionMode = Literal["regular", "exchange-23h", "native", "auto", "archive"]
USArchivePhase = Literal[
    "VENUE",
    "OVERNIGHT",
    "PRE_MARKET",
    "REGULAR",
    "POST_MARKET",
    "INDEX_GTH",
    "INDEX_RTH",
]
USStatusFeed = Literal["sip", "delayed_sip"]
USSIPAccess = Literal["DELAYED_SIP", "REALTIME_SIP"]
US_SIP_STATUS_ACTIONS = {
    "A": {"2": "HALT", "3": "RESUME"},
    "B": {"2": "HALT", "3": "RESUME"},
    "C": {"H": "HALT", "P": "HALT", "Q": "QUOTE_ONLY", "T": "RESUME"},
}
PriceRangeSource = Literal["OHLC", "CLOSE_ONLY", "COMPONENT_EXTREMA", "AGGREGATED_UNVERIFIED"]
WICK_UNVERIFIED = "UNVERIFIED_OHLC_RANGE"


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, allow_inf_nan=False, revalidate_instances="always"
    )


US_INDEX_SYMBOLS = {"SPX", "NDX", "DJI", "RUT", "VIX"}


def asset_type_for(market: str, canonical_symbol: str) -> AssetType:
    """Derive the asset class from the exchange code without changing snapshots."""
    if market == "CONTINUOUS":
        return "CONTINUOUS"
    if market == "US":
        return "INDEX" if canonical_symbol in US_INDEX_SYMBOLS else "EQUITY"
    if market != "CN":
        return "EQUITY"
    code, _, exchange = canonical_symbol.partition(".")
    if (
        (exchange == "SH" and code.startswith("000"))
        or (exchange == "SZ" and code.startswith("399"))
        or (exchange == "BJ" and code.startswith("899"))
    ):
        return "INDEX"
    return "EQUITY"


class PlannedHalt(Contract):
    start_at: AwareDatetime
    end_at: AwareDatetime

    @field_validator("start_at", "end_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def ordered(self):
        if self.end_at <= self.start_at:
            raise ValueError("planned halt end must follow its start")
        return self


class RecurringHalt(Contract):
    start_utc: time
    end_utc: time
    weekdays: tuple[Literal[0, 1, 2, 3, 4, 5, 6], ...] = Field(tuple(range(7)), min_length=1)
    effective_from: date | None = None
    effective_through: date | None = None

    @field_validator("start_utc", "end_utc")
    @classmethod
    def utc_clock(cls, value: time) -> time:
        if value.tzinfo is not None:
            raise ValueError("recurring halt clock times are already UTC")
        return value

    @field_validator("weekdays")
    @classmethod
    def ordered_weekdays(cls, value):
        return tuple(sorted(set(value)))

    @model_validator(mode="after")
    def valid_schedule(self):
        if self.start_utc == self.end_utc:
            raise ValueError("recurring halt start and end must differ")
        if (
            self.effective_from
            and self.effective_through
            and self.effective_from > self.effective_through
        ):
            raise ValueError("recurring halt effective dates are reversed")
        return self


class ContinuousCalendar(Contract):
    day_start_utc_hour: int = Field(0, ge=0, le=23)
    week_start: int = Field(0, ge=0, le=6)
    delay_seconds: int = Field(0, ge=0, le=3600)
    closed_dates: tuple[date, ...] = ()
    planned_halts: tuple[PlannedHalt, ...] = Field((), exclude_if=lambda value: not value)
    recurring_halts: tuple[RecurringHalt, ...] = Field((), exclude_if=lambda value: not value)

    @field_validator("closed_dates")
    @classmethod
    def ordered_closures(cls, value):
        return tuple(sorted(set(value)))

    @field_validator("planned_halts", "recurring_halts")
    @classmethod
    def ordered_halts(cls, value):
        return tuple(sorted(set(value), key=lambda rule: rule.model_dump_json()))


class USArchiveWindow(Contract):
    start_at: AwareDatetime
    end_at: AwareDatetime
    phase: USArchivePhase = "VENUE"

    @field_validator("start_at", "end_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def ordered(self):
        if self.start_at >= self.end_at:
            raise ValueError("archive window end must follow its start")
        return self


class USArchiveSession(Contract):
    day: date
    windows: tuple[USArchiveWindow, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def nonoverlapping(self):
        zone = ZoneInfo("America/New_York")
        if self.windows[-1].end_at.astimezone(zone).date() != self.day or any(
            a.end_at > b.start_at for a, b in zip(self.windows, self.windows[1:], strict=False)
        ):
            raise ValueError("archive windows must be ordered and end on their labelled trade date")
        if any(
            (self.day - row.start_at.astimezone(zone).date()).days not in (0, 1)
            or row.end_at.astimezone(zone).date() > self.day
            for row in self.windows
        ):
            raise ValueError("archive windows must belong to one New York trade date")
        return self


class USArchivedIndexDefinition(Contract):
    publisher_series_id: str = Field(pattern=r"^[A-Z0-9][A-Z0-9._-]{0,31}$")
    provider_symbol: str = Field(min_length=1, max_length=40)
    price_unit: Literal["INDEX_POINTS"] = "INDEX_POINTS"
    close_rule: Literal["LAST_COMPLETE_IN_WINDOW_MINUTE", "POINTS_ONLY"]
    calendar_evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class USArchiveCalendar(Contract):
    venue: str = Field(pattern=r"^[A-Z0-9][A-Z0-9._-]{0,31}$")
    regime: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
    kind: Literal["TRADE_VENUE", "INDEX_PUBLICATION"]
    first_day: date
    last_day: date
    sessions: tuple[USArchiveSession, ...] = Field(min_length=1)
    unverified_days: tuple[date, ...] = ()
    index_definition: USArchivedIndexDefinition | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def frozen_calendar(self):
        days = tuple(row.day for row in self.sessions)
        if (
            (self.index_definition is not None and self.kind != "INDEX_PUBLICATION")
            or days != tuple(sorted(set(days)))
            or self.unverified_days != tuple(sorted(set(self.unverified_days)))
            or set(days) & set(self.unverified_days)
            or any(
                not self.first_day <= day <= self.last_day for day in (*days, *self.unverified_days)
            )
            or any(
                a.windows[-1].end_at > b.windows[0].start_at
                for a, b in zip(self.sessions, self.sessions[1:], strict=False)
            )
        ):
            raise ValueError("archive calendar dates or windows overlap or exceed their coverage")
        return self

    @property
    def profile(self) -> str:
        return f"us-archive-v1:{self.kind}:{self.venue}:{self.regime}"


class Instrument(Contract):
    instrument_id: str
    input_symbol: str
    canonical_symbol: str
    provider_symbol: str
    market: Market
    exchange: str
    currency: str
    timezone: str
    name: str = ""
    tick_size: float = Field(0.01, gt=0)
    identity_verified: bool = False
    continuous_calendar: ContinuousCalendar | None = Field(
        None, exclude_if=lambda value: value is None
    )
    us_equity_calendar: USEquityCalendar | None = Field(
        None, exclude_if=lambda value: value is None
    )
    us_native_index_calendar: USNativeIndexCalendar | None = Field(
        None, exclude_if=lambda value: value is None
    )
    us_archive_calendar: USArchiveCalendar | None = Field(
        None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def calendar_scope(self):
        if (self.market == "CONTINUOUS") != (self.continuous_calendar is not None):
            raise ValueError("continuous instruments must declare their calendar")
        if self.market == "CONTINUOUS" and self.timezone != "UTC":
            raise ValueError("continuous instruments use UTC timestamps")
        if self.us_equity_calendar is not None and (
            self.market != "US"
            or self.asset_type != "EQUITY"
            or self.timezone != "America/New_York"
        ):
            raise ValueError("a US equity calendar requires a New York equity or ETF")
        if self.us_native_index_calendar and (
            self.market != "US"
            or self.canonical_symbol != "VIX"
            or self.provider_symbol != "^VIX"
            or self.timezone != "America/New_York"
        ):
            raise ValueError("the VIX spot calendar requires the native New York series")
        if (archive := self.us_archive_calendar) is not None and (
            self.market != "US"
            or not self.identity_verified
            or self.timezone != "America/New_York"
            or self.scoped_us_calendar is not None
            or (archive.kind == "INDEX_PUBLICATION") != (self.asset_type == "INDEX")
            or (
                archive.index_definition is not None
                and (
                    self.instrument_id
                    != f"US_INDEX_ARCHIVE:{archive.index_definition.publisher_series_id}"
                    or self.canonical_symbol != archive.index_definition.publisher_series_id
                    or self.provider_symbol != archive.index_definition.provider_symbol
                )
            )
        ):
            raise ValueError("an archive calendar belongs to a separate verified U.S. series")
        return self

    @property
    def scoped_us_calendar(self) -> USEquityCalendar | USNativeIndexCalendar | None:
        return self.us_equity_calendar or self.us_native_index_calendar

    @property
    def us_session_profile(self) -> str | None:
        archive = self.us_archive_calendar
        return archive.profile if archive is not None else self.scoped_us_calendar

    @property
    def asset_type(self) -> AssetType:
        if self.us_archive_calendar and self.us_archive_calendar.kind == "INDEX_PUBLICATION":
            return "INDEX"
        return asset_type_for(self.market, self.canonical_symbol)

    @property
    def week_start(self) -> int:
        return self.continuous_calendar.week_start if self.continuous_calendar else 0


class Bar(Contract):
    start_at: AwareDatetime
    end_at: AwareDatetime
    session_date: date
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float | None = Field(ge=0)
    amount: float | None = Field(None, ge=0)
    available_at: AwareDatetime | None = None
    observed_at: AwareDatetime
    is_final: bool = True
    source_revision: str = ""
    range_source: PriceRangeSource = Field("OHLC", exclude_if=lambda value: value == "OHLC")

    @field_validator("start_at", "end_at", "available_at", "observed_at")
    @classmethod
    def utc(cls, value: datetime | None):
        return value.astimezone(UTC) if value else None

    @model_validator(mode="after")
    def valid_bar(self):
        if self.end_at <= self.start_at:
            raise ValueError("bar end must follow start")
        if self.available_at and self.available_at < self.end_at:
            raise ValueError("bar availability cannot precede the end of its interval")
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError("inconsistent OHLC ordering")
        if self.range_source == "CLOSE_ONLY" and not self.low == self.high == self.close:
            raise ValueError("close-only bars cannot declare an observed interval range")
        return self

    @property
    def bar_id(self) -> str:
        return digest(self.model_dump(mode="json", exclude={"observed_at"}))[:24]

    @property
    def usable_at(self) -> datetime:
        return max(self.end_at, self.available_at or self.end_at)


def aggregate_range_source(bars: Sequence[Bar]) -> PriceRangeSource:
    """Time aggregation preserves real ranges only over observed child OHLC."""
    return "AGGREGATED_UNVERIFIED" if any(b.range_source != "OHLC" for b in bars) else "OHLC"


class FactorPoint(Contract):
    effective_date: date
    factor: float = Field(gt=0)
    known_at: AwareDatetime | None = None


class DailyFallbackAudit(Contract):
    """Evidence for the specific decision to use an independent daily snapshot."""

    policy: Literal["sina-eastmoney-index-daily-v1"]
    primary_feed: Literal["sina-index"] = "sina-index"
    selected_feed: Literal["eastmoney-index"] = "eastmoney-index"
    session: date
    primary_status: Literal["MISSING_SESSION", "RETRYABLE_SOURCE_FAILURE"]
    primary_started_at: AwareDatetime
    primary_finished_at: AwareDatetime
    primary_latest_session: date | None = None
    primary_received_at: AwareDatetime | None = None
    primary_partial_snapshot_id: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    candidate_snapshot_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidate_started_at: AwareDatetime
    candidate_received_at: AwareDatetime
    market_cutoff: AwareDatetime
    evidence_cutoff: AwareDatetime
    qualification_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    qualification_session: date
    reference_snapshot_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    comparison_start: date
    comparison_end: date
    max_price_difference: float = Field(ge=0, le=0.005)

    @model_validator(mode="after")
    def actual_order(self):
        if not (
            self.market_cutoff
            <= self.primary_started_at
            <= self.primary_finished_at
            <= self.candidate_started_at
            <= self.candidate_received_at
            <= self.evidence_cutoff
            and self.comparison_start <= self.comparison_end <= self.session
            and self.qualification_session <= self.session
        ):
            raise ValueError("fallback observations or comparison are out of order")
        if self.primary_status == "MISSING_SESSION":
            if self.primary_received_at is None or not (
                self.primary_started_at <= self.primary_received_at <= self.primary_finished_at
            ):
                raise ValueError("a missing daily bar needs a complete primary response receipt")
        elif any(
            v is not None
            for v in (
                self.primary_received_at,
                self.primary_latest_session,
                self.primary_partial_snapshot_id,
            )
        ):
            raise ValueError("a failed primary request cannot claim a partial receipt")
        return self


class USSIPClock(Contract):
    version: Literal["us-equity-sip-clock-v1"] = "us-equity-sip-clock-v1"
    access: USSIPAccess
    nominal_delay_minutes: int = Field(strict=True, ge=0, le=120)

    @model_validator(mode="after")
    def valid_access_delay(self):
        if (self.access == "DELAYED_SIP") != (self.nominal_delay_minutes >= 15):
            raise ValueError("SIP nominal delay does not match the source access tier")
        return self


class USHistoricalOrigin(Contract):
    series_id: str = Field(min_length=1, max_length=128)
    input_sha256: tuple[str, ...] = Field(min_length=1)
    receipt_cutoff: AwareDatetime | None = None
    revision_floor: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_digests(self):
        if self.revision_floor is not None and (
            self.receipt_cutoff is None or self.revision_floor > self.receipt_cutoff
        ):
            raise ValueError("historic revision clock must be within the registered receipts")
        if self.input_sha256 != tuple(sorted(set(self.input_sha256))) or any(
            len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value)
            for value in self.input_sha256
        ):
            raise ValueError("historic source requires distinct original checksums")
        return self

    def receipts_at(self, snapshot_at: datetime, market_at: datetime, received_by=None):
        if self.receipt_cutoff is None:
            return received_by
        bound = (
            self.receipt_cutoff if market_at == snapshot_at else min(self.receipt_cutoff, market_at)
        )
        return min(received_by, bound) if received_by is not None else bound


class USPhaseCoverage(Contract):
    phase: str
    slots: int = Field(ge=0)
    priced: int = Field(ge=0)
    no_eligible_price: int = Field(ge=0)
    halted: int = Field(ge=0)
    unknown: int = Field(ge=0)
    not_due: int = Field(ge=0)

    @model_validator(mode="after")
    def counted_grid(self):
        if (
            self.slots
            != self.priced + self.no_eligible_price + self.halted + self.unknown + self.not_due
        ):
            raise ValueError("coverage totals do not account for every slot")
        return self


class USCoverage(Contract):
    timeframe: Timeframe
    clock: Literal["NOMINAL", "RECORDED_RECEIPTS"]
    nominal_delay_minutes: int = Field(ge=0, le=120)
    last_price_end_at: AwareDatetime | None
    latest_evidence_at: AwareDatetime | None
    contiguous_start_at: AwareDatetime | None
    contiguous_end_at: AwareDatetime | None
    phases: tuple[USPhaseCoverage, ...]


class Provenance(Contract):
    provider: str
    feed: str
    adjustment: str
    price_coordinate_id: str
    basis_date: date
    session_profile: str
    calendar_version: str
    parser_version: str = "1"
    source_timeframe: str = ""
    aggregation: str = ""
    coverage_start: date | None = None
    coverage_end: date | None = None
    coverage_reason: str = ""
    asset_id: str = ""
    fetched_at: AwareDatetime
    requested_start: date
    requested_end: date
    factor_hash: str = ""
    volume_unit: str = "shares"
    amount_currency: str = ""
    volume_comparable: bool = True
    known_suspensions: tuple[date, ...] = ()
    warnings: tuple[str, ...] = ()
    daily_fallback: DailyFallbackAudit | None = Field(None, exclude_if=lambda value: value is None)
    frozen_source: bool = Field(False, exclude_if=lambda value: not value)
    provider_adjustment_generation: str | None = Field(
        None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None
    )
    nominal_session_delay_minutes: int | None = Field(
        None, ge=0, le=120, exclude_if=lambda value: value is None
    )
    us_sip_clock: USSIPClock | None = Field(None, exclude_if=lambda value: value is None)
    us_history: USHistoricalOrigin | None = Field(None, exclude_if=lambda value: value is None)
    alpaca_account_binding: str | None = Field(
        None, pattern=r"^[a-f0-9]{64}$", exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def fallback_source(self):
        if self.us_history is not None and (not self.frozen_source or self.alpaca_account_binding):
            raise ValueError("historic imports cannot carry live source authorization")
        if self.us_sip_clock is not None and (
            self.provider != "alpaca"
            or self.feed != "sip"
            or self.session_profile != "nyse-arca-23h-v1"
            or self.nominal_session_delay_minutes != self.us_sip_clock.nominal_delay_minutes
        ):
            raise ValueError("SIP source clock is inconsistent with snapshot provenance")
        if self.alpaca_account_binding and (
            self.provider != "alpaca"
            or self.feed != "sip"
            or self.session_profile != "nyse-arca-23h-v1"
        ):
            raise ValueError("account-qualified provenance requires the Alpaca SIP 23-hour source")
        if self.daily_fallback and (
            self.provider != self.daily_fallback.selected_feed
            or self.feed != self.daily_fallback.selected_feed
            or self.fetched_at != self.daily_fallback.candidate_received_at
        ):
            raise ValueError("fallback audit does not match the actual source and receipt")
        return self


class NoTradeInterval(Contract):
    """A completed interval with no prints eligible for the source price bar."""

    start_at: AwareDatetime
    end_at: AwareDatetime
    session_date: date
    available_at: AwareDatetime
    observed_at: AwareDatetime
    receipt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    excluded_prints: int = Field(0, ge=0, exclude_if=lambda value: not value)
    halt_evidence_ids: tuple[str, ...] = Field((), exclude_if=lambda value: not value)

    @field_validator("start_at", "end_at", "available_at", "observed_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def ordered(self):
        if not self.start_at < self.end_at <= self.available_at or (
            self.observed_at < (self.end_at if self.halt_evidence_ids else self.available_at)
        ):
            raise ValueError("invalid no-trade interval or receipt time")
        if self.halt_evidence_ids != tuple(sorted(set(self.halt_evidence_ids))):
            raise ValueError("halt evidence identifiers must be distinct and ordered")
        return self

    @property
    def usable_at(self) -> datetime:
        return max(self.available_at, self.observed_at)


class USOfficialClose(Contract):
    """A raw listing-market close print, separate from all OHLC closes."""

    symbol: str
    asset_id: str = Field(min_length=1)
    session_date: date
    core_close_at: AwareDatetime
    source_at: AwareDatetime
    observed_at: AwareDatetime
    listing_exchange: str = Field(min_length=1)
    venue: str = Field(min_length=1, max_length=1)
    tape: Literal["A", "B", "C"]
    condition: Literal["M", "9"]
    trade_id: int = Field(ge=0, strict=True)
    price: float = Field(gt=0)
    receipt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("core_close_at", "source_at", "observed_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_identity_and_clocks(self):
        if not self.core_close_at <= self.source_at <= self.observed_at:
            raise ValueError("invalid official close source or receipt clock")
        return self

    @property
    def evidence_id(self) -> str:
        return digest(self.model_dump(exclude={"observed_at", "receipt_sha256"}))


class USHaltUpdate(Contract):
    """One listing-tape status message captured on a continuous SIP connection."""

    symbol: str
    asset_id: str
    capture_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    feed: USStatusFeed = "sip"
    tape: Literal["A", "B", "C"]
    action: Literal["HALT", "QUOTE_ONLY", "RESUME"]
    status_code: str = Field(min_length=1, max_length=1)
    reason_code: str
    announced_at: AwareDatetime
    effective_at: AwareDatetime
    observed_at: AwareDatetime
    receipt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("announced_at", "effective_at", "observed_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def valid_update(self):
        if (
            not self.asset_id.startswith("alpaca:")
            or US_SIP_STATUS_ACTIONS[self.tape].get(self.status_code) != self.action
            or self.announced_at != self.effective_at
            or self.observed_at < self.announced_at
        ):
            raise ValueError("invalid SIP halt identity or announcement/receipt clock")
        return self

    @property
    def evidence_id(self) -> str:
        return digest([self.asset_id, self.feed, self.capture_id, self.receipt_sha256])

    @property
    def sip_wide_stop(self) -> bool:
        if self.action != "HALT":
            return False
        if self.tape in {"A", "B"}:
            return self.reason_code in {"M", "1", "2", "3"}
        return self.reason_code in {"T5", "LUDP", "LUDS", "MWC1", "MWC2", "MWC3"}


class USHaltInterval(Contract):
    halt: USHaltUpdate
    resume: USHaltUpdate

    @model_validator(mode="after")
    def valid_interval(self):
        if (
            (
                self.halt.asset_id,
                self.halt.symbol,
                self.halt.feed,
                self.halt.capture_id,
                self.halt.tape,
            )
            != (
                self.resume.asset_id,
                self.resume.symbol,
                self.resume.feed,
                self.resume.capture_id,
                self.resume.tape,
            )
            or self.halt.action != "HALT"
            or self.resume.action != "RESUME"
            or self.halt.effective_at >= self.resume.effective_at
        ):
            raise ValueError("halt and trading resumption are not a verified interval")
        return self

    @property
    def known_at(self) -> datetime:
        return max(self.halt.observed_at, self.resume.observed_at)

    @property
    def evidence_id(self) -> str:
        return digest([self.halt.evidence_id, self.resume.evidence_id])


def _validate_halt_coverage(
    receipts: tuple[NoTradeInterval, ...],
    halts: tuple[USHaltInterval, ...],
    *,
    native_minutes: bool,
) -> None:
    if not any(row.halt_evidence_ids for row in receipts):
        return
    by_id = {halt.evidence_id: halt for halt in halts if halt.halt.sip_wide_stop}
    for row in receipts:
        if not row.halt_evidence_ids:
            continue
        links = [by_id.get(key) for key in row.halt_evidence_ids]
        if any(
            halt is None
            or halt.known_at > row.observed_at
            or not (halt.halt.effective_at < row.end_at and row.start_at < halt.resume.effective_at)
            or (
                native_minutes
                and not halt.halt.effective_at
                <= row.start_at
                < row.end_at
                <= halt.resume.effective_at
            )
            for halt in links
        ):
            raise ValueError("no-trade receipt lacks its matching regulatory halt proof")


class USMinuteCoverage(Contract):
    """Source-cache evidence only. It cannot be issued as an analysis snapshot."""

    instrument: Instrument
    timeframe: Literal["1m"] = "1m"
    as_of: AwareDatetime
    provenance: Provenance
    sessions: tuple[date, ...]
    expected_bar_starts: tuple[AwareDatetime, ...]
    no_trade_intervals: tuple[NoTradeInterval, ...] = Field(min_length=1)
    us_halts: tuple[USHaltInterval, ...] = Field((), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def valid_coverage(self):
        policy = self.instrument.us_equity_calendar or (
            self.instrument.us_archive_calendar.profile
            if self.instrument.us_archive_calendar
            else None
        )
        starts = tuple(row.start_at for row in self.no_trade_intervals)
        sessions = set(self.sessions)
        if (
            not policy
            or self.provenance.session_profile != policy
            or not self.provenance.calendar_version.startswith(f"{policy}/")
            or self.provenance.source_timeframe != self.timeframe
            or not self.expected_bar_starts
            or self.expected_bar_starts != tuple(sorted(set(self.expected_bar_starts)))
            or self.sessions != tuple(sorted(sessions))
            or starts != tuple(sorted(set(starts)))
            or not set(starts) <= set(self.expected_bar_starts)
            or any(
                row.session_date not in sessions
                or row.end_at - row.start_at != timedelta(minutes=1)
                or row.available_at > self.as_of
                or row.observed_at > self.provenance.fetched_at
                for row in self.no_trade_intervals
            )
            or any(
                halt.halt.symbol != self.instrument.canonical_symbol
                or halt.halt.asset_id != self.instrument.instrument_id
                or halt.resume.effective_at > self.as_of
                for halt in self.us_halts
            )
        ):
            raise ValueError("invalid exchange-hours minute coverage without prices")
        _validate_halt_coverage(self.no_trade_intervals, self.us_halts, native_minutes=True)
        return self


class NativeIndexBoundaryPoint(Contract):
    """A vendor price at a publication boundary, not OHLC for the next interval."""

    source_at: AwareDatetime
    session_date: date
    nominal_at: AwareDatetime
    observed_at: AwareDatetime
    price: float = Field(gt=0)
    row_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def causal_point(self):
        local = self.source_at.astimezone(ZoneInfo("America/New_York"))
        if (
            self.nominal_at < self.source_at
            or self.observed_at < self.source_at
            or local.date() != self.session_date
            or local.time() not in (VIX_GTH[1], VIX_RTH[1])
        ):
            raise ValueError("native index point has inconsistent clocks")
        return self


class MarketDataBundle(Contract):
    schema_version: Literal["1.1"] = "1.1"
    timeframe: Timeframe = "1d"
    instrument: Instrument
    as_of: AwareDatetime
    bars: tuple[Bar, ...]
    raw_bars: tuple[Bar, ...]
    provenance: Provenance
    sessions: tuple[date, ...]
    factors: tuple[FactorPoint, ...] = ()
    auxiliary: tuple[Bar, ...] = ()
    daily_context: tuple[Bar, ...] = ()
    raw_daily_context: tuple[Bar, ...] = ()
    expected_bar_starts: tuple[AwareDatetime, ...] = ()
    no_trade_intervals: tuple[NoTradeInterval, ...] = Field((), exclude_if=lambda value: not value)
    us_official_closes: tuple[USOfficialClose, ...] = Field((), exclude_if=lambda value: not value)
    us_halts: tuple[USHaltInterval, ...] = Field((), exclude_if=lambda value: not value)
    native_index_boundary_points: tuple[NativeIndexBoundaryPoint, ...] = Field(
        (), exclude_if=lambda value: not value
    )

    @field_validator("as_of")
    @classmethod
    def utc_asof(cls, value):
        return value.astimezone(UTC)

    @field_validator("expected_bar_starts")
    @classmethod
    def utc_intervals(cls, values):
        return tuple(v.astimezone(UTC) for v in values)

    @model_validator(mode="after")
    def valid_bundle(self):
        if not self.bars or len(self.bars) != len(self.raw_bars):
            raise ValueError("nonempty raw and analysis bars must have equal length")
        if policy := self.instrument.us_session_profile:
            if (
                self.provenance.session_profile != policy
                or not self.provenance.calendar_version.startswith(f"{policy}/")
            ):
                raise ValueError("US calendar is inconsistent with snapshot provenance")
            if any(
                bar.session_date != raw.session_date
                for bar, raw in zip(self.bars, self.raw_bars, strict=True)
            ):
                raise ValueError("raw and analysis bars disagree on US trading session dates")
        if self.instrument.us_archive_calendar and not self.provenance.frozen_source:
            raise ValueError("archive venue schedules are for frozen replay only")
        if self.instrument.us_native_index_calendar and (
            not self.instrument.identity_verified
            or self.provenance.feed != "yahoo-index"
            or self.provenance.adjustment != "none"
            or self.provenance.volume_comparable
        ):
            raise ValueError("native VIX requires the verified unadjusted price-only source")
        if self.instrument.us_native_index_calendar:
            zone = ZoneInfo("America/New_York")
            duration = minutes(self.timeframe)
            for bar, raw in zip(self.bars, self.raw_bars, strict=True):
                day = bar.session_date
                if duration:
                    step = timedelta(minutes=duration)
                    valid = any(
                        op <= bar.start_at < cl
                        and (bar.start_at - op) % step == timedelta()
                        and bar.end_at == min(bar.start_at + step, cl)
                        for op, cl in (
                            (datetime.combine(day, first, zone), datetime.combine(day, last, zone))
                            for first, last in (VIX_GTH, VIX_RTH)
                        )
                    )
                else:
                    valid = (
                        bar.start_at.astimezone(zone).time() == VIX_GTH[0]
                        and bar.end_at == datetime.combine(day, VIX_RTH[1], zone)
                        and (self.timeframe == "1w" or bar.start_at.astimezone(zone).date() == day)
                    )
                if not valid or bar.volume is not None or raw.volume is not None:
                    raise ValueError("native VIX bar does not match its publication window")
        if self.native_index_boundary_points:
            stamps = tuple(row.source_at for row in self.native_index_boundary_points)
            archive = self.instrument.us_archive_calendar
            archive_ends = (
                {(s.day, w.end_at) for s in archive.sessions for w in s.windows}
                if archive and archive.index_definition
                else None
            )
            if (
                (not self.instrument.us_native_index_calendar and archive_ends is None)
                or stamps != tuple(sorted(set(stamps)))
                or any(
                    row.nominal_at > self.as_of
                    or row.observed_at > self.provenance.fetched_at
                    or row.session_date not in self.sessions
                    or (
                        archive_ends is not None
                        and (row.session_date, row.source_at) not in archive_ends
                    )
                    for row in self.native_index_boundary_points
                )
            ):
                raise ValueError("native index boundary points conflict with identity or cutoff")
        for series in (
            self.bars,
            self.raw_bars,
            self.auxiliary,
            self.daily_context,
            self.raw_daily_context,
        ):
            starts = [b.start_at for b in series]
            if starts != sorted(set(starts)):
                raise ValueError("bars must be strictly ordered and unique by timestamp")
            if any(not b.is_final or b.usable_at > self.as_of for b in series):
                raise ValueError("bundle contains unfinished or unavailable future bars")
        if [(b.start_at, b.end_at) for b in self.bars] != [
            (b.start_at, b.end_at) for b in self.raw_bars
        ]:
            raise ValueError("raw and analysis timestamps do not align")
        if tuple(sorted(set(self.sessions))) != self.sessions:
            raise ValueError("sessions must be strictly ordered and unique")
        if any(b.session_date not in self.sessions for b in self.bars):
            raise ValueError("bar is outside the declared trading calendar")
        dates = [p.effective_date for p in self.factors]
        if dates != sorted(set(dates)):
            raise ValueError("factor dates must be ordered and unique")
        if self.provenance.basis_date != self.bars[-1].session_date:
            raise ValueError("basis_date must identify the last analyzed daily bar")
        if len(self.daily_context) != len(self.raw_daily_context):
            raise ValueError("raw and adjusted daily context must align")
        if [(b.start_at, b.end_at) for b in self.daily_context] != [
            (b.start_at, b.end_at) for b in self.raw_daily_context
        ]:
            raise ValueError("daily context timestamps do not align")
        if tuple(sorted(set(self.expected_bar_starts))) != self.expected_bar_starts:
            raise ValueError("expected bar starts must be ordered and unique")
        if self.timeframe.endswith("m") and not self.expected_bar_starts:
            raise ValueError("intraday data requires explicit expected bar intervals")
        empty_starts = {row.start_at for row in self.no_trade_intervals}
        if self.no_trade_intervals:
            if (
                self.instrument.us_equity_calendar is None
                and self.instrument.us_archive_calendar is None
            ):
                raise ValueError("no-trade interval receipts require an exchange-hours US series")
            expected = set(self.expected_bar_starts)
            occupied = {bar.start_at for bar in self.bars}
            if (
                tuple(row.start_at for row in self.no_trade_intervals)
                != tuple(sorted(empty_starts))
                or empty_starts & occupied
                or (expected and not empty_starts <= expected)
                or any(
                    row.available_at > self.as_of or row.session_date not in self.sessions
                    for row in self.no_trade_intervals
                )
            ):
                raise ValueError("no-trade receipts conflict with the snapshot grid or cutoff")
        if self.us_official_closes:
            if not self.instrument.us_equity_calendar or not self.instrument.identity_verified:
                raise ValueError(
                    "official closes require a verified US equity session and identity"
                )
            keys = [
                (row.session_date, row.source_at, row.evidence_id)
                for row in self.us_official_closes
            ]
            if keys != sorted(set(keys)) or any(
                row.symbol != self.instrument.canonical_symbol
                or row.asset_id != self.instrument.instrument_id
                or row.listing_exchange != self.instrument.exchange
                or row.session_date not in self.sessions
                or row.source_at > self.as_of
                for row in self.us_official_closes
            ):
                raise ValueError("official closes conflict with the snapshot instrument or cutoff")
        if self.us_halts:
            keys = [(row.halt.effective_at, row.evidence_id) for row in self.us_halts]
            if (
                not self.instrument.us_equity_calendar
                or not self.instrument.identity_verified
                or keys != sorted(set(keys))
                or any(
                    row.halt.symbol != self.instrument.canonical_symbol
                    or row.halt.asset_id != self.instrument.instrument_id
                    or row.resume.effective_at > self.as_of
                    for row in self.us_halts
                )
            ):
                raise ValueError("SIP halts conflict with the snapshot instrument or cutoff")
        _validate_halt_coverage(
            self.no_trade_intervals, self.us_halts, native_minutes=self.timeframe == "1m"
        )
        if self.expected_bar_starts:
            last = self.bars[-1].start_at
            tail = self.expected_bar_starts[-1]
            if last not in self.expected_bar_starts or (tail != last and tail not in empty_starts):
                raise ValueError("expected final bar is absent without no-trade evidence")
        return self

    @property
    def snapshot_id(self) -> str:
        # Keep content identity stable for snapshots written before the
        # provenance coverage fields were introduced. Default-valued new
        # fields are omitted; non-default values still participate.
        payload = self.model_dump(mode="json")
        provenance = payload.get("provenance", {})
        for key in (
            "source_timeframe",
            "aggregation",
            "coverage_start",
            "coverage_end",
            "coverage_reason",
            "asset_id",
        ):
            if not provenance.get(key):
                provenance.pop(key, None)
        return digest(payload)


class AnalysisRequest(Contract):
    symbol: str
    as_of: AwareDatetime
    evidence_as_of: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    timeframe: Timeframe = "1d"
    mode: Literal["LIVE", "FROZEN_DATA_REPLAY", "POINT_IN_TIME_REPLAY"] = "LIVE"
    start: date | None = None
    end: date | None = None
    window_policy: Literal["us-trading-dates-v1"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    bar_end_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    anchor: date | None = None
    anchor_at: AwareDatetime | None = None
    feed: Literal["sip", "iex"] | None = None
    session: USSessionMode | None = Field(None, exclude_if=lambda value: value is None)
    top_k: int | None = Field(None, ge=1, le=20)
    allow_stale: bool = False
    allow_gaps: bool = False

    @field_validator("as_of")
    @classmethod
    def utc_asof(cls, value):
        return value.astimezone(UTC)

    @field_validator("bar_end_at", "evidence_as_of")
    @classmethod
    def utc_bar_end(cls, value):
        return value.astimezone(UTC) if value else None

    @field_validator("timeframe", mode="before")
    @classmethod
    def normalize_period(cls, value):
        return normalize_timeframe(value)

    @field_validator("anchor_at")
    @classmethod
    def utc_anchor(cls, value):
        return value.astimezone(UTC) if value is not None else None

    @model_validator(mode="after")
    def valid_range(self):
        if self.window_policy and (
            self.mode != "FROZEN_DATA_REPLAY" or self.start is None or self.end is None
        ):
            raise ValueError("the trading-date window requires a frozen replay and date bounds")
        if self.evidence_as_of is not None and (
            self.mode != "LIVE" or self.evidence_as_of < self.as_of
        ):
            raise ValueError("receipt cutoff is LIVE-only and cannot precede the market cutoff")
        if self.start and self.end and self.start > self.end:
            raise ValueError("start cannot follow end")
        if self.bar_end_at is not None and self.bar_end_at > self.as_of:
            raise ValueError("the requested bar interval has not ended at the cutoff")
        # A timestamp cannot be compared with session-date bounds until routing.
        if self.anchor_at is None and self.anchor is not None:
            if self.start and self.anchor < self.start:
                raise ValueError("anchor cannot precede start")
            if self.end and self.anchor > self.end:
                raise ValueError("anchor cannot follow end")
        return self

    @property
    def knowledge_cutoff(self) -> datetime:
        return self.evidence_as_of or self.as_of
