"""Verify one frozen, SHA-bound Yahoo VIX minute capture through all seven periods."""

import argparse
import hashlib
import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from elliottwaver.config import Settings
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.data.yahoo_provider import YahooIndexProvider
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import AnalysisService
from elliottwaver.timeframes import TIMEFRAMES
from elliottwaver.util import atomic_write, canonical_json


def verify(capture: Path, cutoff: datetime) -> dict:
    (summary,) = [
        row
        for row in json.loads((capture / "summary.json").read_text())["samplings"]
        if row["symbol"] == "VIX" and row["status"] == "OBSERVED_SAMPLE"
    ]
    raw = (capture / "VIX.response.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != summary["sha256"]:
        raise ValueError("preserved VIX response digest does not match its capture receipt")
    (chart,) = json.loads(raw)["chart"]["result"]

    class ArchivedYahoo(YahooIndexProvider):
        def _chart(self, ticker, interval, **kwargs):
            if (ticker, interval) != ("^VIX", "1m"):
                raise ValueError("capture cannot serve this Yahoo request")
            return chart

    zone = ZoneInfo("America/New_York")
    stamps = [datetime.fromtimestamp(stamp, UTC) for stamp in chart["timestamp"]]
    closes = dict(zip(stamps, chart["indicators"]["quote"][0]["close"], strict=True))
    records = {}
    with tempfile.TemporaryDirectory(prefix="eliotbot-vix-native-check-") as directory:
        settings = Settings(data={"us_index_feed": "yahoo-index"}, cache={"directory": directory})
        provider = ArchivedYahoo(settings.data, feed="yahoo-index")
        for frame in TIMEFRAMES:
            req = AnalysisRequest(
                symbol="VIX",
                timeframe=frame,
                session="native",
                mode="FROZEN_DATA_REPLAY",
                as_of=cutoff,
            )
            bundle = fetch_bundle(req, settings, provider=provider)
            last = bundle.bars[-1]
            row = {
                "bars": len(bundle.bars),
                "first": bundle.bars[0].start_at.astimezone(zone),
                "last": last.end_at.astimezone(zone),
                "last_ohlc": (last.open, last.high, last.low, last.close),
                "expected_slots": len(bundle.expected_bar_starts),
                "missing_slots": len(missing_intervals(bundle)),
                "boundary_points": len(bundle.native_index_boundary_points),
                "coordinate": bundle.provenance.price_coordinate_id,
            }
            records[frame] = row
            if row["missing_slots"]:
                raise ValueError(
                    f"frozen coverage has {row['missing_slots']} unknown {frame} slots"
                )
            if frame == "1d" and last.close != closes[last.end_at - timedelta(minutes=1)]:
                raise ValueError("daily close differs from the last in-window minute")
            if frame in {"15m", "1d", "1w"}:
                try:
                    result = AnalysisService(settings).analyze_bundle(req, bundle)
                    row["analysis_status"] = result.status
                except DataError as exc:
                    if frame == "15m" or not str(exc).startswith("At least 60 completed bars"):
                        raise
                    row.update(analysis_status="INSUFFICIENT_DATA", reason=str(exc))
    if len({row["coordinate"] for row in records.values()}) != 1:
        raise ValueError("different periods lost their common native price identity")
    return {
        "mode": "FROZEN_DATA_REPLAY",
        "input_sha256": summary["sha256"],
        "capture_receipt_at": summary["received_at"],
        "cutoff": cutoff,
        "frames": records,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("cutoff", type=datetime.fromisoformat)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = verify(args.capture, args.cutoff)
    atomic_write(args.output, canonical_json(result) + "\n")
    print({frame: row["bars"] for frame, row in result["frames"].items()})


if __name__ == "__main__":
    main()
