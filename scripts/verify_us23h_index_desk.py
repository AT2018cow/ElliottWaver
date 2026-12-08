"""Verify native indices and independent tools via the normal offline CLI."""

import argparse
import json
from pathlib import Path

from typer.testing import CliRunner

from elliottwaver.cli.main import app
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.util import atomic_write, canonical_json, package_source_digest
from scripts.evaluate_us23h_history import HistoricalStudy, _sha, _validate_snapshot


def run(manifest: Path, output: Path):
    study = HistoricalStudy.model_validate_json(manifest.read_bytes())
    rows = {r.id: r for r in study.rows}
    archives = SnapshotStore(manifest.parent / study.snapshot_store)
    local = SnapshotStore(output / "cache")
    for name in ("spx-regular", "spy-exchange-15m", "vix-native"):
        row = rows[name]
        assert (
            _sha(archives.root / "snapshots" / row.snapshot_id / "manifest.json")
            == row.snapshot_manifest_sha256
        )
        bundle = archives.load(row.snapshot_id)
        _validate_snapshot(row, bundle, study.market_through)
        local.save(bundle)
    config = output / "replay.yaml"
    atomic_write(
        config,
        f"analysis:\n  engine_profile: classical_v1\nsearch:\n  max_expansions: 7000\noutput:\n  directory: {output / 'reports'}\ncache:\n  directory: {local.root}\n",
    )
    runner = CliRunner()
    receipts = {}

    def brief(name, snapshot, cutoff, *opts):
        row = rows[snapshot]
        args = [
            "brief",
            row.symbol,
            "--offline",
            "--snapshot",
            row.snapshot_id,
            "--timeframe",
            row.timeframe,
            "--as-of",
            cutoff,
            "--config",
            str(config),
            "--json",
            "--format",
            "md,html",
            *opts,
        ]
        result = runner.invoke(app, args)
        assert result.exit_code in {0, 3}, (result.output, result.exception)
        payload = json.loads(result.output)
        receipts[name] = payload
        atomic_write(output / f"{name}.json", canonical_json(payload))
        return payload["us_index_desk"]

    freeze = "2026-12-07T08:36:01Z"
    paired = brief(
        "spx-and-spy",
        "spx-regular",
        freeze,
        "--night-tool-snapshot",
        rows["spy-exchange-15m"].snapshot_id,
    )
    native = brief("vix-at-common-cutoff", "vix-native", freeze)
    outside = brief("vix-outside-window", "vix-native", "2026-12-04T22:00:00Z")
    assert (paired["native"]["market_at"], paired["native"]["unit"], paired["native"]["value"]) == (
        "2026-12-04T21:00:00Z",
        "INDEX_POINTS",
        7297.06982421875,
    )
    assert (paired["tool"]["symbol"], paired["tool"]["market_at"], paired["tool"]["unit"]) == (
        "SPY",
        "2026-12-07T08:15:00Z",
        "USD",
    )
    assert paired["native_publication"] == "REGULAR_FEED_ONLY"
    assert native["native_publication"] == "PUBLISHED"
    assert (
        native["native"]["symbol"] == "VIX"
        and native["native"]["market_at"] == "2026-12-07T08:16:00Z"
    )
    assert native["tool_state"] == "NOT_CONFIGURED"
    assert outside["native_publication"] == "OUTSIDE_PUBLICATION_WINDOW"
    history = runner.invoke(app, ["history", "SPX", "--config", str(config), "--json"])
    assert history.exit_code == 0, history.output
    item = next(
        row
        for row in json.loads(history.output)
        if row["brief_digest"] == receipts["spx-and-spy"]["brief_digest"]
    )
    assert item["us_index_desk"]["tool"]["observation_id"] == paired["tool"]["observation_id"]
    path = Path(item["path"])
    if path.is_dir():
        path /= "brief.json"
    mismatch = runner.invoke(
        app,
        [
            "settle",
            str(path),
            "--cache-root",
            str(local.root),
            "--snapshot",
            rows["spy-exchange-15m"].snapshot_id,
            "--json",
        ],
    )
    assert mismatch.exit_code != 0 and "SETTLEMENT_SOURCE_MISMATCH" in mismatch.output, (
        mismatch.output
    )
    md = path.with_name("report.md").read_text()
    html = path.with_name("index.html").read_text()
    for rendered in (md, html, (output / "reports" / "SPX" / "index.html").read_text()):
        assert "独立夜盘参考" in rendered and "SPY" in rendered and "SPX" in rendered
    summary = output / "summary.json"
    atomic_write(
        summary,
        canonical_json(
            {
                "mode": "FROZEN_DATA_REPLAY",
                "package_sha256": package_source_digest(),
                "manifest_sha256": _sha(manifest),
                "desk_readings": {name: p["us_index_desk"] for name, p in receipts.items()},
                "archived_history_matches": True,
                "cross_settlement": "SETTLEMENT_SOURCE_MISMATCH",
            }
        ),
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(run(args.manifest.resolve(), args.output_dir.resolve()))
