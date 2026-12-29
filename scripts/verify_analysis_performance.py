"""Serial, offline performance acceptance driver. Run from the checkout root."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "reports/audit-evidence/wave-decision-evidence/run-001"
PLAN = ROOT / "docs/ANALYSIS_PERFORMANCE_IMPLEMENTATION_PLAN.md"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tree(folder):
    return {
        str(p.relative_to(folder)): sha(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


def read(path):
    return json.loads(path.read_bytes())


def environment():
    # The checkout changes between ablations. Its code is sealed separately.
    return dict(
        python=sys.version,
        platform=platform.platform(),
        dependencies=subprocess.check_output(
            [
                sys.executable,
                "-m",
                "pip",
                "--disable-pip-version-check",
                "freeze",
                "--local",
                "--exclude",
                "elliottwaver",
            ],
            text=True,
        ).splitlines(),
        settings={
            name: os.getenv(name)
            for name in (
                "OPENBLAS_NUM_THREADS",
                "OMP_NUM_THREADS",
                "MKL_NUM_THREADS",
                "POLARS_MAX_THREADS",
                "ARROW_NUM_THREADS",
                "MALLOC_ARENA_MAX",
                "ARROW_DEFAULT_MEMORY_POOL",
                "PYTHONNOUSERSITE",
                "PYTHONHASHSEED",
            )
        },
    )


def verify_environment(out):
    manifest = read(out / "manifest.json")
    active = environment()
    changed = [k for k, v in active.items() if manifest.get(k) != v]
    if changed or not __debug__:
        raise ValueError(
            f"benchmark environment changed ({changed}), restore it or freeze a new run"
        )
    return hashlib.sha256(json.dumps(active, sort_keys=True).encode()).hexdigest()


def freeze(out, baseline):
    if baseline != "v1.5.0":
        raise ValueError("expected v1.5.0")
    out.mkdir(parents=True, exist_ok=False)
    src = out / "reference"
    src.mkdir()
    with (out / "reference.tar").open("wb") as stream:
        subprocess.run(["git", "archive", baseline], stdout=stream, check=True)
    subprocess.run(["tar", "-xf", out / "reference.tar", "-C", src], check=True)
    inputs = out / "inputs"
    inputs.mkdir()
    for name in ["inputs.json", "manifest.json", "baseline-seal.json"]:
        shutil.copyfile(SOURCE / name, inputs / name)
    shutil.copytree(SOURCE / "cache/snapshots", inputs / "cache/snapshots")
    shutil.copyfile(PLAN, inputs / PLAN.name)
    reports = ROOT / "reports"
    cache = ROOT / ".cache/elliottwaver"
    if (cache / "history.sqlite3").is_file():
        # Copy the DB and committed WAL frames without creating a shared-memory
        # sidecar in the original directory. Reject concurrent modification.
        files = [cache / "history.sqlite3", cache / "history.sqlite3-wal"]
        before = {p: sha(p) for p in files if p.exists()}
        raw = out / "db-copy"
        raw.mkdir()
        for p in before:
            shutil.copyfile(p, raw / p.name)
        if before != {p: sha(p) for p in files if p.exists()}:
            raise ValueError("history changed during freeze")
        with (
            closing(sqlite3.connect(f"file:{raw}/history.sqlite3?mode=ro", uri=True)) as db,
            closing(sqlite3.connect(inputs / "history.sqlite3")) as dest,
        ):
            db.backup(dest)
            if dest.execute("pragma integrity_check").fetchone() != ("ok",):
                raise ValueError("invalid history")
        for folder in [reports / "multi", *reports.glob("*/archive/brief")]:
            if folder.is_dir():
                shutil.copytree(
                    folder, inputs / "reports" / folder.relative_to(reports), symlinks=True
                )
        shutil.copytree(cache / "snapshots", inputs / "live/snapshots", symlinks=True)
    if any(p.is_symlink() for p in inputs.rglob("*")):
        raise ValueError("linked input")
    save(
        out / "manifest.json",
        dict(
            baseline=baseline,
            commit=subprocess.check_output(
                ["git", "rev-parse", baseline + "^{commit}"], text=True
            ).strip(),
            **environment(),
            inputs=tree(inputs),
            reference=tree(src / "src"),
        ),
    )
    print("Frozen", out, flush=True)


def legacy_inventory(out):
    # Bind legacy inputs by the checksums already in the signed-off baseline,
    # without modifying the original frozen directory or the daily chain seal.
    registered = read(out / "inputs/baseline-seal.json")["files"]
    root = out / "oracle/legacy"
    for name, expected in registered.items():
        dest = out / "inputs" / name
        if not dest.is_file():
            dest = root / name
            if not dest.resolve().is_relative_to(root):
                raise ValueError("invalid archive path")
            if not dest.exists():
                src = SOURCE / name
                if sha(src) != expected:
                    raise ValueError((name, "original changed"))
                dest.parent.mkdir(parents=True, exist_ok=True)
                temp = dest.with_suffix(".tmp")
                shutil.copyfile(src, temp)
                os.replace(temp, dest)
        if sha(dest) != expected:
            raise ValueError((name, "invalid legacy evidence"))
    return len(registered)


def register(out):
    from _performance_cases import registry

    manifest = read(out / "manifest.json")
    if manifest["inputs"] != tree(out / "inputs") or manifest["reference"] != tree(
        out / "reference/src"
    ):
        raise ValueError("frozen inputs changed")
    data = registry(out / "inputs")
    data["legacy_files"] = legacy_inventory(out)
    data["manifest"] = sha(out / "manifest.json")
    data["fixture_inputs"] = tree(out / "reference/tests")
    data["reference_scripts"] = tree(out / "reference/scripts")
    path = out / "oracle/grid.json"
    if not path.exists():
        save(path, data)
    if data != read(path):
        raise ValueError("grid changed")
    return data


def source_dir(out, role):
    if role == "reference":
        return out / "reference"
    if role == "candidate":
        return ROOT
    return out / "stages" / role


def worker(out, role, case, dest, spec, *, fact_root=None, switches=None):
    source = source_dir(out, role)
    dest.mkdir(parents=True, exist_ok=False)
    save(dest / "spec.json", spec)
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.pathsep.join(map(str, [source / "src", source, ROOT / "scripts"])),
    }
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONOPTIMIZE"):
        env.pop(key, None)
    for k in list(env):
        if k.startswith("ELLIOTTWAVER_PERF_"):
            del env[k]
    if fact_root is not None:
        if not fact_root.resolve().is_relative_to(out):
            raise ValueError("invalid computation cache")
        env["ELLIOTTWAVER_PERF_FACT_ROOT"] = str(fact_root)
    if switches:
        env["ELLIOTTWAVER_PERF_VARIANTS"] = ",".join(switches)
    from _performance_monitor import monitor

    with (dest / "worker.log").open("w") as stream:
        costs = monitor(
            [
                "timeout",
                "-k",
                "5s",
                "850s",
                "prlimit",
                "--as=2684354560",
                "--",
                sys.executable,
                "-m",
                "_performance_parallel"
                if role == "F-dual"
                else "_performance_cached"
                if (source / "src/elliottwaver/analysis_cache.py").exists()
                else "_performance_worker",
                source,
                out / "inputs",
                case,
                dest,
            ],
            env=env,
            cwd=dest,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
    save(dest / "resources.json", costs)


def event(out, **record):
    import time

    with (out / "attempts.jsonl").open("a") as stream:
        stream.write(json.dumps(dict(timestamp=time.time(), **record), sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def identity(out, role):
    src = source_dir(out, role)
    return {
        **(
            {"redirect": sha(ROOT / "scripts/_performance_cached.py")}
            if (src / "src/elliottwaver/analysis_cache.py").exists()
            else {}
        ),
        **(
            {"dispatch": sha(ROOT / "scripts/_performance_parallel.py")} if role == "F-dual" else {}
        ),
        "role": role,
        "environment": verify_environment(out),
        "code": tree(src / "src"),
        "grid": sha(out / "oracle/grid.json"),
        "python": sys.version,
        "worker": sha(ROOT / "scripts/_performance_worker.py"),
        "live": sha(ROOT / "scripts/_performance_live.py"),
        "cases": sha(ROOT / "scripts/_performance_cases.py"),
        "fixtures": sha(ROOT / "scripts/_performance_faults.py"),
        "history": sha(ROOT / "scripts/_performance_history.py"),
    }


def inspect_cell(out, case, role, spec, folder, expected):
    from _performance_check import evidence

    stamp = read(folder / "complete.json")
    if stamp["identity"] != expected or stamp["case"] != case:
        raise ValueError(("stale measurement", case))
    dest = folder / stamp["attempt"]
    if dest.resolve().parent != folder.resolve() or tree(dest) != stamp["files"]:
        raise ValueError(("missing or changed evidence", case))
    facts = evidence(out / "inputs", case, dest, spec)
    if role == "candidate":
        ref = out / "cells/reference" / case
        baseline = read(ref / read(ref / "complete.json")["attempt"] / "result.json")["facts"]
        if baseline != facts:
            save(out / "diffs" / (case + ".json"), dict(baseline=baseline, actual=facts))
            raise ValueError(("candidate divergence", case))
    return facts


def run_case(out, case, role, spec, folder, key):
    from time import monotonic

    from _performance_check import evidence

    attempt = f"attempt-{len(list(folder.glob('attempt-*'))) + 1:04d}"
    dest = folder / attempt
    meta = dict(case=case, role=role, attempt=attempt)
    event(out, **meta, status="RUNNING")
    start = monotonic()
    try:
        facts = out / "fact-cache" / role / spec["key"] if spec.get("arm") == "advance" else None
        if role == "E-prefix":
            from _performance_stages import inherit_prefix

            facts = inherit_prefix(out, case, spec, role, folder / ("cache-" + attempt))
        worker(out, role, case, dest, spec, fact_root=facts)
        if role == "E-prefix":
            facts.rename(dest / "cache-advance")

        elapsed = monotonic() - start
        evidence(out / "inputs", case, dest, spec)
        save(
            folder / "complete.json", dict(**meta, identity=key, elapsed=elapsed, files=tree(dest))
        )
        value = inspect_cell(out, case, role, spec, folder, key)
    except BaseException as e:
        event(out, **meta, status="FAILED", reason=str(e)[:800])
        if (folder / "complete.json").exists():
            (folder / "complete.json").rename(folder / (attempt + "-rejected.json"))
        raise
    event(out, **meta, status="PASSED", elapsed=elapsed)
    print(role, case, round(elapsed, 2), flush=True)
    return value


def series(out, role, grid, limit, check):
    from _performance_check import reject_corruptions, verify_days

    key = identity(out, role)
    result = {}
    for case in grid["order"]:
        spec = grid["cases"][case]
        folder = out / "cells" / role / case
        if (folder / "complete.json").exists() or check:
            facts = inspect_cell(out, case, role, spec, folder, key)
        elif limit > 0:
            facts = run_case(out, case, role, spec, folder, key)
            limit -= 1
        else:
            print("remaining", len(grid["order"]) - len(result), "next", case)
            return
        result[case] = facts
        if spec.get("arm") in ("full", "advance"):
            ref = result[case.rsplit("-", 1)[0] + "-physical"]
            fields = (
                "input",
                "signal",
                "signal_id",
                "pool",
                "proof",
                "background",
                "status",
                "cutoff",
                "gaps",
                "rows",
            )
            diff = [k for k in fields if ref[k] != facts[k]]
            if diff:
                save(
                    out / "diffs" / (case + ".json"),
                    dict(fields=diff, physical=ref, observed=facts),
                )
                raise ValueError((case, diff))
        if not check:
            save(
                out / "checkpoint.json",
                dict(last=case, verified=len(result), total=len(grid["order"]), role=role),
            )
    days = verify_days(out, role)
    path = out / "summaries" / role / "grid-results.json"
    rejected = {}
    for case in ("S1-cn-daily", "S1-cn-intraday"):
        folder = out / "cells" / role / case
        dest = folder / read(folder / "complete.json")["attempt"]
        rejected[case] = reject_corruptions(out / "inputs", case, dest, grid["cases"][case])
    summary = dict(daily=days, cases=result, rejected=rejected)
    if check and read(path) != summary:
        raise ValueError("grid summary mismatch")
    if not check:
        save(path, summary)
    print(role, "grid", len(result), days)
    return limit


def main():
    import fcntl

    sys.path.append(str(ROOT))
    from _performance_cases import registry

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("freeze").add_argument("--baseline", required=True)
    sub.add_parser("smoke").add_argument("--case", required=True)
    run = sub.add_parser("run")
    run.add_argument("--stage", required=True, choices=list("ABCDEFG"))
    run.add_argument("--resume", action="store_true")
    run.add_argument("--max-cells", type=int, default=5)
    check = sub.add_parser("check")
    target = check.add_mutually_exclusive_group(required=True)
    target.add_argument("--stage", choices=list("ABCDEFG"))
    target.add_argument("--all", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    if not out.is_relative_to(ROOT / "reports/audit-evidence/analysis-performance"):
        parser.error("choose a dedicated analysis-performance evidence directory")
    if args.action == "freeze":
        freeze(out, args.baseline)
        register(out)
        return
    verify_environment(out)
    if args.action == "run":
        if args.max_cells < 1:
            parser.error("positive segment limit required")
        if args.stage in ("A", "G"):
            from _performance_chain import chain

            role = "reference" if args.stage == "A" else "candidate"
            days = out / "cells" / role / "S5"
            missing = 48 - len(list(days.glob("*/segment-*.json")))
            if missing:
                chain(out, role, min(missing, args.max_cells))
                return
    with (out / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "smoke":
            cases = registry(out / "inputs")["cases"]
            if args.case not in cases:
                parser.error("unregistered case")
            dest = out / "smoke" / args.case
            if dest.exists():
                import tempfile

                dest = Path(tempfile.mkdtemp(dir=out / "smoke")) / args.case
            worker(out, "reference", args.case, dest, cases[args.case])
            from _performance_check import evidence

            print(evidence(out / "inputs", args.case, dest, cases[args.case]))
            return
        grid = register(out)
        from _performance_stages import ablate
        from _performance_timing import timing

        checking = args.action == "check"
        limit = getattr(args, "max_cells", 0)
        for stage in "ABCDEFG" if getattr(args, "all", False) else args.stage:
            if stage in ("A", "G"):
                role = "reference" if stage == "A" else "candidate"
                remaining = series(out, role, grid, limit, checking)
                if remaining is None:
                    return
                if not timing(
                    out, grid, remaining, checking, study="noise" if stage == "A" else "final"
                ):
                    return
                if stage == "G":
                    from _performance_acceptance import finalize

                    finalize(out, grid, checking)
                print(stage, "verified", flush=True)
            else:
                ablate(out, grid, stage, checking, limit)


if __name__ == "__main__":
    main()
