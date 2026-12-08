"""Exercise the normal U.S. brief with registered historical sources and a physical cut."""

import argparse
import os
import shutil
from pathlib import Path

from typer.testing import CliRunner

from elliottwaver.cli.main import app
from elliottwaver.data.periods import available_pairs
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.util import atomic_write, canonical_json
from elliottwaver.visualization.brief_formatter import read_brief_report
from scripts.evaluate_us23h_history import HistoricalStudy, _sha, _validate_snapshot


def physical_prefix(source, cutoff):
    pairs = available_pairs(source.bars, source.raw_bars, cutoff)
    adj, raw = zip(*pairs, strict=True)
    daily = available_pairs(source.daily_context, source.raw_daily_context, cutoff)
    daily, raw_daily = zip(*daily, strict=True) if daily else ((), ())
    halts = tuple(row for row in source.us_halts if row.known_at <= cutoff)
    halt_ids = {row.evidence_id for row in halts}
    empty = tuple(
        item
        for item in source.no_trade_intervals
        if item.available_at <= cutoff and set(item.halt_evidence_ids) <= halt_ids
    )
    tail = max(raw[-1].start_at, empty[-1].start_at) if empty else raw[-1].start_at
    return MarketDataBundle.model_validate(
        source.model_dump()
        | {
            "bars": adj,
            "raw_bars": raw,
            "as_of": cutoff,
            "daily_context": daily,
            "raw_daily_context": raw_daily,
            "no_trade_intervals": empty,
            "us_halts": halts,
            "auxiliary": tuple(bar for bar in source.auxiliary if bar.usable_at <= cutoff),
            "factors": tuple(
                f
                for f in source.factors
                if f.effective_date <= raw[-1].session_date
                and (f.known_at is None or f.known_at <= cutoff)
            ),
            "expected_bar_starts": tuple(ts for ts in source.expected_bar_starts if ts <= tail),
            "us_official_closes": tuple(
                row for row in source.us_official_closes if row.observed_at <= cutoff
            ),
            "native_index_boundary_points": tuple(
                row for row in source.native_index_boundary_points if row.observed_at <= cutoff
            ),
        }
    )


def _signature(brief: Brief):
    desk = brief.us_equity_desk
    assert desk is not None
    return {
        "last_bar": brief.last_bar_id,
        "status": brief.status,
        "periods": [
            period.model_dump(mode="json", exclude={"source_snapshot_id", "input_snapshot_id"})
            for period in desk.periods
        ],
        "overnight": desk.overnight,
        "cards": [card.model_dump(mode="json") for card in brief.cards],
    }


def run(manifest: Path, output: Path):
    study = HistoricalStudy.model_validate_json(manifest.read_bytes())
    rows = {row.id: row for row in study.rows}
    origin = SnapshotStore(manifest.parent / study.snapshot_store)
    output = output.resolve()
    assert not output.exists(), "use a fresh isolated output directory"
    cache = output / "cache"
    keep = SnapshotStore(cache)
    sources = {}
    for key in ("spy-night-contiguous", "spy-vendor-daily", "spy-exchange-15m"):
        item = rows[key]
        archived = origin.root / "snapshots" / item.snapshot_id
        assert _sha(archived / "manifest.json") == item.snapshot_manifest_sha256
        source = origin.load(item.snapshot_id)
        _validate_snapshot(item, source, study.market_through)
        shutil.copytree(archived, cache / "snapshots" / item.snapshot_id, copy_function=os.link)
        sources[key] = source
    cutoff = rows["spy-night-contiguous"].market_cutoff
    earlier = cutoff.replace(hour=9, minute=2, second=0, microsecond=0)
    h1 = sources["spy-night-contiguous"]
    physical = physical_prefix(h1, earlier)
    cropped_id = keep.save(physical)
    assert len(physical.raw_bars) < len(h1.raw_bars)
    assert len(physical.no_trade_intervals) < len(h1.no_trade_intervals)
    configs = (manifest.parent / study.config).read_text().split("cache:", 1)[0]
    config = output / "replay.yaml"
    config.write_text(configs + f"cache:\n  directory: {cache}\n")
    regular = rows["spy-vendor-daily"].snapshot_id

    def publish(label, snapshot, as_of, *, reference=True, expected=0):
        dest = output / label
        args = [
            "brief",
            "SPY",
            "--offline",
            "--snapshot",
            snapshot,
            "--as-of",
            as_of.isoformat(),
            "--config",
            str(config),
            "--output-dir",
            str(dest),
            "--format",
            "md,html",
        ]
        if reference:
            args += ["--regular-snapshot", regular]
        result = CliRunner().invoke(app, args, catch_exceptions=False)
        atomic_write(output / f"{label}.txt", result.output)
        assert result.exit_code == expected, result.output
        (archive,) = (dest / "SPY" / "archive" / "brief").iterdir()
        brief = read_brief_report(archive)[0]
        for period in brief.us_equity_desk.periods:
            if period.input_snapshot_id is not None:
                prepared = keep.load(period.input_snapshot_id)
                assert prepared.timeframe == period.timeframe
                if period.last_raw_bar_id is not None:
                    assert prepared.raw_bars[-1].bar_id == period.last_raw_bar_id
            if period.source_snapshot_id is not None:
                assert (
                    keep.load(period.source_snapshot_id).instrument.instrument_id
                    == period.instrument_id
                )
        return brief, archive

    full, archive = publish("h1", h1.snapshot_id, cutoff)
    short, _ = publish(
        "h3-short",
        rows["spy-exchange-15m"].snapshot_id,
        rows["spy-exchange-15m"].market_cutoff,
        expected=3,
    )
    absent, _ = publish("h1-no-regular", h1.snapshot_id, cutoff, reference=False)
    original, _ = publish("h1-earlier-full-source", h1.snapshot_id, earlier)
    cropped, _ = publish("h1-earlier-cropped-source", cropped_id, earlier)
    assert _signature(original) == _signature(cropped)
    periods = {(p.scope, p.timeframe): p for p in full.us_equity_desk.periods}
    assert periods["EXCHANGE_23H", "1m"].count == 72
    assert periods["EXCHANGE_23H", "1m"].last_raw_bar_id == "e189c2cf3e183b6ac3084ba3"
    assert periods["EXCHANGE_23H", "5m"].state == "INSUFFICIENT_DATA"
    assert next(p for p in short.us_equity_desk.periods if p.timeframe == "15m").count == 8
    assert all(
        p.state == "UNAVAILABLE" for p in absent.us_equity_desk.periods if p.scope == "REGULAR"
    )
    assert absent.last_bar_id == full.last_bar_id
    assert full.us_equity_desk.overnight.state == "PRIOR_UNAVAILABLE"
    for path in (archive / "report.md", archive / "index.html", output / "h1.txt"):
        for witness in ("730.2", "754.37", "727.84", "没有夜盘开场前可核的同口径判断"):
            assert witness in path.read_text(), (witness, path)
    atomic_write(
        output / "summary.json",
        canonical_json(
            {
                "mode": "FROZEN_DATA_REPLAY",
                "manifest_sha256": _sha(manifest),
                "sources": {key: source.snapshot_id for key, source in sources.items()},
                "full_market_cutoff": cutoff,
                "physical_market_cutoff": earlier,
                "physical_future_prices_deleted": len(h1.raw_bars) - len(physical.raw_bars),
                "physical_future_empty_proofs_deleted": len(h1.no_trade_intervals)
                - len(physical.no_trade_intervals),
                "full": _signature(full),
                "short": _signature(short),
                "physical": _signature(cropped),
                "published": 5,
                "physical_prefix_equal": True,
            }
        ),
    )
    return output / "summary.json"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    arguments = parser.parse_args()
    print(run(arguments.manifest.resolve(), arguments.output_dir))
