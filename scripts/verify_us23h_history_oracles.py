"""Independently check the retained SPY labels and VIX publication replay."""

import argparse
import hashlib
import json
import math
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

from elliottwaver.config import Settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.data.yahoo_provider import YahooIndexProvider
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.us_index_desk import publication_reading
from elliottwaver.util import atomic_write, canonical_json, digest
from scripts.evaluate_us23h_history import HistoricalStudy, load_registered


def _check_spy(manifest, effects):
    study = HistoricalStudy.model_validate_json(manifest.read_bytes())
    store = SnapshotStore(manifest.parent / study.snapshot_store)
    registered = {row.id: row for row in study.rows}
    day = load_registered(store, registered["spy-vendor-daily"], study.market_through)
    intraday = load_registered(store, registered["spy-premarket-recorded"], study.market_through)
    report = json.loads(effects.read_bytes())
    assert report.pop("result_sha256") == digest(report)
    cells = {cell["id"]: cell for cell in report["cells"]}
    study_end = datetime.fromisoformat(cells["spy-h2-censored"]["outcome_cutoff"])

    by_date = {row.session_date: row for row in day.raw_bars}
    october = [date(2026, 10, 15) + timedelta(days=i) for i in range(28)]
    trading_days = [d for d in october if d.weekday() < 5]  # no NYSE holidays in this window
    prefix = [bar for bar in day.bars if bar.session_date <= date(2026, 10, 14)]
    prior = prefix[0].close
    ranges = []
    for bar in prefix:
        ranges.append(max(bar.high, prior) - min(bar.low, prior))
        prior = bar.close
    atr = sum(ranges[:14]) / 14
    for width in ranges[14:]:
        atr += (width - atr) / 14
    assert prior == 769.60 and math.isclose(atr, 6.417555737654615, abs_tol=1e-10)
    labels = {}
    for horizon, target in ((5, "RANGE"), (20, "DOWN")):
        last = by_date[trading_days[horizon - 1]]
        status = (
            "UP" if last.close > prior + atr else "DOWN" if last.close < prior - atr else "RANGE"
        )
        row = next(
            item for item in cells["spy-h2-mature"]["close_labels"] if item["horizon"] == horizon
        )
        assert row["outcome"]["status"] == status == target
        assert row["outcome"]["value"] == last.close and row["result_raw_id"] == last.bar_id
        assert row["expected_last_session"] == last.session_date.isoformat()
        assert math.isclose(row["decision_atr"], atr, abs_tol=1e-10)
        labels[horizon] = {
            "session": last.session_date,
            "close": last.close,
            "raw_id": last.bar_id,
            "status": status,
        }

    november = [date(2026, 11, 18) + timedelta(days=i) for i in range(29)]
    expected = [d for d in november if d.weekday() < 5 and d != date(2026, 11, 26)]
    censored = []
    for row in cells["spy-h2-censored"]["close_labels"]:
        span = expected[: row["horizon"]]
        received = [d for d in span if d in by_date and by_date[d].usable_at <= study_end]
        assert received == [date(2026, 11, 18)]
        assert row["expected_last_session"] == span[-1].isoformat()
        assert row["outcome"]["status"] == "RIGHT_CENSORED" and row["priced_slots"] == 1
        censored.append({"horizon": row["horizon"], "due": span[-1], "priced": received})

    intraday_time = datetime.fromisoformat("2026-12-07T09:22:00Z")
    following = [
        bar
        for bar in intraday.raw_bars
        if intraday_time <= bar.start_at < intraday_time + timedelta(minutes=5)
    ]
    first = next(bar for bar in following if bar.high > 728.10)
    outcome = next(
        item["outcome"]
        for item in cells["spy-h1-intraday"]["outlook_labels"]
        if item["outcome"]["status"] == "STAGE_EXIT_FIRST"
    )
    touch = outcome["condition_audit"]["first_touches"][0]
    assert len(following) == 5 and first.high == 729.58 and touch["bar_id"] == first.bar_id
    assert datetime.fromisoformat(touch["observable_at"]) == first.end_at + timedelta(minutes=20)
    return {
        "daily_reference": {"close": prior, "atr": atr, "labels": labels, "censored": censored},
        "intraday": {
            "witness": first.bar_id,
            "high": first.high,
            "observable_at": touch["observable_at"],
            "slots": len(following),
        },
    }


def _check_vix(manifest):
    study = HistoricalStudy.model_validate_json(manifest.read_bytes())
    locations = {r.id: r for r in study.records}
    raw_path = manifest.parent / locations["vix-vendor-response"].path
    raw = raw_path.read_bytes()
    oracle = json.loads((manifest.parent / locations["vix-retained-oracle"].path).read_bytes())
    assert (
        hashlib.sha256(raw).hexdigest()
        == locations["vix-vendor-response"].sha256
        == oracle["input_sha256"]
    )
    (chart,) = json.loads(raw)["chart"]["result"]

    class ArchivedYahoo(YahooIndexProvider):
        def _chart(self, ticker, interval, **kwargs):
            assert (ticker, interval) == ("^VIX", "1m")
            return chart

    cutoff = datetime.fromisoformat(oracle["cutoff"])
    result = {"cutoff": cutoff, "archive_sha256": oracle["input_sha256"], "frames": {}}
    with tempfile.TemporaryDirectory(prefix="eliotbot-vix-historical-oracle-") as directory:
        settings = Settings(data={"us_index_feed": "yahoo-index"}, cache={"directory": directory})
        provider = ArchivedYahoo(settings.data, feed="yahoo-index")
        for timeframe in ("1m", "15m", "1d", "1w"):
            request = AnalysisRequest(
                symbol="VIX",
                timeframe=timeframe,
                session="native",
                mode="FROZEN_DATA_REPLAY",
                as_of=cutoff,
            )
            source = fetch_bundle(request, settings, provider=provider)
            last = source.raw_bars[-1]
            fields = [last.open, last.high, last.low, last.close]
            expected = oracle["frames"][timeframe]
            assert len(source.raw_bars) == expected["bars"] and fields == expected["last_ohlc"]
            assert len(source.native_index_boundary_points) == expected["boundary_points"]
            result["frames"][timeframe] = {
                "bars": len(source.raw_bars),
                "ohlc": fields,
                "last_raw_id": last.bar_id,
                "boundary_points": len(source.native_index_boundary_points),
            }
            if timeframe == "1m":
                for instant, state in (
                    ("2026-12-04T20:00:00Z", "PUBLISHED"),
                    ("2026-12-04T22:00:00Z", "OUTSIDE_PUBLICATION_WINDOW"),
                ):
                    actual, following = publication_reading(
                        source,
                        market=datetime.fromisoformat(instant),
                        receipt=None,
                        default_delay=0,
                    )
                    assert actual == state
                    result[instant] = {"state": actual, "next_at": following}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--historical-effects", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = {
        "mode": "FROZEN_DATA_REPLAY",
        "spy": _check_spy(args.manifest, args.historical_effects),
        "vix": _check_vix(args.manifest),
    }
    atomic_write(args.output, canonical_json(result | {"result_sha256": digest(result)}))
    print(args.output)


if __name__ == "__main__":
    main()
