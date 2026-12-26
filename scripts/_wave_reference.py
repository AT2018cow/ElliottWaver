"""Reproduce the CLI, timeframes and continuous chains under v1.3.0."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from elliottwaver.util import atomic_write, canonical_json, digest
from scripts import verify_multi_index as multi
from scripts.verify_multi_index import require, sha


def release_env(run):
    origin = run / "origin"
    return {
        **{k: v for k, v in os.environ.items() if not k.startswith("ELLIOTTWAVER_")},
        "PYTHONPATH": os.pathsep.join(map(str, [origin / "src", origin])),
    }


def release(run, *args):
    result = subprocess.run(
        [sys.executable, "-P", *args], env=release_env(run), cwd=run, capture_output=True, text=True
    )
    if result.returncode:
        raise RuntimeError(result.stderr[-2048:] + result.stdout[-2048:])
    return result.stdout


def validate_h2(run, seal):
    base = run / "baseline/H2"
    rows = {}
    for symbol in seal["policy"]["H2"]:
        data = json.loads((base / f"{symbol}.json").read_bytes())
        grid = [r for r in seal["H2"] if r["symbol"] == symbol]
        require(
            data["snapshot"] == grid[0]["snapshot"] and data["rows_sha256"] == digest(data["rows"]),
            symbol,
        )
        for row, slot in zip(data["rows"], grid, strict=True):
            require(
                row["day"] == slot["day"]
                and row["symbol"] == symbol
                and row["cutoff"] == slot["as_of"]
                and row["prefix_equal"],
                slot,
            )
            require([h["sessions"] for h in row["horizons"]] == [5, 20], slot)
            rows[symbol + "." + row["day"]] = row["digest"]
    require(len(rows) == 20, "H2 count")
    return rows


def verify_cli(run, seal, key):
    case = seal["fixed"][key]["case"]
    out = run / "baseline/cli" / key
    path = out / "command.json"
    req = case["request"]
    args = [
        "-m",
        "elliottwaver",
        "brief",
        req["symbol"],
        "--config",
        str(run / "replay.yaml"),
        "--offline",
        "--timeframe",
        "1d",
        "--details",
        "--snapshot",
        case["source"]["snapshot_id"],
        "--as-of",
        req["as_of"],
        "--end",
        req["bar_end_at"][:10],
        "--output-dir",
        str(out),
    ]
    if not path.exists():
        text = release(run, *args)
        atomic_write(out / "terminal.txt", text)
        atomic_write(path, canonical_json(args))
    require(json.loads(path.read_text()) == args, key)
    (file,) = out.glob("*/archive/brief/*/brief.json")
    b, _ = multi.read_brief_report(file.parent)
    cell = json.loads((run / "baseline" / f"{key}-6000" / "cell.json").read_bytes())
    require(b.last_bar_id == case["signal_bar_id"] and b.mode == "FROZEN_DATA_REPLAY", key)
    require(b.index_decision.competition.qualified_count == cell["counts"]["pool"], key)
    require(all(c.scenario_id == cell["rows"][c.original_rank - 1]["id"] for c in b.cards), key)
    require((out / "terminal.txt").stat().st_size > 0, "empty CLI")
    return dict(
        path=str(file.parent.relative_to(run)),
        digest=b.brief_digest,
        terminal=sha(out / "terminal.txt"),
    )


def old_multi(run):
    previous = Path("reports/audit-evidence/multi-index/20261219/review-f7wpr35x").resolve()
    data = json.loads((run / "inputs.json").read_bytes())
    for meta in data["M3"].values():
        meta["root"] = str(run / "cache")
    # The v1.3.0 release used these immutable M2 artifacts. Never credit a new replay.
    multi.check(previous, data)
    study = previous / "study/observations.json"
    freeze = run / "baseline/M2.json"
    if not freeze.exists():
        atomic_write(freeze, study.read_bytes())
    require(sha(freeze) == sha(study), "old M2 changed")
    return sha(freeze)


def run_reference(run, seal):
    h2 = run / "baseline/H2"
    if not (h2 / "summary.json").exists():
        print(
            release(
                run,
                "-m",
                "scripts.verify_index_decision_usability",
                "--cache",
                str(run / "cache"),
                "--archive-cache",
                str(run / "cache"),
                "--out",
                str(h2),
            ),
            flush=True,
        )
    result = {"H2": validate_h2(run, seal)}
    result["M2"] = old_multi(run)
    result["CLI"] = {}
    for key in seal["policy"]["H1"]:
        result["CLI"][key] = verify_cli(run, seal, key)
        print("CLI", key, flush=True)
    return result


def intraday_reference(run, seal):
    """Run the exact dual paths, then export the same frozen brief with charts."""
    base = run / "baseline/M3"
    data = json.loads((run / "inputs.json").read_bytes())
    for meta in data["M3"].values():
        meta["root"] = str(run / "cache")
    worker = str(Path(__file__).resolve().with_name("_wave_baseline.py"))
    if not (base / "minutes/evidence.json").exists():
        print(release(run, worker, str(run), "minutes", "dual"), flush=True)
    multi.check_minutes(base, data)
    results = {}
    for key in data["M3"]:
        witness = base / key / "size.json"
        if not witness.exists():
            print(release(run, worker, str(run), "minutes", key), flush=True)
        item = json.loads(witness.read_bytes())
        path = run / item["folder"]
        b, _ = multi.read_brief_report(path)
        require(item["signal"] == b.last_bar_id == seal["fixed"][key]["case"]["signal_bar_id"], key)
        require(item["sizes"] == {f.name: f.stat().st_size for f in path.iterdir()}, key)
        results[key] = item
    return results


def release_files(run, commit):
    """Check the unpacked imports against git objects, including unexpected source."""
    root = run / "origin"
    raw = subprocess.check_output(
        ["git", "ls-tree", "-rz", commit, "src", "scripts", "docs/protocols"]
    )
    paths = set()
    for entry in raw.decode().strip("\0").split("\0"):
        header, path = entry.split("\t", 1)
        paths.add(path)
        content = (root / path).read_bytes()
        obj = f"blob {len(content)}\0".encode() + content
        require(hashlib.sha1(obj, usedforsecurity=False).hexdigest() == header.split()[-1], path)
    require(
        all(p.relative_to(root).as_posix() in paths for p in root.rglob("*.py")),
        "extra Python module",
    )
    return hashlib.sha256(raw).hexdigest()


def legacy_reports(run):
    """Copy the five previously exercised SPY desk reports for offline revalidation."""
    import shutil

    root = Path("reports/audit-evidence/us23h-history/review-repair/desk")
    evidence = {}
    for variant in (
        "h1",
        "h1-no-regular",
        "h1-earlier-cropped-source",
        "h1-earlier-full-source",
        "h3-short",
    ):
        (path,) = (root / variant).glob("SPY/archive/brief/*/brief.json")
        folder = run / "originals" / path.parent
        if not folder.exists():
            shutil.copytree(path.parent, folder)
        brief, _ = multi.read_brief_report(folder)
        require(brief.symbol == "SPY" and brief.mode == "FROZEN_DATA_REPLAY", variant)
        require(sha(folder / "manifest.json") == sha(path.parent / "manifest.json"), variant)
        evidence[variant] = dict(
            path=str(folder.relative_to(run)),
            digest=brief.brief_digest,
            manifest=sha(folder / "manifest.json"),
            raw=brief.last_bar_id,
        )
    require(
        evidence["h1-earlier-cropped-source"]["raw"] == evidence["h1-earlier-full-source"]["raw"],
        "SPY physical prefix",
    )
    return evidence


def storage_registration(run):
    # Known dates from the two calendars, registered separately from the cleanup algorithm.
    # U.S. Labor Day is closed. Shanghai opens before New York on September 8.
    previous = Path("reports/audit-evidence/multi-index/20261219/final")
    fixtures = {}
    for size in (1, 5, 20):
        path = previous / f"fixture{size}.html"
        dest = run / "baseline/layout" / path.name
        if not dest.exists():
            atomic_write(dest, path.read_bytes())
        require(sha(path) == sha(dest) and dest.read_text().count("<article ") == size, size)
        fixtures[str(size)] = dict(sha=sha(dest), bytes=dest.stat().st_size)
    return dict(
        mode="SYNTHETIC_LAYOUT",
        previous_layout=fixtures,
        retention=[
            dict(
                cutoff="2025-09-08T01:29:59Z",
                CN=["09-01", "09-02", "09-03", "09-04", "09-05"],
                US=["08-29", "09-02", "09-03", "09-04", "09-05"],
            ),
            dict(
                cutoff="2025-09-08T01:30:00Z",
                CN=["09-02", "09-03", "09-04", "09-05", "09-08"],
                US=["08-29", "09-02", "09-03", "09-04", "09-05"],
            ),
            dict(
                cutoff="2025-09-08T13:30:00Z",
                CN=["09-02", "09-03", "09-04", "09-05", "09-08"],
                US=["09-02", "09-03", "09-04", "09-05", "09-08"],
            ),
        ],
    )
