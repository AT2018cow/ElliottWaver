from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from elliottwaver.timeframes import Timeframe, normalize_timeframe
from elliottwaver.util import digest

Market = Literal["CN", "US"]
PriceRangeSource = Literal["OHLC", "CLOSE_ONLY", "COMPONENT_EXTREMA", "AGGREGATED_UNVERIFIED"]
WICK_UNVERIFIED = "UNVERIFIED_OHLC_RANGE"


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, allow_inf_nan=False, revalidate_instances="always"
    )


US_INDEX_SYMBOLS = {"SPX", "NDX", "DJI", "RUT", "VIX"}


def asset_type_for(market: str, canonical_symbol: str) -> Literal["EQUITY", "INDEX"]:
    """Derive the asset class from the exchange code without changing snapshots."""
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

    @property
    def asset_type(self) -> Literal["EQUITY", "INDEX"]:
        return asset_type_for(self.market, self.canonical_symbol)


class Bar(Contract):
    start_at: AwareDatetime
    end_at: AwareDatetime
    session_date: date
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float = Field(ge=0)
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

    @model_validator(mode="after")
    def fallback_source(self):
        if self.daily_fallback and (
            self.provider != self.daily_fallback.selected_feed
            or self.feed != self.daily_fallback.selected_feed
            or self.fetched_at != self.daily_fallback.candidate_received_at
        ):
            raise ValueError("fallback audit does not match the actual source and receipt")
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
        if self.expected_bar_starts and self.expected_bar_starts[-1] != self.bars[-1].start_at:
            raise ValueError("expected final bar is absent")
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
    bar_end_at: AwareDatetime | None = Field(None, exclude_if=lambda value: value is None)
    anchor: date | None = None
    anchor_at: AwareDatetime | None = None
    feed: Literal["sip", "iex"] | None = None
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
        if self.evidence_as_of is not None and (
            self.mode != "LIVE" or self.evidence_as_of < self.as_of
        ):
            raise ValueError("receipt cutoff is LIVE-only and cannot precede the market cutoff")
        if self.start and self.end and self.start > self.end:
            raise ValueError("start cannot follow end")
        if self.bar_end_at is not None and self.bar_end_at > self.as_of:
            raise ValueError("the requested bar interval has not ended at the cutoff")
        anchor_day = self.anchor_at.date() if self.anchor_at else self.anchor
        if self.anchor and self.anchor_at and self.anchor != self.anchor_at.date():
            raise ValueError("anchor date and timestamp disagree")
        if anchor_day and self.start and anchor_day < self.start:
            raise ValueError("anchor cannot precede start")
        if anchor_day and self.end and anchor_day > self.end:
            raise ValueError("anchor cannot follow end")
        return self

    @property
    def knowledge_cutoff(self) -> datetime:
        return self.evidence_as_of or self.as_of
