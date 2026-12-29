"""Supervise the four ordered 60-day chains, one bounded segment at a time."""

import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from verify_analysis_performance import ROOT, event, read, save, sha, tree, verify_environment

WINDOWS = {
    "000688.SH": ["07-24", "10-23", "11-20"],
    "000001.SH": ["08-03", "11-02", "11-30"],
    "SPX": ["07-29", "10-21", "11-18"],
    "NDX": ["08-06", "10-29", "11-27"],
}


def daily_attempts(out, *, recover=False):
    ledger = out / "attempts.jsonl"
    pending = {}
    passed = {}
    if not ledger.exists():
        return passed
    for line in ledger.read_text().splitlines():
        row = json.loads(line)
        if row.get("series") != "S5":
            continue
        key = row["attempt"]
        meta = {k: row[k] for k in ("series", "attempt", "case", "role")}
        if row["status"] == "RUNNING":
            pending[key] = meta
        elif pending.pop(key, None) != meta or row["status"] not in {"PASSED", "FAILED"}:
            raise ValueError("invalid daily attempt")
        elif row["status"] == "PASSED" and row["exit_code"] == 0:
            passed[key] = (row["role"], row["case"])
    for meta in pending.values():
        if not recover:
            raise ValueError("incomplete daily attempt")
        event(
            out,
            **meta,
            status="FAILED",
            exit_code=None,
            timeout=None,
            error="supervisor interrupted before terminal record",
        )
    return passed


def run_segment(out, role, root, n, cmd, env, lock):
    start = time.monotonic()
    meta = dict(series="S5", case=f"S5-{root.name}-{n}", role=role, attempt=uuid4().hex)
    event(out, **meta, status="RUNNING")
    code = None
    try:
        # Keep the supervisor lock alive until the worker group has stopped.
        proc = subprocess.run(cmd, env=env, cwd=root, pass_fds=(lock.fileno(),), check=True)
        code = proc.returncode
        stamp = dict(
            attempt=meta["attempt"], elapsed=time.monotonic() - start, files=artifacts(root, n)
        )
    except BaseException as exc:
        code = getattr(exc, "returncode", code)
        event(
            out,
            **meta,
            status="FAILED",
            elapsed=time.monotonic() - start,
            exit_code=code,
            timeout=code == 124 or isinstance(exc, subprocess.TimeoutExpired),
            error=f"{type(exc).__name__}: {exc}"[:600],
        )
        raise
    event(out, **meta, status="PASSED", elapsed=stamp["elapsed"], exit_code=code, timeout=False)
    return stamp


def chain(out, role, segments):
    if role not in ("reference", "candidate") or not out.is_relative_to(
        ROOT / "reports/audit-evidence/analysis-performance"
    ):
        raise ValueError("invalid location or role")
    src = out / "reference" if role == "reference" else ROOT
    manifest = read(out / "manifest.json")
    base = out / "cells" / role / "S5"
    base.mkdir(parents=True, exist_ok=True)
    with (out / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity = dict(
            environment=verify_environment(out),
            code=tree(src / "src"),
            script=sha(ROOT / "scripts/_performance_daily.py"),
            inputs=sha(out / "manifest.json"),
            role=role,
            windows=WINDOWS,
            python=sys.version,
        )
        if role == "reference" and identity["code"] != manifest["reference"]:
            raise ValueError("reference code changed")
        seal = base / "seal.json"
        if not seal.exists():
            save(seal, identity)
        if read(seal) != identity:
            raise ValueError("changed chain")
        passed = daily_attempts(out, recover=True)
        for sym in WINDOWS:
            root = base / sym
            root.mkdir(exist_ok=True)
            for n in range(5, 61, 5):
                stamp = root / f"segment-{n}.json"
                if stamp.exists():
                    info = read(stamp)
                    if passed.get(info["attempt"]) != (role, f"S5-{sym}-{n}") or info[
                        "files"
                    ] != artifacts(root, n):
                        raise ValueError("bad segment")
                    continue
                if segments < 1:
                    return
                env = {
                    **os.environ,
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONPATH": os.pathsep.join(map(str, [src / "src", src, ROOT / "scripts"])),
                }
                cmd = [
                    "timeout",
                    "-k",
                    "5s",
                    "900s",
                    "prlimit",
                    "--as=2684354560",
                    "--",
                    sys.executable,
                    "-m",
                    "_performance_daily",
                    src,
                    out / "inputs",
                    root,
                    sym,
                    str(n),
                ]
                save(stamp, run_segment(out, role, root, n, cmd, env, lock))
                segments -= 1


def artifacts(root, n):
    files = [root / f"day-{i:02d}.json" for i in range(n - 4, n + 1)]
    if n == 60:
        files.extend(root / "score" / f"{i:02d}-{h}.json" for i in range(1, 61) for h in (5, 20))
    return {str(p.relative_to(root)): sha(p) for p in files}


if __name__ == "__main__":
    chain(Path(sys.argv[1]).resolve(), sys.argv[2], int(sys.argv[3]))
