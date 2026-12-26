"""Freeze offline wave decision inputs before inspecting labels."""

import argparse
import importlib.metadata
import json
import platform
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import yaml

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle
from elliottwaver.util import atomic_write, canonical_json
from scripts import verify_multi_index as multi
from scripts._search_usability_worker import _prefix
from scripts._wave_oracle import calendar_oracle, h1_oracle, maturity_grid
from scripts._wave_reference import (
    intraday_reference,
    legacy_reports,
    release_env,
    release_files,
    run_reference,
    storage_registration,
)
from scripts.verify_index_decision_usability import COHORTS
from scripts.verify_multi_index import require, sha

DOCS = Path("docs/protocols")
PLAN = Path("docs/WAVE_DECISION_EVIDENCE_IMPLEMENTATION_PLAN.md")


def month_grid(days, policy):
    year, month = map(int, policy["start"].split("-"))
    for i in range(policy["months"]):
        y, m = divmod(month - 1 + i, 12)
        key = f"{year + y:04}-{m + 1:02}"
        selected = [d for d in days if d.isoformat()[:7] == key][: policy["sessions_per_month"]]
        require(len(selected) == policy["sessions_per_month"], key)
        split = max((v, k) for k, v in policy["split_starts"].items() if v <= key)[1]
        for d in selected:
            yield d, split


def freeze_file(path, data):
    content = canonical_json(data)
    if path.exists():
        require(path.read_text() == content, f"Changed seal: {path}")
    else:
        atomic_write(path, content)


def isolate(run, root, sid):
    folder = run / "cache/snapshots" / sid
    orig = Path(root) / "snapshots" / sid
    if not folder.exists():
        shutil.copytree(orig, folder)
    require(sha(orig / "manifest.json") == sha(folder / "manifest.json"), sid)
    return SnapshotStore.read_archive(folder, sid)


def register(run, protocol):
    policy = json.loads(protocol.read_bytes())
    require(
        subprocess.check_output(["git", "rev-parse", "v1.3.0^{}"], text=True).strip()
        == policy["baseline"],
        "baseline",
    )
    run.mkdir(parents=True, exist_ok=True)
    if not (run / "start").exists():
        atomic_write(run / "start", datetime.now(UTC).isoformat())
    origin = run / "origin"
    if not origin.exists():
        archive = subprocess.check_output(
            ["git", "archive", policy["baseline"], "src", "scripts", "docs/protocols"]
        )
        origin.mkdir()
        subprocess.run(["tar", "-xf", "-", "-C", str(origin)], input=archive, check=True)
    release_files(run, policy["baseline"])
    multi.freeze(run)
    inputs = json.loads((run / "inputs.json").read_bytes())
    for row in inputs["M1"]:
        isolate(run, row["root"], row["snapshot"])
        path = Path(row["path"])
        dest = run / "originals" / path
        if not dest.exists():
            shutil.copytree(path, dest)
        multi.read_brief_report(dest, expected_digest=row["digest"])
        require(sha(dest / "issuance.json") == row["receipt"], dest)
    cases = json.loads((DOCS / "search-usability-baseline-v1.json").read_bytes())["cases"]
    seal = {}
    for key in policy["H1"] | policy["H3"]:
        (case,) = [c for c in cases if c["id"] == key]
        meta = case["source"]
        bundle = isolate(run, meta["root"], meta["snapshot_id"])
        prefix = _prefix(prepare_bundle(AnalysisRequest.model_validate(case["request"]), bundle))
        require(prefix["last_raw_id"] == case["signal_bar_id"], key)
        if key in policy["H3"]:
            require(
                [len(bundle.bars), prefix["bar_count"], len(prefix["gaps"])] == policy["H3"][key],
                key,
            )
        else:
            require(len(bundle.bars) == policy["H1"][key], key)
        seal[key] = dict(case=case, prefix=prefix)
    grids = {"H2": [], "H4": []}
    for symbol, (_, first, sid) in COHORTS.items():
        bundle = isolate(run, inputs["M2"][symbol]["root"], sid)
        require(len(bundle.bars) == policy["H2"][symbol], symbol)
        days = load_calendar(bundle.instrument, first, date(2026, 11, 30)).dates
        pairs = {r.session_date: (r, b) for r, b in zip(bundle.raw_bars, bundle.bars, strict=True)}
        for name, grid in (
            ("H2", [(d, "seen") for d in days if first <= d][:5]),
            ("H4", month_grid(days, policy["H4"])),
        ):
            for day, split in grid:
                raw, bar = pairs[day]
                require(raw.end_at == bar.end_at and bar.session_date == day, day)
                grids[name].append(
                    dict(
                        symbol=symbol,
                        day=day,
                        split=split,
                        snapshot=sid,
                        signal=raw.bar_id,
                        bar_end_at=raw.end_at,
                        as_of=max(raw.usable_at, bar.usable_at),
                    )
                )
    require([len(g) for g in grids.values()] == [20, 240], "grid")
    cfg = yaml.safe_load((DOCS / "search-usability-v091.yaml").read_bytes())
    cfg.update(
        cache={"directory": str((run / "cache").resolve())},
        output={"directory": str((run / "cli").resolve())},
    )
    atomic_write(run / "replay.yaml", yaml.safe_dump(cfg))
    freeze_file(
        run / "manifest.json",
        dict(
            t0=(run / "start").read_text().strip(),
            policy=policy,
            plan=sha(PLAN),
            multi=sha(run / "inputs.json"),
            config=sha(run / "replay.yaml"),
            fixed=seal,
            H5={k: sha(Path("docs/reviews") / (k + ".md")) for k in policy["H5"]},
            **grids,
        ),
    )
    print("H1 2 H2 20 H3 3 H4 240 H5 references", sha(run / "manifest.json"))


def baseline_inventory(run):
    roots = ["baseline", "originals"]
    files = [run / name for name in ("manifest.json", "inputs.json", "replay.yaml")]
    for name in roots:
        files.extend(
            f
            for f in (run / name).rglob("*")
            if f.is_file()
            and f.suffix in {".json", ".html", ".md", ".txt"}
            and "cache" not in f.relative_to(run).parts
        )
    files.extend((run / "cache/snapshots").glob("*/manifest.json"))
    return {str(p.relative_to(run)): sha(p) for p in sorted(files)}


def checkpoint(run):
    groups = {
        "H1": 4,
        "H2": 20,
        "H3": 3,
        "H4_horizon_inputs": 480,
        "H5_SPY": 5,
        "M1_reports": 10,
        "M2_reopened": 32,
        "M3": 3,
        "M4_registration": 1,
    }
    files = baseline_inventory(run)
    inputs = {
        f.name: sha(f)
        for f in [
            Path(__file__),
            Path("scripts/_wave_reference.py"),
            Path("scripts/_wave_oracle.py"),
            Path("scripts/_wave_baseline.py"),
            Path("tests/test_wave_decision_registration.py"),
        ]
    }
    versions = {
        n: importlib.metadata.version(n)
        for n in ("pydantic", "pyarrow", "plotly", "numpy", "pyyaml")
    }
    versions["python"] = platform.python_version()
    freeze_file(
        run / "baseline-seal.json",
        dict(files=files, tools=inputs, versions=versions, groups=groups),
    )
    if not (run / "checkpoint.json").exists():
        atomic_write(
            run / "checkpoint.json",
            canonical_json(dict(last="A", next="B", baseline=sha(run / "baseline-seal.json"))),
        )


def verify_baseline_files(run):
    expected = json.loads((run / "baseline-seal.json").read_bytes())
    current = baseline_inventory(run)
    if current != expected["files"]:
        raise ValueError(
            "baseline file change: "
            + str(
                sorted(
                    k
                    for k in current.keys() | expected["files"].keys()
                    if current.get(k) != expected["files"].get(k)
                )[:5]
            )
        )
    for folder in (run / "cache/snapshots").iterdir():
        if folder.is_dir() and str(folder.relative_to(run) / "manifest.json") in current:
            SnapshotStore.read_archive(folder, folder.name)


def baseline(args):
    run = args.run.resolve()
    seal = json.loads((run / "manifest.json").read_bytes())
    require(sha(run / "replay.yaml") == seal["config"], "settings")
    require(json.loads(args.protocol.read_bytes()) == seal["policy"], "policy")
    calendar_oracle(seal)
    if (run / "baseline-seal.json").exists():
        verify_baseline_files(run)
        require(args.resume, "sealed baseline requires --resume or fresh run")
    require(sha(run / "inputs.json") == seal["multi"] and sha(PLAN) == seal["plan"], "registration")
    result = {"release": release_files(run, seal["policy"]["baseline"])}
    worker = Path(__file__).resolve().with_name("_wave_baseline.py")
    cases = seal["policy"]["H1"]
    limits = seal["policy"]["limits"]
    require(args.case is None or args.case in cases, "case")
    require(args.limit is None or args.limit in limits, "limit")
    for key in cases:
        if args.case and args.case != key:
            continue
        for limit in limits:
            if args.limit and args.limit != limit:
                continue
            cell = run / "baseline" / f"{key}-{limit}" / "cell.json"
            if not args.resume or not cell.exists():
                subprocess.run(
                    [sys.executable, "-P", str(worker), str(run), key, str(limit)],
                    check=True,
                    env=release_env(run),
                    cwd=run,
                )
            data = json.loads(cell.read_bytes())
            require(data["signal"] == seal["fixed"][key]["case"]["signal_bar_id"], key)
            require(data["counts"]["pool"] == len(data["rows"]), key)
            for entry in data["paths"].values():
                path = run / entry["folder"]
                multi.read_brief_report(path)
                require(entry["sizes"] == {p.name: p.stat().st_size for p in path.iterdir()}, path)
            proof = {"sha": sha(cell), "counts": data["counts"]}
            if limit == 6000:
                sid = seal["fixed"][key]["case"]["source"]["snapshot_id"]
                bundle = SnapshotStore.read_archive(run / "cache/snapshots" / sid, sid)
                brief, _ = multi.read_brief_report(run / data["paths"]["default"]["folder"])
                proof["expected"] = h1_oracle(
                    bundle, data, brief, seal["policy"]["expectations"][brief.symbol]
                )
            result[cell.parent.name] = proof
            print(key, limit, data["counts"], sha(cell), flush=True)
    if args.case or args.limit:
        return
    freeze_file(run / "baseline/H1.json", result)
    freeze_file(run / "baseline/H4.json", maturity_grid(run, seal))
    result["H5"] = legacy_reports(run)
    result.update(run_reference(run, seal))
    result["H3"] = intraday_reference(run, seal)
    freeze_file(run / "baseline/verified.json", result)
    freeze_file(run / "baseline/storage.json", storage_registration(run))
    checkpoint(run)
    print("baseline validated", sha(run / "baseline/verified.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["register", "baseline", "check", "final"])
    parser.add_argument("--protocol", type=Path, default=DOCS / "wave-decision-evidence-v1.json")
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--case")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--batch", choices=["B", "C", "D", "E", "F", "G"])
    args = parser.parse_args()
    if args.action == "final" or (args.action == "check" and args.batch in {"F", "G"}):
        from scripts._wave_deliver import deliver

        require(
            args.case is None
            and (
                args.limit is None
                or (args.action == "check" and args.batch == "G" and args.limit == 1)
            ),
            "unexpected filter",
        )
        verify_baseline_files(args.run)
        return deliver(args, PLAN, final=args.action == "final")
    if args.action == "check":
        from scripts._wave_candidate import run_current

        require(args.batch in {"B", "C", "D", "E"}, "specify batch")
        verify_baseline_files(args.run)
        from scripts._wave_chain import run_chain

        if args.batch == "E":
            return run_chain(args)
        if args.batch == "D":
            from scripts._wave_legs import check_legs

            return check_legs(args)
        run_current(args)
        if args.case is None and args.limit is None:
            if args.batch == "B":
                run_chain(args)
            else:
                from scripts._wave_disagreements import verify_counterexample

                verify_counterexample(args.run.resolve())
        return
    if args.action == "baseline":
        return baseline(args)
    register(args.run, args.protocol)


if __name__ == "__main__":
    main()
