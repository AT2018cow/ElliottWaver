"""Transport boundary for continuous OHLCV feeds."""

import csv
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol

from elliottwaver.config import ContinuousInstrumentConfig, DataConfig
from elliottwaver.data.http import HTTPClient
from elliottwaver.errors import InputError, SourceError
from elliottwaver.schemas.market import Instrument, PriceRangeSource
from elliottwaver.timeframes import Timeframe, minutes, normalize_timeframe


@dataclass(frozen=True)
class Candle:
    start_at: datetime
    open: float
    high: float
    low: float
    close: float
    observed_at: datetime
    volume: float | None = None
    available_at: datetime | None = None
    range_source: PriceRangeSource = "OHLC"
    is_final: bool = True
    end_at: datetime | None = None


class ContinuousAdapter(Protocol):
    native_timeframes: tuple[Timeframe, ...]
    parser_version: str
    historical_only: bool

    def candles(self, timeframe: Timeframe, start: datetime, end: datetime) -> Iterator[Candle]:
        """Yield final or provisional candles starting in [start, end).

        The caller excludes still-open slots. Set is_final=False for any other
        provisional values and timestamp live rows at their actual response receipt.
        Set end_at on a clipped candle to attest its exact trading interval.
        """
        ...


def candle_span(timeframe: Timeframe) -> timedelta:
    return timedelta(minutes=minutes(timeframe) or 1440)


class CoinbaseAdapter:
    native_timeframes: tuple[Timeframe, ...] = ("1m", "5m", "15m", "60m", "1d")
    parser_version = "coinbase-candles-v1"
    historical_only = False

    def __init__(self, instrument: Instrument, spec: ContinuousInstrumentConfig, data: DataConfig):
        if (
            instrument.exchange.upper() != "COINBASE"
            or re.fullmatch(r"[A-Z0-9]+-[A-Z0-9]+", spec.product) is None
            or spec.options
        ):
            raise InputError(
                "Coinbase requires venue COINBASE, a product such as BTC-USD and empty options"
            )
        self.url = f"https://api.exchange.coinbase.com/products/{spec.product}"
        self.instrument = instrument
        if spec.calendar.day_start_utc_hour:
            self.native_timeframes = tuple(
                period for period in self.native_timeframes if period != "1d"
            )
        self.http = HTTPClient(data)
        self.verified = False

    def _verify_product(self) -> None:
        symbol = self.instrument.provider_symbol
        payload = self.http.get_json(self.url)
        try:
            if (
                payload["id"] != symbol
                or payload["quote_currency"] != self.instrument.currency
                or payload["base_currency"] != symbol.split("-")[0]
                or Decimal(payload["quote_increment"]) != Decimal(str(self.instrument.tick_size))
            ):
                raise ValueError("product ID, currency or tick size differs from configuration")
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise SourceError(f"CONTINUOUS_IDENTITY_MISMATCH: {symbol}: {exc}") from exc
        self.verified = True

    def candles(self, timeframe: Timeframe, start: datetime, end: datetime) -> Iterator[Candle]:
        if not self.verified:
            self._verify_product()
        span = candle_span(timeframe)
        while start < end:
            # Leave room for the provider's inclusive boundary.
            stop = min(start + 299 * span, end)
            payload = self.http.get_json(
                f"{self.url}/candles",
                {
                    "start": start.isoformat(),
                    "end": stop.isoformat(),
                    "granularity": int(span.total_seconds()),
                },
            )
            received = datetime.now(UTC)
            if not isinstance(payload, list):
                raise SourceError("Coinbase returned an invalid candle page")
            try:
                for row in payload:
                    epoch, low, high, opened, close, *rest = row
                    if type(epoch) is not int or len(rest) > 1:
                        raise ValueError("invalid candle timestamp or shape")
                    stamp = datetime.fromtimestamp(epoch, UTC)
                    if start <= stamp < stop:
                        yield Candle(
                            stamp, opened, high, low, close, received, rest[0] if rest else None
                        )
            except (TypeError, ValueError, OverflowError, OSError) as exc:
                raise SourceError(f"Coinbase returned a malformed candle: {exc}") from exc
            start = stop


class CSVAdapter:
    parser_version = "continuous-csv-v1"
    historical_only = True

    def __init__(self, instrument: Instrument, spec: ContinuousInstrumentConfig, data: DataConfig):
        if set(spec.options) != {"path", "timeframe"} or not isinstance(spec.options["path"], str):
            raise InputError("CSV requires options.path and options.timeframe")
        self.path = Path(spec.options["path"])
        try:
            timeframe = normalize_timeframe(spec.options["timeframe"])
        except ValueError as exc:
            raise InputError(str(exc)) from exc
        if timeframe == "1w":
            raise InputError("CSV must contain daily or intraday candles to prove complete weeks")
        self.native_timeframes = (timeframe,)

    def _rows(self):
        try:
            with self.path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle, strict=True)
                required = {"start_at", "open", "high", "low", "close"}
                fields = reader.fieldnames or []
                if len(set(fields)) != len(fields) or not required.issubset(fields):
                    raise ValueError(
                        "expected unique columns start_at,open,high,low,close[,volume]"
                    )
                for row in reader:
                    try:
                        stamp = datetime.fromisoformat(row["start_at"].replace("Z", "+00:00"))
                        if (
                            stamp.utcoffset() is None
                            or None in row
                            or any(v is None for v in row.values())
                        ):
                            raise ValueError(
                                "expected a timezone-aware start_at and complete CSV columns"
                            )
                        end_at = None
                        if value := row.get("end_at"):
                            end_at = datetime.fromisoformat(value.replace("Z", "+00:00"))
                            if end_at.utcoffset() is None or end_at <= stamp:
                                raise ValueError(
                                    "end_at must be timezone-aware and follow start_at"
                                )
                            end_at = end_at.astimezone(UTC)
                        final = row.get("is_final", "true").strip().lower()
                        if final not in {"true", "false"}:
                            raise ValueError("is_final must be true or false")
                        yield stamp.astimezone(UTC), end_at, row, final == "true"
                    except (AttributeError, ValueError) as exc:
                        raise ValueError(f"row {reader.line_num}: {exc}") from exc
        except (OSError, ValueError, csv.Error) as exc:
            raise SourceError(f"Cannot read continuous candle CSV {self.path}: {exc}") from exc

    def last_available_at(self, cutoff: datetime, delay: timedelta) -> datetime | None:
        span = candle_span(self.native_timeframes[0])
        available = (
            (end or stamp + span) + delay for stamp, end, _, final in self._rows() if final
        )
        return max((when for when in available if when <= cutoff), default=None)

    def candles(self, timeframe: Timeframe, start: datetime, end: datetime) -> Iterator[Candle]:
        received = datetime.now(UTC)
        for stamp, end_at, row, final in self._rows():
            if start <= stamp < end and final:
                try:
                    yield Candle(
                        stamp,
                        float(row["open"]),
                        float(row["high"]),
                        float(row["low"]),
                        float(row["close"]),
                        received,
                        float(row["volume"]) if row.get("volume") else None,
                        range_source=row.get("range_source", "OHLC"),
                        end_at=end_at,
                    )
                except ValueError as exc:
                    raise SourceError(f"Invalid price or volume at {stamp} in {self.path}") from exc


def load_adapter(
    instrument: Instrument, spec: ContinuousInstrumentConfig, data: DataConfig
) -> ContinuousAdapter:
    if spec.adapter == "coinbase":
        return CoinbaseAdapter(instrument, spec, data)
    if spec.adapter == "csv":
        return CSVAdapter(instrument, spec, data)
    plugins = tuple(entry_points(group="elliottwaver.continuous_adapters", name=spec.adapter))
    if len(plugins) != 1:
        raise InputError(f"Expected one installed continuous adapter named {spec.adapter!r}")
    try:
        return plugins[0].load()(instrument, spec, data)
    except (ImportError, AttributeError) as exc:
        raise InputError(f"Cannot load continuous adapter {spec.adapter!r}: {exc}") from exc
