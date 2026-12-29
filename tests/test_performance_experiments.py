"""Process supervision and isolated installation ordering, never a live scheduler."""

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from scripts import _performance_parallel as probe


@pytest.mark.parametrize("failure", ["timeout", "killed"])
def test_join_reaps_a_failed_child(failure, tmp_path):
    job = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=tmp_path)
    try:
        if failure == "killed":
            job.kill()
        assert not probe.join(job, 0.02)
        assert job.returncode is not None
    finally:
        if job.poll() is None:
            job.kill()
            job.wait()
    assert not list(tmp_path.iterdir())


def test_reversed_completions_and_one_lost_output(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe, "memory_bound", lambda: tmp_path)
    (tmp_path / "memory.peak").write_text("1024")
    names = ["SPX", "NDX"]
    requests = {}
    for symbol in names:
        tape = demo_bundle(symbol)
        requests[symbol, "1d"] = tape, tape.as_of
    jobs = []

    class Job:
        def __init__(self, args, cwd, stdout):
            jobs.append(self)
            self.symbol = cwd.name
            self.done = len(jobs) == 2
            self.status = 0 if self.done else None
            # The faster request completes first but produced damaged data.
            stdout.write("corrupt")

        def wait(self, timeout=None):
            assert jobs[-1].done
            self.done = True
            self.status = self.status if self.status is not None else -9
            return self.status

        def poll(self):
            return self.status

        def kill(self):
            self.status = -9

    monkeypatch.setattr(probe.subprocess, "Popen", Job)
    probe.precompute(SimpleNamespace(origins=names), Settings(), tape.as_of, requests)
    assert all(x.done for x in jobs)
    results = json.loads((tmp_path / "dispatch.json").read_text())["results"]
    assert list(results) == names and set(results.values()) == {"cold"}
    assert not list(tmp_path.rglob("issuance.json"))
    assert not list(tmp_path.rglob("*.sqlite3"))
