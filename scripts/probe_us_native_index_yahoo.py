"""Capture a small, read-only Yahoo sample for native US index session research."""

import argparse
import hashlib
import math
from collections import defaultdict
from datetime import UTC, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from elliottwaver.data.us_index_series import US_INDEX_SERIES
from elliottwaver.util import atomic_write, canonical_json

CHART = "https://query1.finance.yahoo.com/v8/finance/chart"
NEW_YORK = ZoneInfo("America/New_York")


def sample_rows(payload: dict, expected_ticker: str) -> dict:
    chart = payload["chart"]
    (result,) = chart["result"]
    meta = result["meta"]
    if (meta.get("symbol"), meta.get("instrumentType"), meta.get("dataGranularity")) != (
        expected_ticker,
        "INDEX",
        "1m",
    ):
        raise ValueError("unexpected ticker, asset type or resolution")
    dates = defaultdict(list)
    (quotes,) = result["indicators"]["quote"]
    for stamp, opened, high, low, close in zip(
        result["timestamp"],
        *(quotes[field] for field in ("open", "high", "low", "close")),
        strict=True,
    ):
        at = datetime.fromtimestamp(stamp, NEW_YORK)
        has_range = all(
            isinstance(value, (int, float)) and math.isfinite(value)
            for value in (opened, high, low, close)
        )
        has_range = has_range and 0 < low <= min(opened, close) <= max(opened, close) <= high
        dates[at.date()].append((at, has_range))
    sessions = {}
    for day, rows in sorted(dates.items()):
        prices = sorted(at for at, has_range in rows if has_range)
        sessions[day.isoformat()] = {
            "price_rows": len(prices),
            "without_ohlc_rows": len(rows) - len(prices),
            "first_price_start_et": prices[0].isoformat() if prices else None,
            "last_price_start_et": prices[-1].isoformat() if prices else None,
            "starts_before_0930": sum(at.time() < time(9, 30) for at in prices),
            "starts_at_or_after_1600": sum(at.time() >= time(16) for at in prices),
            "starts_before_0315": sum(at.time() < time(3, 15) for at in prices),
            "starts_at_or_after_1615": sum(at.time() >= time(16, 15) for at in prices),
        }
    return {"source_timezone": meta.get("exchangeTimezoneName"), "sessions_et": sessions}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--symbols", nargs="+", choices=tuple(US_INDEX_SERIES))
    parser.add_argument("--include-prepost", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    flags = {"range": "5d", "interval": "1m", "includePrePost": str(args.include_prepost).lower()}
    rows = []
    for symbol in dict.fromkeys(args.symbols or US_INDEX_SERIES):
        ticker = US_INDEX_SERIES[symbol].yahoo_ticker
        row = {"symbol": symbol, "ticker": ticker, "requested_at": datetime.now(UTC).isoformat()}
        rows.append(row)
        try:
            response = requests.get(
                f"{CHART}/{ticker}",
                params=flags,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=(5, 8),
                allow_redirects=False,
            )
            row.update(received_at=datetime.now(UTC).isoformat(), http_status=response.status_code)
            if response.status_code != 200:
                row["status"] = "HTTP_ERROR"
                continue
            raw = response.content
            filename = f"{symbol}.response.json"
            (args.output / filename).write_bytes(raw)
            row.update(payload=filename, sha256=hashlib.sha256(raw).hexdigest())
            row.update(sample_rows(response.json(), ticker), status="OBSERVED_SAMPLE")
        except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
            row.update(status="SOURCE_OR_PAYLOAD_ERROR", error_type=type(exc).__name__)
    atomic_write(
        args.output / "summary.json",
        canonical_json({"provider": "yahoo-index", "params": flags, "samplings": rows}) + "\n",
    )
    return int(any(row["status"] != "OBSERVED_SAMPLE" for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
