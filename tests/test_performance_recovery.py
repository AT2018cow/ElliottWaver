"""Small, offline checks for the performance supervisor and daily recovery."""

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return SimpleNamespace(
        **{
            name: importlib.import_module(module)
            for name, module in {
                "driver": "verify_analysis_performance",
                "daily": "_performance_daily",
                "chain": "_performance_chain",
                "acceptance": "_performance_acceptance",
            }.items()
        }
    )


@pytest.mark.parametrize("after_save", [False, True])
def test_resume_after_retention(tmp_path, tools, monkeypatch, after_save):
    d = tools.daily
    bars = [SimpleNamespace(bar_id=i) for i in range(82)]
    monkeypatch.setattr(d, "material", lambda *_: SimpleNamespace(bars=bars))
    monkeypatch.setattr(d, "prefix", lambda b, n: n)
    calls = []

    def step(folder, n, s, prior):
        folder.mkdir(exist_ok=True)
        assert len(prior) == n - 1
        assert len(list(folder.glob("report*"))) == min(n - 1, 5)
        calls.append(n)
        (folder / f"report{n}").touch()
        if n > 5:
            (folder / f"report{n - 5}").unlink()
        (folder / "history").write_text(str(n))
        return dict(day=n, signal=n)

    monkeypatch.setattr(d, "step", step)
    save = d.save

    def crash(path, data):
        if path.name == "day-06.json":
            if after_save:
                save(path, data)
            raise InterruptedError
        save(path, data)

    monkeypatch.setattr(d, "save", crash)
    with pytest.raises(InterruptedError):
        d.segment(None, tmp_path, "SPX", 6)
    monkeypatch.setattr(d, "save", save)
    d.segment(None, tmp_path, "SPX", 7)
    assert calls.count(6) == (1 if after_save else 2)
    assert (tmp_path / "five/history").read_text() == "7"
    assert not (tmp_path / "pending").exists()


@pytest.mark.parametrize("field", ["dependencies", "platform", "settings", "python"])
def test_environment_drift_rejects_timing_and_daily_resume(tools, tmp_path, monkeypatch, field):
    driver, chain = tools.driver, tools.chain
    monkeypatch.setattr(chain, "ROOT", tmp_path)
    out = tmp_path / "reports/audit-evidence/analysis-performance/probe"
    out.mkdir(parents=True)
    monkeypatch.setattr(driver.subprocess, "check_output", lambda *a, **kw: "numpy==1\n")
    active = driver.environment()
    driver.save(out / "manifest.json", active)
    driver.verify_environment(out)
    if field == "dependencies":
        monkeypatch.setattr(driver.subprocess, "check_output", lambda *a, **kw: "numpy==2\n")
    elif field == "settings":
        monkeypatch.setenv("OMP_NUM_THREADS", "999")
    else:
        driver.save(out / "manifest.json", {**active, field: "different"})
    with pytest.raises(ValueError, match="environment changed"):
        driver.identity(out, "reference")
    with pytest.raises(ValueError, match="environment changed"):
        chain.chain(out, "candidate", 1)
    assert not (out / "attempts.jsonl").exists()


@pytest.mark.parametrize("code", [124, 17])
def test_daily_failed_attempt_survives_success(tools, tmp_path, code):
    chain = tools.chain
    root = tmp_path / "SPX"
    root.mkdir()
    for n in range(1, 6):
        (root / f"day-{n:02d}.json").write_text("{}")
    with (tmp_path / "worker.lock").open("a") as lock:

        def run(rc):
            return chain.run_segment(
                tmp_path,
                "candidate",
                root,
                5,
                [sys.executable, "-c", f"raise SystemExit({rc})"],
                {},
                lock,
            )

        with pytest.raises(subprocess.CalledProcessError):
            run(code)
        stamp = run(0)
    events = [json.loads(line) for line in (tmp_path / "attempts.jsonl").read_text().splitlines()]
    assert [e["status"] for e in events] == ["RUNNING", "FAILED", "RUNNING", "PASSED"]
    assert events[1]["exit_code"] == code
    assert events[1]["timeout"] == (code == 124)
    assert chain.daily_attempts(tmp_path) == {stamp["attempt"]: ("candidate", "S5-SPX-5")}
    assert f"退出码 {code}" in tools.acceptance.markdown(dict(timing={}, failures=[events[1]]))


def test_abandoned_attempt_is_recorded_once(tools, tmp_path):
    tools.driver.event(
        tmp_path, series="S5", role="reference", case="S5-SPX-5", attempt="a", status="RUNNING"
    )
    with pytest.raises(ValueError, match="incomplete"):
        tools.chain.daily_attempts(tmp_path)
    for _ in range(2):
        assert tools.chain.daily_attempts(tmp_path, recover=True) == {}
    events = (tmp_path / "attempts.jsonl").read_text().splitlines()
    assert len(events) == 2 and json.loads(events[-1])["status"] == "FAILED"
