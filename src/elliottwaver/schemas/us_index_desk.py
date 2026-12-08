"""Independent quote and condition identities for the US index reading."""

from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.schemas.market import Contract
from elliottwaver.schemas.wave import LevelCondition
from elliottwaver.timeframes import Timeframe


class USSeriesReading(Contract):
    role: Literal["NATIVE_INDEX", "NIGHT_TOOL"]
    symbol: str
    series_id: str
    unit: Literal["INDEX_POINTS", "USD"]
    feed: str
    scope: str
    timeframe: Timeframe
    snapshot_id: str
    observation_id: str
    market_at: AwareDatetime
    available_at: AwareDatetime
    value: float = Field(gt=0)
    evidence: Literal["BAR_OHLC", "CLOSE_ONLY", "BOUNDARY_POINT", "RANGE_UNVERIFIED"]
    price_definition: str
    wave_state: str
    direction: Literal["UP", "DOWN", "UNKNOWN"] | None = None
    archived_brief: str | None = None

    @model_validator(mode="after")
    def quote_identity(self):
        if self.market_at > self.available_at or (self.role == "NATIVE_INDEX") != (
            self.unit == "INDEX_POINTS"
        ):
            raise ValueError("a series quote must retain its own unit and clock")
        return self


class USIndexDesk(Contract):
    version: Literal["us-index-desk-v1"] = "us-index-desk-v1"
    market_cutoff: AwareDatetime
    receipt_cutoff: AwareDatetime | None = None
    native: USSeriesReading
    native_publication: Literal[
        "REGULAR_FEED_ONLY",
        "WINDOW_UNVERIFIED",
        "OUTSIDE_PUBLICATION_WINDOW",
        "OPEN_SLOT_NOT_DUE",
        "EXPECTED_PRICE_MISSING",
        "PUBLISHED",
    ]
    next_native_at: AwareDatetime | None = None
    next_native_condition: LevelCondition | None = None
    tool_symbol: str | None = None
    tool_role: Literal["INDEX_TRACKER", "VOLATILITY_FUTURES"] | None = None
    tool_state: Literal["NOT_CONFIGURED", "NO_VISIBLE_TOOL_EVIDENCE", "AVAILABLE"]
    tool: USSeriesReading | None = None

    @model_validator(mode="after")
    def distinct_series(self):
        if (
            self.native.role != "NATIVE_INDEX"
            or (self.tool is not None) != (self.tool_state == "AVAILABLE")
            or (self.tool_symbol is None) != (self.tool_state == "NOT_CONFIGURED")
            or (self.tool_role is None) != (self.tool_symbol is None)
            or any(
                row.market_at > self.market_cutoff
                or row.available_at > (self.receipt_cutoff or self.market_cutoff)
                for row in (self.native, self.tool)
                if row is not None
            )
            or (
                self.tool is not None
                and (
                    self.tool.role != "NIGHT_TOOL"
                    or self.tool.symbol != self.tool_symbol
                    or self.tool.series_id == self.native.series_id
                    or self.tool.symbol == self.native.symbol
                )
            )
            or (
                self.next_native_condition is not None
                and self.next_native_condition.active_from
                > (self.receipt_cutoff or self.market_cutoff)
            )
        ):
            raise ValueError(
                "paired readings must preserve separate admissible index and ETF quotes"
            )
        return self
