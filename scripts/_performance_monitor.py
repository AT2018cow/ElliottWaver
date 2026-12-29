"""Observe a serial offline worker on Linux, independently of the measured program."""

import os
import signal
import subprocess
from pathlib import Path


def resources(pid):
    totals = dict(rss_kib=0, processes=0, read_bytes=0, write_bytes=0, rchar=0, wchar=0)
    pending = [pid]
    while pending:
        root = Path("/proc") / str(pending.pop())
        try:
            for children in root.glob("task/*/children"):
                pending.extend(children.read_text().split())
            totals["processes"] += 1
            totals["rss_kib"] += (
                int((root / "statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
            )
            for line in (root / "io").read_text().splitlines():
                key, count = line.split(": ")
                if key in totals:
                    totals[key] += int(count)
        except (ProcessLookupError, FileNotFoundError, PermissionError):
            continue
    return totals


def monitor(args, **kwargs):
    # Forward a driver timeout to the separate worker group as well.
    def stop(signum, frame):
        raise SystemExit(128 + signum)

    old = signal.signal(signal.SIGTERM, stop)
    try:
        return _measure(args, **kwargs)
    finally:
        signal.signal(signal.SIGTERM, old)


def _measure(args, **kwargs):
    peak = {}
    with subprocess.Popen(args, **kwargs, start_new_session=True) as proc:
        try:
            while True:
                for key, cost in resources(proc.pid).items():
                    peak[key] = max(peak.get(key, 0), cost)
                if peak["rss_kib"] >= 3 * 1024**2:
                    raise MemoryError("worker group reached 3 GiB RSS")
                try:
                    status = proc.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    continue
                if status:
                    raise subprocess.CalledProcessError(status, args)
                return dict(sample_ms=200, peak=peak)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
