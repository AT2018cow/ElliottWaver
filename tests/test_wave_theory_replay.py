import copy
import hashlib
import json
import sys
from pathlib import Path
from subprocess import TimeoutExpired
from types import SimpleNamespace

import pytest

from elliottwaver.data.demo import demo_bundle
from elliottwaver.evaluation.theory_grid import load_theory_grid, read_sealed_grid
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle
from scripts import replay_frozen_wave_theory as replay
from scripts import wave_theory_blind as blind
from scripts._wave_theory_replay_worker import _brief_cutoffs, _verify_signal
from scripts.replay_frozen_wave_theory import summarize

PROTOCOLS = Path(__file__).resolve().parents[1] / "docs/protocols"


def _complete_perf_rows():
    metrics = {
        "signal_bar_id": "original",
        "prepared_signal_bar_id": "prepared",
        "status": "OK",
        "scenarios": 1,
        "verified_depth": 1,
        "truncated": False,
        "brief_status": "OK",
        "brief_periods": {"weekly": None, "background": None},
        "brief_verified_depth": 1,
        "brief_truncated": False,
        "brief_cutoff_parts": [],
        "cards": 1,
        "analysis_s": 1.0,
        "brief_s": 2.0,
        "publish_s": 3.0,
        "read_back_s": 0.1,
        "peak_rss_mib": 90.0,
        "expansions": 345,
    }
    worker = {
        "outcome": "RECORDED",
        "rounds": [dict(metrics) for _ in range(3)],
        "cold": dict(metrics, publish_s=None, read_back_s=None),
        "prefix_snapshot_id": "same-prefix",
    }
    return [
        {
            "slot": {"sample": f"group-{index}", "signal_bar_id": "original"},
            "outcome": "PAIRED",
            "baseline": copy.deepcopy(worker),
            "candidate": copy.deepcopy(worker),
        }
        for index in range(4)
    ]


def test_performance_gate_never_counts_truncated_or_nonmatching_pairs_as_fast():
    policy = SimpleNamespace(min_cases=1, p95_multiplier=2, rounds=3)
    rows = _complete_perf_rows()
    assert summarize(rows, 4, policy, performance=True)["p95_gate"] == "PASS"

    rows[0]["candidate"]["rounds"][0].update(truncated=True, analysis_s=0.001)
    rows[1]["candidate"]["prefix_snapshot_id"] = "revised"
    rows[2]["candidate"] = {"outcome": "TIMEOUT"}
    rows[2]["outcome"] = "UNPAIRED"
    after = summarize(rows, 4, policy, performance=True)
    assert after["p95_gate"] == "NOT_MET"
    assert after["processed_slots"] == 4
    assert {row["reason"] for row in after["unpaired_slots"]} == {
        "NOT_COMPARABLE_OR_LIMITED",
        "INPUT_MISMATCH",
        "UNPAIRED",
    }
    assert [row["sample"] for row in after["successful_timings"]] == ["group-3"]


@pytest.mark.parametrize(
    ("phase", "field", "value", "reason"),
    [
        ("cold", "signal_bar_id", "another-bar", "INPUT_MISMATCH"),
        ("cold", "prepared_signal_bar_id", "another-aggregate", "INPUT_MISMATCH"),
        ("cold", "status", "UNCLEAR", "NOT_COMPARABLE_OR_LIMITED"),
        ("cold", "verified_depth", 0, "NOT_COMPARABLE_OR_LIMITED"),
        ("cold", "brief_s", None, "INCOMPLETE_TIMINGS"),
        ("rounds", "brief_truncated", True, "NOT_COMPARABLE_OR_LIMITED"),
        ("rounds", "brief_cutoff_parts", ["CROSS_TIMEFRAME"], "NOT_COMPARABLE_OR_LIMITED"),
        ("rounds", "brief_verified_depth", 0, "NOT_COMPARABLE_OR_LIMITED"),
        ("rounds", "brief_status", "UNCLEAR", "NOT_COMPARABLE_OR_LIMITED"),
        ("rounds", "cards", 0, "NOT_COMPARABLE_OR_LIMITED"),
        ("rounds", "read_back_s", None, "INCOMPLETE_TIMINGS"),
        ("rounds", "analysis_s", float("nan"), "INCOMPLETE_TIMINGS"),
        ("rounds", "publish_s", 0.0, "INCOMPLETE_TIMINGS"),
        ("rounds", "expansions", None, "INCOMPLETE_TIMINGS"),
    ],
)
def test_performance_cannot_omit_a_deficient_cold_or_later_warm_measurement(
    phase, field, value, reason
):
    policy = SimpleNamespace(min_cases=1, p95_multiplier=2, rounds=3)
    rows = _complete_perf_rows()
    record = rows[-1]["candidate"][phase]
    if phase == "rounds":
        record = record[-1]
    record[field] = value
    after = summarize(rows, 4, policy, performance=True)
    assert after["p95_gate"] == "NOT_MET"
    assert after["unpaired_slots"] == [{"sample": "group-3", "reason": reason, "count": 1}]


def test_equal_incomplete_round_counts_cannot_satisfy_sealed_round_count():
    policy = SimpleNamespace(min_cases=1, p95_multiplier=2, rounds=3)
    rows = _complete_perf_rows()
    for side in ("baseline", "candidate"):
        rows[0][side]["rounds"].pop()
    rows[1]["candidate"]["cold"] = None
    after = summarize(rows, 4, policy, performance=True)
    assert after["p95_gate"] == "NOT_MET"
    assert {(row["sample"], row["reason"]) for row in after["unpaired_slots"]} == {
        ("group-0", "INCOMPLETE_ROUNDS"),
        ("group-1", "INCOMPLETE_ROUNDS"),
    }


@pytest.mark.parametrize("period", ["weekly", "background"])
@pytest.mark.parametrize(
    "loss", [None, {"cards": 0}, {"input_snapshot_id": "earlier-period"}, {"verified_depth": 0}]
)
def test_a_fast_report_cannot_drop_existing_period_evidence(period, loss):
    rows = _complete_perf_rows()
    policy = SimpleNamespace(min_cases=1, p95_multiplier=2, rounds=3)
    witness = {
        "status": "OK",
        "timeframe": "1w" if period == "weekly" else "60m",
        "input_snapshot_id": "same-period",
        "market_asof": "2026-03-27",
        "verified_depth": 1,
        "cards": 2,
    }
    earlier = rows[-1]["baseline"]["rounds"][-1]
    faster = rows[-1]["candidate"]["rounds"][-1]
    earlier["brief_periods"] = {**earlier["brief_periods"], period: witness}
    faster["brief_periods"] = {**faster["brief_periods"], period: dict(witness)}
    assert summarize(rows, 4, policy, performance=True)["p95_gate"] == "PASS"
    faster["brief_periods"][period] = None if loss is None else {**witness, **loss}
    faster["brief_s"] = 0.001
    after = summarize(rows, 4, policy, performance=True)
    assert after["p95_gate"] == "NOT_MET"
    assert after["unpaired_slots"] == [
        {"sample": "group-3", "reason": "BRIEF_COVERAGE_REGRESSION", "count": 1},
    ]


def test_complete_main_result_does_not_hide_a_limited_brief_dependency():
    good = SimpleNamespace(status="OK")
    limited = SimpleNamespace(status="SEARCH_LIMITED")
    brief = SimpleNamespace(
        status="OK",
        background=limited,
        weekly=good,
        window_comparison=SimpleNamespace(participants=(good, limited)),
        wave_relations=(SimpleNamespace(reason="SEARCH_LIMITED: unfinished interval"),),
    )
    main = SimpleNamespace(diagnostics=SimpleNamespace(search_truncated=False))
    assert _brief_cutoffs(brief, main) == ("BACKGROUND", "WINDOW_COMPARISON", "CROSS_TIMEFRAME")
    brief.background = None
    brief.weekly = limited
    brief.window_comparison = None
    brief.wave_relations = (SimpleNamespace(reason="INCOMPLETE_DATA: gap"),)
    assert _brief_cutoffs(brief, main) == ("WEEKLY",)
    main.diagnostics.search_truncated = True
    assert _brief_cutoffs(brief, main) == ("MAIN", "WEEKLY")


def test_diagnostic_timeout_keeps_the_last_complete_worker_checkpoint(monkeypatch, tmp_path):
    stderr = b"\n".join(
        [
            b'WAVE_REPLAY_CHECKPOINT {"stage":"PREPARED","elapsed_s":1.4,"peak_rss_mib":224}',
            b'WAVE_REPLAY_CHECKPOINT {"stage":"ANALYZED","elapsed_s":3.1,"peak_rss_mib":263}',
            b'WAVE_REPLAY_CHECKPOINT {"stage":"BRIEF_',
        ]
    )

    def times_out(*args, **kwargs):
        raise TimeoutExpired("worker", 5, stderr=stderr)

    monkeypatch.setattr(replay.subprocess, "run", times_out)
    assert replay.run_worker({}, import_path=tmp_path, timeout_s=5, root=tmp_path) == {
        "outcome": "TIMEOUT",
        "timeout_s": 5,
        "last_checkpoint": {"stage": "ANALYZED", "elapsed_s": 3.1, "peak_rss_mib": 263},
    }


@pytest.fixture
def frozen_cli(tmp_path, monkeypatch):
    protocol = PROTOCOLS / "elliott-wave-history-v1.yaml"
    grid = PROTOCOLS / "elliott-wave-history-grid-v1.json"
    frozen = read_sealed_grid(grid, load_theory_grid(protocol))
    config = tmp_path / "candidate.yaml"
    config.write_text("analysis:\n  engine_profile: classical_v1\n")
    wheel = tmp_path / "wheel.fixture"
    wheel.write_bytes(b"unit-test: no wheel is imported")
    output = tmp_path / "results.json"
    holdout = next(row["key"] for row in frozen["slots"] if row["split"] == "holdout")
    seal = tmp_path / "seal.json"

    def command(*flags, with_wheel=True):
        baseline = (
            [
                "--wheel",
                str(wheel),
                "--wheel-sha256",
                hashlib.sha256(wheel.read_bytes()).hexdigest(),
            ]
            if with_wheel
            else []
        )
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "replay",
                "--protocol",
                str(protocol),
                "--grid",
                str(grid),
                *baseline,
                "--candidate-config",
                str(config),
                "--out",
                str(output),
                *flags,
            ],
        )
        return replay.main()

    return SimpleNamespace(
        grid=frozen,
        policy=load_theory_grid(protocol),
        config=config,
        holdout=holdout,
        seal=seal,
        output=output,
        command=command,
    )


@pytest.mark.parametrize("selection", ["performance", "historical", "direct"])
def test_any_holdout_entry_requires_the_same_precommitted_candidate(
    frozen_cli, monkeypatch, capsys, selection
):
    spec = frozen_cli
    monkeypatch.setattr(replay, "run_worker", lambda *_a, **_kw: pytest.fail("opened a holdout"))
    flags = (
        ("--slot", spec.holdout, "--analysis-only")
        if selection == "direct"
        else ("--preset", selection)
    )
    with pytest.raises(SystemExit) as error:
        spec.command(*flags)
    assert error.value.code == 2
    assert "precommitted --seal" in capsys.readouterr().err
    assert not spec.output.exists()


@pytest.mark.parametrize("change", ["analysis", "report-policy", "source", "receipt"])
def test_replay_rejects_a_stale_or_modified_blind_seal_before_workers(
    frozen_cli, monkeypatch, capsys, change
):
    spec = frozen_cli
    original = blind.candidate_seal(spec.grid, spec.config)
    spec.seal.write_text(json.dumps(original))
    if change == "analysis":
        spec.config.write_text(spec.config.read_text() + "search:\n  beam_width: 256\n")
    elif change == "report-policy":
        spec.config.write_text(spec.config.read_text() + "index_guidance:\n  short_sessions: 3\n")
        updated = blind.candidate_seal(spec.grid, spec.config)
        assert updated["candidate_config_hash"] == original["candidate_config_hash"]
        assert updated["candidate_report_policy_hash"] != original["candidate_report_policy_hash"]
    elif change == "source":
        monkeypatch.setattr(
            "elliottwaver.evaluation.theory_seal.package_source_digest", lambda: "0" * 64
        )
    else:
        spec.seal.write_text(json.dumps({**original, "candidate_config_hash": "0" * 64}))
    monkeypatch.setattr(replay, "run_worker", lambda *_a, **_kw: pytest.fail("opened a holdout"))
    with pytest.raises(SystemExit) as error:
        spec.command("--slot", spec.holdout, "--seal", str(spec.seal))
    assert error.value.code == 2 and "differs from" in capsys.readouterr().err
    assert not spec.output.exists()


def test_matching_blind_seal_is_bound_to_worker_checks_and_the_resume_receipt(
    frozen_cli, monkeypatch
):
    spec = frozen_cli
    receipt = blind.candidate_seal(spec.grid, spec.config)
    spec.seal.write_text(json.dumps(receipt))
    calls = []

    def worker(task, **kwargs):
        calls.append(task)
        metric = _complete_perf_rows()[0]["candidate"]["rounds"][0]
        return {
            "outcome": "RECORDED",
            "prefix_snapshot_id": "prefix",
            "rounds": [dict(metric, signal_bar_id=task["slot"]["signal_bar_id"])],
            "cold": None,
            "source_hash": task["expect_source_hash"],
            "wheel_sha256": task["expect_wheel_sha256"],
            "report_policy_hash": task["expect_report_policy_hash"],
            "computation_hash": task["expect_hash"],
            "engine_version": task["expect_engine"],
        }

    monkeypatch.setattr(replay, "run_worker", worker)
    args = ("--slot", spec.holdout, "--seal", str(spec.seal))
    assert spec.command(*args) == 0
    baseline, candidate = calls
    assert baseline["expect_wheel_sha256"] and not baseline["expect_source_hash"]
    assert candidate["expect_source_hash"] == receipt["candidate_source_hash"]
    assert candidate["expect_report_policy_hash"] == receipt["candidate_report_policy_hash"]
    state = json.loads(spec.output.read_text())
    assert state["scope"]["candidate_seal_digest"] == receipt["seal_digest"]
    assert state["rows"][0]["outcome"] == "PAIRED"
    state["summary"]["p95_gate"] = "PASS"
    spec.output.write_text(json.dumps(state))
    assert spec.command(*args, "--resume") == 0 and len(calls) == 2
    recovered = json.loads(spec.output.read_text())
    assert recovered["summary"]["p95_gate"] == "DIAGNOSTIC_ONLY"
    assert recovered["summary"]["release_gate"] == "NOT_EVALUATED"
    recovered["rows"][0]["candidate"]["rounds"][0]["analysis_s"] = 0.001
    spec.output.write_text(json.dumps(recovered))
    with pytest.raises(SystemExit) as error:
        spec.command(*args, "--resume")
    assert error.value.code == 2 and len(calls) == 2


def test_legacy_p95_verdict_is_diagnostic_unless_explicitly_required(frozen_cli, monkeypatch):
    spec = frozen_cli
    spec.seal.write_text(json.dumps(blind.candidate_seal(spec.grid, spec.config)))
    monkeypatch.setattr(replay, "_performance_keys", lambda *_: (spec.holdout,))
    calls = []

    def worker(task, **kwargs):
        calls.append(task)
        worker = _complete_perf_rows()[0]["candidate"]
        for metric in (*worker["rounds"], worker["cold"]):
            metric["signal_bar_id"] = task["slot"]["signal_bar_id"]
        return worker | {
            "source_hash": task["expect_source_hash"],
            "wheel_sha256": task["expect_wheel_sha256"],
            "report_policy_hash": task["expect_report_policy_hash"],
            "computation_hash": task["expect_hash"],
            "engine_version": task["expect_engine"],
        }

    monkeypatch.setattr(replay, "run_worker", worker)
    args = ("--preset", "performance", "--seal", str(spec.seal))
    assert spec.command(*args) == 0
    state = json.loads(spec.output.read_text())
    assert state["rows"][0]["outcome"] == "PAIRED"
    assert state["summary"]["p95_gate"] == "NOT_MET"
    assert state["summary"]["release_gate"] == "NOT_EVALUATED"
    assert spec.command(*args, "--resume", "--require-legacy-p95") == 1
    assert len(calls) == 2


def test_legacy_p95_flag_is_invalid_on_non_benchmark_runs(frozen_cli, monkeypatch, capsys):
    monkeypatch.setattr(replay, "run_worker", lambda *_a, **_kw: pytest.fail("ran a worker"))
    with pytest.raises(SystemExit) as error:
        frozen_cli.command("--preset", "development", "--require-legacy-p95")
    assert error.value.code == 2
    assert "requires --preset performance" in capsys.readouterr().err


@pytest.mark.parametrize("fails", [False, True])
def test_candidate_only_keeps_holdout_seal_and_does_not_launch_baseline(
    frozen_cli, monkeypatch, capsys, fails
):
    spec = frozen_cli
    calls = []

    def worker(task, **kwargs):
        calls.append(task)
        assert task["wheel"] is None and task["expect_wheel_sha256"] is None
        assert task["rounds"] == 1 and not task["warm_up"] and not task["analysis_only"]
        if fails:
            return {"outcome": "TIMEOUT"}
        metric = _complete_perf_rows()[0]["candidate"]["rounds"][0]
        return {
            "outcome": "RECORDED",
            "prefix_snapshot_id": "prefix",
            "rounds": [dict(metric, signal_bar_id=task["slot"]["signal_bar_id"])],
            "source_hash": task["expect_source_hash"],
            "report_policy_hash": task["expect_report_policy_hash"],
            "computation_hash": task["expect_hash"],
        }

    monkeypatch.setattr(replay, "run_worker", worker)
    args = ("--candidate-only", "--slot", spec.holdout)
    with pytest.raises(SystemExit) as error:
        spec.command(*args, with_wheel=False)
    assert error.value.code == 2 and "precommitted --seal" in capsys.readouterr().err
    assert not calls and not spec.output.exists()

    receipt = blind.candidate_seal(spec.grid, spec.config)
    spec.seal.write_text(json.dumps(receipt))
    args += ("--seal", str(spec.seal))
    assert spec.command(*args, with_wheel=False) == (2 if fails else 0)
    saved = json.loads(spec.output.read_text())
    assert len(calls) == 1
    assert calls[0]["expect_source_hash"] == receipt["candidate_source_hash"]
    assert saved["scope"]["candidate_seal_digest"] == receipt["seal_digest"]
    assert saved["scope"]["candidate_only"]
    assert "baseline" not in saved["rows"][0]
    summary = saved["summary"]
    assert summary["release_gate"] == "NOT_EVALUATED"
    assert summary["p95_gate"] == "DIAGNOSTIC_ONLY" and summary["unpaired_slots"] == []
    counts = summary["coverage_by_group"][0]
    assert counts["candidate"]["worker_outcomes"] == {"TIMEOUT" if fails else "RECORDED": 1}
    assert spec.command(*args, "--resume", with_wheel=False) == (2 if fails else 0)
    assert len(calls) == 1


def test_performance_preselection_and_denominator_keep_the_registered_groups(frozen_cli):
    spec = frozen_cli
    keys = replay._performance_keys(spec.policy, spec.grid)
    assert len(keys) == 120
    assert keys == tuple(
        key for row in spec.grid["selection"].values() for key in row["performance"]
    )
    spec.grid["selection"]["us_daily"]["performance"].reverse()
    with pytest.raises(ValueError, match="performance selection differs"):
        replay._performance_keys(spec.policy, spec.grid)
    policy = SimpleNamespace(min_cases=1, p95_multiplier=2, rounds=3)
    rows = _complete_perf_rows()
    for row in rows:
        row["slot"].update(timeframe="1w", split="holdout", status="PRESENT")
    approved_groups = {(row["slot"]["sample"], "1d") for row in rows}
    outcome = summarize(rows, 4, policy, performance=True, required_groups=approved_groups)
    assert outcome["p95_gate"] == "NOT_MET"
    assert all(group["timeframe"] == "1w" for group in outcome["coverage_by_group"])
    group = outcome["coverage_by_group"][0]
    assert group["grid_slots"] == group["candidate"]["analyzed_slots"] == 1
    assert group["candidate"]["expansions"] == {"p50": 345, "p95": 345}


def test_weekly_signal_checks_original_close_and_complete_aggregate():
    snapshot = demo_bundle("SPX")
    week = snapshot.bars[45].session_date.isocalendar()[:2]
    indices = [i for i, b in enumerate(snapshot.bars) if b.session_date.isocalendar()[:2] == week]
    raw = snapshot.raw_bars[: indices[-1] + 1]
    final = raw[-1]
    source = snapshot.model_copy(update={"bars": snapshot.bars[: len(raw)], "raw_bars": raw})
    request = AnalysisRequest(
        symbol="SPX", timeframe="1w", as_of=final.usable_at, mode="FROZEN_DATA_REPLAY"
    )
    prepared = prepare_bundle(request, source)
    slot = dict(
        timeframe="1w",
        start=raw[indices[0]].start_at.isoformat(),
        end=final.end_at.isoformat(),
        signal_bar_id=final.bar_id,
        session=final.session_date.isoformat(),
    )
    source_id, weekly_id = _verify_signal(slot, source, prepared)
    assert source_id == final.bar_id and weekly_id == prepared.raw_bars[-1].bar_id
    assert weekly_id != source_id
    with pytest.raises(ValueError, match="source signal bar differs"):
        _verify_signal({**slot, "signal_bar_id": weekly_id}, source, prepared)
    broken = prepared.model_copy(
        update={
            "raw_daily_context": (
                *prepared.raw_daily_context[:-2],
                prepared.raw_daily_context[-1],
            )
        }
    )
    with pytest.raises(ValueError, match="full week"):
        _verify_signal(slot, source, broken)
