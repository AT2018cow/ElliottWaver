"""One read-only market view across the distinct U.S. equity price series."""

from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.market import Contract
from elliottwaver.timeframes import Timeframe

DeskScope = Literal["REGULAR", "EXCHANGE_23H"]
DeskPrice = Literal[
    "NATIVE_DAILY",
    "NATIVE_WEEKLY",
    "OFFICIAL_REGULAR_CLOSE",
    "REGULAR_INTERVAL",
    "EXCHANGE_LAST_TRADE",
]


class USDeskPeriod(Contract):
    scope: DeskScope
    timeframe: Timeframe
    state: Literal[
        "OK",
        "UNCLEAR",
        "INSUFFICIENT_DATA",
        "STALE_DATA",
        "SEARCH_LIMITED",
        "UNAVAILABLE",
        "NOT_REQUESTED",
    ]
    reason: str = ""
    instrument_id: str
    count: int = Field(0, ge=0)
    feed: str | None = None
    adjustment: str | None = None
    source_snapshot_id: str | None = None
    input_snapshot_id: str | None = None
    direction: Literal["UP", "DOWN", "UNKNOWN"] | None = None
    market_cutoff: AwareDatetime | None = None
    last_raw_bar_id: str | None = None
    last_bar_end_at: AwareDatetime | None = None
    last_bar_available_at: AwareDatetime | None = None
    price: float | None = Field(None, gt=0)
    price_definition: DeskPrice | None = None
    analysis_start_at: AwareDatetime | None = None
    report_digest: str | None = None
    report_link: str | None = Field(
        None, pattern=r"^archive/brief/[A-Za-z0-9_./-]+/(index\.html|report\.md|brief\.json)$"
    )

    @model_validator(mode="after")
    def evidence(self):
        prices = (
            self.price,
            self.last_raw_bar_id,
            self.last_bar_end_at,
            self.last_bar_available_at,
            self.price_definition,
        )
        if any(value is not None for value in prices) and (
            any(value is None for value in prices)
            or self.count == 0
            or not self.source_snapshot_id
            or not self.feed
            or not self.adjustment
            or self.market_cutoff is None
            or self.last_bar_end_at > self.market_cutoff
            or self.last_bar_available_at < self.last_bar_end_at
        ):
            raise ValueError("market reading requires aligned price and time evidence")
        if self.direction is not None and (
            self.price is None
            or self.state in {"STALE_DATA", "INSUFFICIENT_DATA", "UNAVAILABLE", "NOT_REQUESTED"}
        ):
            raise ValueError("a direction requires a usable analysis period")
        if self.report_link and (not self.report_digest or ".." in self.report_link.split("/")):
            raise ValueError("report reference requires a safe path and validated report digest")
        return self


class USOvernightWitness(Contract):
    condition: Literal["INVALIDATION", "CONFIRMATION", "STAGE_EXIT"]
    side: Literal["HIGH", "LOW", "CLOSE"]
    operator: Literal["<", "<=", ">", ">="]
    level: float = Field(gt=0)
    value: float = Field(gt=0)
    raw_bar_id: str
    bar_end_at: AwareDatetime
    available_at: AwareDatetime
    after_gap: bool = False


class USOvernightChange(Contract):
    state: Literal["NOT_APPLICABLE", "PRIOR_UNAVAILABLE", "NOT_ATTRIBUTABLE", "COMPARABLE"]
    reason: str
    session_open: AwareDatetime | None = None
    overnight_end: AwareDatetime | None = None
    prior_digest: str | None = None
    prior_signal_raw_id: str | None = None
    prior_cutoff: AwareDatetime | None = None
    count_change: Literal[
        "SAME_PRIMARY", "PRIMARY_ALTERNATE_SWAP", "CHANGED_PRIMARY", "UNRESOLVED"
    ] = "UNRESOLVED"
    witnesses: tuple[USOvernightWitness, ...] = ()

    @model_validator(mode="after")
    def anchored(self):
        if (self.state == "COMPARABLE" or self.witnesses) and not all(
            (
                self.prior_digest,
                self.prior_signal_raw_id,
                self.prior_cutoff,
                self.session_open,
                self.overnight_end,
            )
        ):
            raise ValueError(
                "an overnight change requires preceding decision and session witnesses"
            )
        if self.witnesses and any(
            not self.session_open < hit.bar_end_at <= self.overnight_end
            or hit.available_at < hit.bar_end_at
            for hit in self.witnesses
        ):
            raise ValueError("overnight witness must be bounded by its session and receipt clock")
        return self


class USEquityDesk(Contract):
    version: Literal["us-equity-desk-v1"] = "us-equity-desk-v1"
    instrument_id: str
    clock: Literal["RECORDED_RECEIPTS", "NOMINAL_AVAILABILITY"]
    periods: tuple[USDeskPeriod, ...]
    overnight: USOvernightChange

    def validate_cutoffs(self, market: AwareDatetime, receipt: AwareDatetime) -> None:
        keys = tuple((period.scope, period.timeframe) for period in self.periods)
        if (
            len(keys) != len(set(keys))
            or any(
                p.instrument_id != self.instrument_id
                or (p.market_cutoff is not None and p.market_cutoff > market)
                or (p.last_bar_available_at is not None and p.last_bar_available_at > receipt)
                for p in self.periods
            )
            or any(row.available_at > receipt for row in self.overnight.witnesses)
        ):
            raise ValueError("desk reading exceeds the brief's subject or cutoff")
