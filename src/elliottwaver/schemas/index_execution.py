"""Frozen inputs for single-index, cash-only ETF execution research."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.data.us_index_series import US_INDEX_SERIES
from elliottwaver.schemas.index_plan import IntradayPlanPolicy
from elliottwaver.schemas.market import (
    Contract,
    USEquityCalendar,
    USHaltInterval,
    USNativeIndexCalendar,
)

Price = Annotated[Decimal, Field(gt=0, max_digits=16, decimal_places=8)]
Money = Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=8)]
BasisPoints = Annotated[Decimal, Field(ge=0, lt=10000, max_digits=10, decimal_places=5)]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Horizon = Literal["SHORT", "SWING"]
ExitPolicy = Literal["FIXED", "STAGNATION", "PARTIAL", "TRAILING"]
Split = Literal["DEVELOPMENT", "CALIBRATION", "HOLDOUT"]
USExecutionPhase = Literal["OVERNIGHT", "PRE_MARKET", "REGULAR", "POST_MARKET"]


class ToolMapping(Contract):
    index_symbol: str = Field(min_length=1)
    tool_symbol: str = Field(min_length=1)
    version: str = Field(min_length=1)
    venue: Literal["XNYS", "XSHG", "XSHE"]
    timezone: str
    currency: Literal["USD", "CNY"]
    feed: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_mapping(self):
        if self.index_symbol == self.tool_symbol:
            raise ValueError("ETF and index must have different symbols")
        expected = ("USD", "America/New_York") if self.venue == "XNYS" else ("CNY", "Asia/Shanghai")
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("unknown execution timezone") from exc
        if (self.currency, self.timezone) != expected:
            raise ValueError("execution venue, currency and timezone disagree")
        return self


class FeeSchedule(Contract):
    version: str = Field(min_length=1)
    effective_from: date
    tick: Price
    lot: int = Field(gt=0)
    sell_lag_sessions: int = Field(ge=0, le=10)
    commission_bps: BasisPoints = Decimal(0)
    minimum_commission: Money = Decimal(0)
    exchange_bps: BasisPoints = Decimal(0)
    buy_tax_bps: BasisPoints = Decimal(0)
    sell_tax_bps: BasisPoints = Decimal(0)
    cash_tick: Price = Decimal("0.01")


class ToolQuote(Contract):
    quote_id: str = Field(min_length=1)
    session: date
    start_at: AwareDatetime
    end_at: AwareDatetime
    observed_at: AwareDatetime
    opening_observed_at: AwareDatetime | None = None
    open: Price
    high: Price
    low: Price
    close: Price
    bid: Price | None = None
    ask: Price | None = None
    opening_volume: int | None = Field(None, ge=0)
    lower_limit: Price | None = None
    upper_limit: Price | None = None
    tradable: bool = True

    @model_validator(mode="after")
    def validate_quote(self):
        if not self.start_at < self.end_at <= self.observed_at:
            raise ValueError("quote and bar availability are out of order")
        if self.opening_observed_at and not (
            self.start_at <= self.opening_observed_at <= self.observed_at
        ):
            raise ValueError("opening receipt falls outside the observation interval")
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError("invalid tool OHLC")
        if (self.bid is None) != (self.ask is None) or (
            self.bid is not None and self.bid > self.ask
        ):
            raise ValueError("tool quotes require an ordered bid/ask pair")
        if (self.lower_limit and self.low < self.lower_limit) or (
            self.upper_limit and self.high > self.upper_limit
        ):
            raise ValueError("tool OHLC exceeds the provided price limits")
        return self


class ToolAction(Contract):
    action_id: str = Field(min_length=1)
    kind: Literal["SPLIT", "DIVIDEND"]
    known_at: AwareDatetime
    effective_at: AwareDatetime
    amount: Price
    pay_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_action(self):
        if self.known_at > self.effective_at:
            raise ValueError("corporate action requires pre-effective evidence")
        if self.kind == "DIVIDEND":
            if self.pay_at is None or self.pay_at < self.effective_at:
                raise ValueError("dividend payment must follow entitlement")
        elif self.pay_at is not None:
            raise ValueError("split cannot declare a cash payment")
        return self


class ToolArchive(Contract):
    version: Literal["1.0"] = "1.0"
    mapping: ToolMapping
    evidence: Literal["SYNTHETIC", "FROZEN", "RECEIVED"]
    cutoff: AwareDatetime
    price_basis: Literal["RAW"] = "RAW"
    quotes: tuple[ToolQuote, ...] = Field(min_length=1)
    actions: tuple[ToolAction, ...] = ()

    @model_validator(mode="after")
    def validate_archive(self):
        zone = ZoneInfo(self.mapping.timezone)
        if any(
            q.observed_at > self.cutoff or q.session != q.start_at.astimezone(zone).date()
            for q in self.quotes
        ):
            raise ValueError("quote cutoff or tool-local session mismatch")
        if any(
            a.end_at > b.start_at or a.session >= b.session
            for a, b in zip(self.quotes, self.quotes[1:], strict=False)
        ):
            raise ValueError("expected one ordered tool bar per trading session")
        for ids in ([q.quote_id for q in self.quotes], [a.action_id for a in self.actions]):
            if len(ids) != len(set(ids)):
                raise ValueError("duplicate tool or action evidence")
        actions_at = defaultdict(list)
        for action in self.actions:
            actions_at[action.effective_at].append(action.kind)
        if any("SPLIT" in kinds and len(kinds) > 1 for kinds in actions_at.values()):
            raise ValueError("A split requires a distinct effective timestamp from other actions")
        if any(a.known_at > self.cutoff for a in self.actions):
            raise ValueError("action could not have been known by the archive cutoff")
        return self


class USShadowMapping(Contract):
    """A signal and its instrument of execution remain independently identified."""

    relationship: Literal["SELF", "INDEX_TO_ETF"]
    signal_symbol: str = Field(min_length=1)
    signal_instrument_id: str = Field(min_length=1)
    signal_profile: Literal["regular"] | USEquityCalendar | USNativeIndexCalendar
    signal_feed: str = Field(min_length=1)
    signal_adjustment: Literal["none", "provider_all"]
    tool_symbol: str = Field(min_length=1)
    tool_instrument_id: str = Field(min_length=1)
    tool_profile: USEquityCalendar
    tool_feed: str = Field(min_length=1)

    @model_validator(mode="after")
    def separate_series(self):
        index = US_INDEX_SERIES.get(self.signal_symbol)
        if self.relationship == "SELF":
            if (
                index is not None
                or self.signal_symbol != self.tool_symbol
                or self.signal_instrument_id != self.tool_instrument_id
                or self.signal_profile != self.tool_profile
                or self.signal_feed != self.tool_feed
            ):
                raise ValueError(
                    "self-execution requires the same US equity instrument, profile and feed"
                )
        elif (
            index is None
            or index.reference_etf != self.tool_symbol
            or self.signal_instrument_id == self.tool_instrument_id
            or self.signal_adjustment != "none"
            or not (
                self.signal_profile == "regular"
                or self.signal_symbol == "VIX"
                and self.signal_profile == "cboe-vix-spot-v6"
            )
        ):
            raise ValueError("an index must use its registered separate US reference ETF")
        return self


class USShadowObservation(Contract):
    """A book observation is not an OHLC print or a promise of liquidity."""

    observation_id: str = Field(min_length=1)
    response_sha256: Sha256
    source_at: AwareDatetime
    observed_at: AwareDatetime
    session: date
    phase: USExecutionPhase
    bid: Price | None
    ask: Price | None
    bid_size: int = Field(ge=0)
    ask_size: int = Field(ge=0)
    bid_venue: str | None = Field(min_length=1)
    ask_venue: str | None = Field(min_length=1)

    @model_validator(mode="after")
    def actionable_order(self):
        if self.source_at > self.observed_at or (
            self.bid is not None and self.ask is not None and self.bid > self.ask
        ):
            raise ValueError("order book prices or receipt times are out of order")
        if any(
            (price is None and quantity != 0) or (price is not None and venue is None)
            for price, quantity, venue in (
                (self.bid, self.bid_size, self.bid_venue),
                (self.ask, self.ask_size, self.ask_venue),
            )
        ):
            raise ValueError("order book capacity requires price and venue evidence on that side")
        return self


class USShadowClock(Contract):
    allowed_phases: tuple[USExecutionPhase, ...] = Field(min_length=1)
    nav_mark: Literal["REGULAR", "POST_MARKET"] = "POST_MARKET"
    max_quote_age_seconds: int = Field(ge=0, le=300)

    @model_validator(mode="after")
    def distinct_phases(self):
        if len(self.allowed_phases) != len(set(self.allowed_phases)):
            raise ValueError("shadow execution phases must be unique")
        return self


class USShadowArchive(Contract):
    version: Literal["2.0"] = "2.0"
    mapping: USShadowMapping
    evidence: Literal["SYNTHETIC", "FROZEN", "RECEIVED"]
    capture_started_at: AwareDatetime
    cutoff: AwareDatetime
    price_basis: Literal["RAW"] = "RAW"
    size_unit: Literal["SHARES"] = "SHARES"
    calendar_version: str = Field(min_length=1)
    bar_timeframe: Literal["1m", "5m", "15m", "30m", "60m"]
    price_bars: tuple[ToolQuote, ...] = ()
    price_snapshot_ids: tuple[Sha256, ...] = Field((), exclude_if=lambda value: not value)
    book_observations: tuple[USShadowObservation, ...] = ()
    actions: tuple[ToolAction, ...] = ()
    halts: tuple[USHaltInterval, ...] = ()

    @model_validator(mode="after")
    def fixed_payload(self):
        if self.capture_started_at > self.cutoff or not self.calendar_version.startswith(
            f"{self.mapping.tool_profile}/"
        ):
            raise ValueError("shadow archive has an invalid capture window or calendar profile")
        if len(self.price_snapshot_ids) != len(set(self.price_snapshot_ids)) or any(
            not self.capture_started_at <= row.observed_at <= self.cutoff
            for row in (*self.book_observations, *self.price_bars)
        ):
            raise ValueError(
                "shadow archive contains duplicate snapshot IDs or out-of-window observations"
            )
        if any(
            row.bid is not None
            or row.opening_volume is not None
            or row.opening_observed_at is not None
            for row in self.price_bars
        ):
            raise ValueError("shadow price bars cannot supply order-book evidence")
        if any(
            a.end_at > b.start_at
            for a, b in zip(self.price_bars, self.price_bars[1:], strict=False)
        ):
            raise ValueError("shadow price intervals overlap or are out of order")
        keys = [
            (row.observed_at, row.source_at, row.observation_id) for row in self.book_observations
        ]
        if keys != sorted(keys):
            raise ValueError("shadow observations must be in receipt order")
        for ids in (
            [row.quote_id for row in self.price_bars],
            [row.observation_id for row in self.book_observations],
            [row.action_id for row in self.actions],
        ):
            if len(ids) != len(set(ids)):
                raise ValueError("shadow archive contains duplicate evidence")
        actions_at = defaultdict(list)
        for action in self.actions:
            if action.known_at > self.cutoff:
                raise ValueError("corporate action is not yet known at the shadow archive cutoff")
            actions_at[action.effective_at].append(action.kind)
        if any("SPLIT" in kinds and len(kinds) > 1 for kinds in actions_at.values()):
            raise ValueError("concurrent split entitlement has no verified share ordering")
        if len({row.evidence_id for row in self.halts}) != len(self.halts) or any(
            row.halt.symbol != self.mapping.tool_symbol
            or row.halt.asset_id != self.mapping.tool_instrument_id
            or row.known_at > self.cutoff
            or self.evidence == "RECEIVED"
            and row.halt.feed != "sip"
            for row in self.halts
        ):
            raise ValueError("shadow regulatory-halt receipts do not match the tool and cutoff")
        return self


class ExecutionPolicy(Contract):
    capital: Price
    quantity: int = Field(gt=0)
    allocation_priority: tuple[Horizon, Horizon] = ("SHORT", "SWING")
    risk_budget: Price
    max_entry_price: Price
    stop_pct: Price = Field(lt=1)
    target_pct: Price
    max_open_participation: Price = Field(le=1)
    slippage_bps: BasisPoints = Decimal(0)
    entry_sessions: int = Field(1, ge=1, le=10)
    stagnant_sessions: int = Field(3, ge=1, le=30)
    progress_pct: Price = Decimal("0.01")
    partial_fraction: Price = Field(Decimal("0.5"), lt=1)
    trailing_pct: Price = Field(Decimal("0.03"), lt=1)

    @model_validator(mode="after")
    def validate_policy(self):
        if len(set(self.allocation_priority)) != 2:
            raise ValueError("allocation needs a unique priority for each holding horizon")
        return self


class ExecutionSignal(Contract):
    key: str
    origin_digest: str
    evidence_id: str
    horizon: Horizon
    available_at: AwareDatetime
    due_at: AwareDatetime
    cancel_at: AwareDatetime | None = None
    holding_sessions: int | None = Field(None, ge=1)
    label_by: AwareDatetime | None = None


class IssuanceSlot(Contract):
    session: date
    cutoff: AwareDatetime
    issue_by: AwareDatetime
    label_by: AwareDatetime
    split: Split

    @model_validator(mode="after")
    def validate_slot(self):
        if not self.cutoff <= self.issue_by < self.label_by:
            raise ValueError("issuance and label deadlines are out of order")
        return self


class TradingProtocol(Contract):
    kind: Literal["SINGLE_INDEX_EXECUTION"] = "SINGLE_INDEX_EXECUTION"
    version: Literal["1.0"] = "1.0"
    mode: Literal["FROZEN", "FORWARD"]
    mapping: ToolMapping
    index_feed: str = Field(min_length=1)
    index_adjustment: Literal["none", "synthetic_no_actions"] = "none"
    analysis_config_hash: Sha256 | None = None
    guidance_policy_hash: Sha256 | None = None
    intraday_feed: str | None = Field(None, min_length=1)
    intraday_policy: IntradayPlanPolicy | None = None
    settings: ExecutionPolicy
    rules: tuple[FeeSchedule, ...] = Field(min_length=1)
    grid: tuple[IssuanceSlot, ...] = Field(min_length=1)
    index_snapshot_id: Sha256 | None = None
    tool_archive_sha256: Sha256 | None = None
    experiment_attempts: tuple[str, ...] = Field(min_length=1)
    momentum_sessions: int = Field(3, ge=1, le=60)
    baseline_holding_sessions: int = Field(5, ge=2, le=30)
    block_sessions: int = Field(30, ge=2)
    min_holdout_sessions: int = Field(60, ge=2)
    min_holdout_trades: int = Field(10, ge=1)
    min_timely_fraction: float = Field(0.95, gt=0, le=1)
    min_net_increment: Decimal = Decimal(0)
    max_drawdown: Price = Field(Decimal("0.2"), le=1)
    bootstrap_samples: int = Field(1000, ge=100, le=20000)
    bootstrap_seed: int = 0

    @model_validator(mode="after")
    def validate_protocol(self):
        dates = [r.effective_from for r in self.rules]
        if dates != sorted(set(dates)):
            raise ValueError("historical rules need unique ordered effective dates")
        if self.mode == "FROZEN" and not self.index_snapshot_id:
            raise ValueError("frozen replay needs the index settlement snapshot id")
        if self.mode == "FORWARD" and (self.index_snapshot_id or self.tool_archive_sha256):
            raise ValueError("forward seals must precede future snapshot identities")
        if self.mode == "FORWARD" and not (self.analysis_config_hash and self.guidance_policy_hash):
            raise ValueError(
                "forward research requires the sealed analysis and index guidance hashes"
            )
        if (
            self.intraday_feed is not None
            and self.mode == "FORWARD"
            and self.intraday_policy is None
        ):
            raise ValueError("forward intraday research requires a frozen intraday policy")
        if len(set(self.experiment_attempts)) != len(self.experiment_attempts):
            raise ValueError("duplicate registered parameter attempts")
        split_rank = {"DEVELOPMENT": 0, "CALIBRATION": 1, "HOLDOUT": 2}
        if any(
            a.session >= b.session
            or a.issue_by >= b.cutoff
            or split_rank[a.split] > split_rank[b.split]
            for a, b in zip(self.grid, self.grid[1:], strict=False)
        ):
            raise ValueError("grid must follow a unique, chronological session and split order")
        if self.mode == "FORWARD" and any(row.split != "HOLDOUT" for row in self.grid):
            raise ValueError("forward execution study requires a sealed holdout grid")
        return self


class USShadowProtocol(TradingProtocol):
    kind: Literal["US_23H_SHADOW_EXECUTION"] = "US_23H_SHADOW_EXECUTION"
    version: Literal["2.0"] = "2.0"
    mapping: USShadowMapping
    index_adjustment: Literal["none", "provider_all"]
    tool_first_session: date
    tool_last_session: date
    tool_calendar_version: str = Field(min_length=1)
    clock: USShadowClock
    quote_bin_seconds: int = Field(60, ge=1, le=300)
    min_quote_bin_fraction: float = Field(0.95, gt=0, le=1)
    frozen_ohlc_proxy: bool = False

    @model_validator(mode="after")
    def bind_shadow_policy(self):
        if (
            self.index_feed != self.mapping.signal_feed
            or self.index_adjustment != self.mapping.signal_adjustment
            or self.tool_first_session > self.grid[0].session
            or self.tool_last_session < self.grid[-1].session
            or not self.tool_calendar_version.startswith(f"{self.mapping.tool_profile}/")
        ):
            raise ValueError(
                "shadow study scope does not match its registered signals and tool window"
            )
        if self.frozen_ohlc_proxy and self.mode != "FROZEN":
            raise ValueError("OHLC proxies cannot be a forward execution protocol")
        return self
