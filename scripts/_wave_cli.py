"""Exercise the normal entry without changing the registered snapshot store."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.history import HistoryStore
from elliottwaver.util import atomic_write, canonical_json
from elliottwaver.visualization.brief_formatter import read_brief_report
from scripts._wave_board import read
from scripts.verify_multi_index import require, sha


def cli_cases(run, out, checking=False):
    seal = read(run / "manifest.json")
    index = {}
    for key in (*seal["policy"]["H1"], "cn-intraday"):
        case = seal["fixed"][key]["case"]
        request = case["request"]
        sid = case["source"]["snapshot_id"]
        base = run / "cli" / out.parents[1].name / sha(Path(__file__))[:16] / key
        cache = base / "cache"
        root = base / "reports"
        settings = yaml.safe_load((run / "replay.yaml").read_bytes())
        settings["cache"]["directory"] = str(cache)
        settings["output"]["directory"] = str(root)
        config = base / "config.yaml"
        capture = base / "terminal.txt"
        receipt = base / "receipt.json"
        args = [
            "-m",
            "elliottwaver",
            "brief",
            request["symbol"],
            "--config",
            str(config),
            "--offline",
            "--snapshot",
            sid,
            "--as-of",
            request["as_of"],
            "--timeframe",
            request["timeframe"],
        ]
        if request["timeframe"] == "1d":
            args += ["--end", request["bar_end_at"][:10]]
        if not checking and not receipt.exists():
            if not (cache / "snapshots" / sid).exists():
                shutil.copytree(run / "cache/snapshots" / sid, cache / "snapshots" / sid)
            atomic_write(config, yaml.safe_dump(settings))
            text = subprocess.check_output(
                [sys.executable, *args, "--details"],
                env={**os.environ, "COLUMNS": "160"},
                timeout=290,
            )
            atomic_write(capture, text)
            if key == "cn-000698-retention":
                result = subprocess.check_output(
                    [sys.executable, *args, "--json", "--format", "json"], timeout=290
                )
                atomic_write(base / "stdout.json", result)
        require(yaml.safe_load(config.read_bytes()) == settings, config)
        (path,) = root.glob("*/archive/brief/*/index.html")
        b, _ = read_brief_report(path.parent)
        require(
            b.mode == "FROZEN_DATA_REPLAY"
            and b.source_snapshot_id == sid
            and b.last_bar_id == case["signal_bar_id"],
            key,
        )
        store = SnapshotStore(cache)
        for snap in [sid, b.input_snapshot_id, *b.leg_review.sources]:
            store.load(snap)
        history = HistoryStore(cache, read_only=True)
        rows = history.query(b.symbol, limit=-1)
        require(len(rows) == 1 and history.load(rows[0]) == b, key)
        require(capture.stat().st_size and not (path.parent / "daily.html").exists(), key)
        if key in seal["policy"]["H1"]:
            old = read(run / "baseline" / f"{key}-6000" / "cell.json")
            require(
                b.wave_evidence.pool == len(old["rows"]) and "全池复核" in capture.read_text(), key
            )
        else:
            require(
                b.leg_review.context == "INTRADAY"
                and b.background
                and b.background.reading.market.last_end_at <= b.last_bar_end_at,
                key,
            )
        if key == "cn-000698-retention":
            require(read(base / "stdout.json")["brief_digest"] == b.brief_digest, key)
            for surface in (capture, path, path.with_name("report.md")):
                content = "".join(surface.read_text().split())
                for token in (
                    "第161名",
                    "1173.767",
                    "相等不算",
                    "1535.641",
                    "相等也算",
                    "b49570d35862f7731eb40dd7",
                    "b2863b7de14a9ea0aa4b7e1d",
                    "2026-11-2715:20CST",
                ):
                    require(token in content, (surface, token))
        record = dict(
            archive=b.brief_digest, args=args, terminal=sha(capture), file=str(path), page=sha(path)
        )
        if not checking and not receipt.exists():
            atomic_write(receipt, canonical_json(record))
        require(record == read(receipt), key)
        index[key] = record
        print("CLI", key, path, flush=True)
    return index
