"""US native series and separate, optional night-session instruments."""

from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import Literal

from elliottwaver.data.us_index_calendar import VIX_GTH, VIX_METHODOLOGY, VIX_RTH


@dataclass(frozen=True)
class USIndexSeries:
    publisher: str
    source: str
    yahoo_ticker: str
    massive_ticker: str
    reference_etf: str
    reference_role: Literal["INDEX_TRACKER", "VOLATILITY_FUTURES"] = "INDEX_TRACKER"
    published_windows_et: tuple[tuple[str, str], ...] = ()
    alternate_series: tuple[str, ...] = ()


US_INDEX_SERIES_VERSION = "native-us-index-series-v1"
US_INDEX_SERIES_REVIEWED_AT = date(2026, 12, 7)
# Published windows describe the primary series, not vendor delivery or special days.
# Absence of a documented window here does not mean an index is never disseminated then.
US_INDEX_SERIES = MappingProxyType(
    {
        "SPX": USIndexSeries(
            "S&P Dow Jones Indices",
            "https://www.spglobal.com/spdji/en/indices/equity/sp-500/",
            "^GSPC",
            "I:SPX",
            "SPY",
        ),
        "NDX": USIndexSeries(
            "Nasdaq",
            "https://indexes.nasdaq.com/docs/methodology_NDX.pdf",
            "^NDX",
            "I:NDX",
            "QQQ",
            published_windows_et=(("09:30:01", "17:16:00"),),
            alternate_series=("QMI", "QIV"),
        ),
        "DJI": USIndexSeries(
            "S&P Dow Jones Indices",
            "https://www.spglobal.com/spdji/en/indices/equity/dow-jones-industrial-average/",
            "^DJI",
            "I:DJI",
            "DIA",
        ),
        "RUT": USIndexSeries(
            "FTSE Russell",
            "https://www.lseg.com/en/ftse-russell/indices/russell-us",
            "^RUT",
            "I:RUT",
            "IWM",
        ),
        "VIX": USIndexSeries(
            "Cboe",
            VIX_METHODOLOGY,
            "^VIX",
            "I:VIX",
            "VIXY",
            "VOLATILITY_FUTURES",
            published_windows_et=tuple(
                (first.isoformat(), last.isoformat()) for first, last in (VIX_GTH, VIX_RTH)
            ),
        ),
    }
)


def validate_reference_tools(value: dict[str, str]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for index, tool in value.items():
        index, tool = index.strip().upper(), tool.strip().upper()
        series = US_INDEX_SERIES.get(index)
        if series is None or tool != series.reference_etf:
            raise ValueError(f"unregistered US index/reference ETF pair: {index}/{tool}")
        if index in normalized:
            raise ValueError(f"duplicate US index/reference ETF pair: {index}")
        normalized[index] = tool
    return dict(sorted(normalized.items()))


def index_series_status(
    symbol: str, feed: str | None, tool: str | None = None, *, native: bool = False
) -> dict:
    series = US_INDEX_SERIES[symbol]
    provider_symbol = {
        "yahoo-index": series.yahoo_ticker,
        "massive-index": series.massive_ticker,
    }.get(feed)
    return {
        "registry_version": US_INDEX_SERIES_VERSION,
        "reviewed_at": US_INDEX_SERIES_REVIEWED_AT.isoformat(),
        "role": "NATIVE_INDEX",
        "symbol": symbol,
        "price_unit": "index_points",
        "publisher": series.publisher,
        "publisher_source": series.source,
        "publisher_windows_et": series.published_windows_et or None,
        "other_publisher_series": series.alternate_series,
        "feed": feed or None,
        "provider_symbol": provider_symbol,
        "intraday_analysis_scope": (
            "VIX_SPOT_PUBLICATION"
            if native
            else "REGULAR_ONLY"
            if provider_symbol
            else "UNCONFIGURED"
        ),
        "daily_series": (
            "COMPLETE_SPOT_MINUTE_AGGREGATION"
            if native
            else "VENDOR_NATIVE"
            if provider_symbol
            else None
        ),
        "native_profile_available": symbol == "VIX" and feed == "yahoo-index",
        "native_profile_forward_evidence": "NOT_CERTIFIED" if symbol == "VIX" else None,
        "out_of_scope_evidence": "NOT_CERTIFIED",
        "reference_etf": tool,
        "reference_role": series.reference_role if tool else None,
    }
