import hashlib
import json
import sys
from datetime import timedelta

import pytest
import yaml
from typer.testing import CliRunner

from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation import replay_artifact
from elliottwaver.service import AnalysisService
from elliottwaver.util import support_test_inputs_digest
from scripts import validate_snapshots
from scripts.benchmark_wave_engine import comparison_gate
from scripts.experiment_cn_triangle_20261118 import _future_bars


def test_replay_cli_commits_data_and_manifest_at_the_same_switch(tmp_path, monkeypatch):
    source = demo_bundle("AAPL")
    snapshot = SnapshotStore(tmp_path / "cache").save(source)
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump({"cache": {"directory": str(tmp_path / "cache")}}))
    output = tmp_path / "replay.jsonl"
    manifest = tmp_path / "replay.jsonl.manifest.json"

    def invoke(bar):
        day = bar.session_date.isoformat()
        return CliRunner().invoke(
            app,
            [
                "replay",
                snapshot,
                "--config",
                str(config),
                "--start",
                day,
                "--end",
                day,
                "--output",
                str(output),
            ],
        )

    first = invoke(source.bars[-2])
    assert first.exit_code == 0
    assert json.loads(first.stdout)["publication_status"] == "DURABLE"
    pinned, first_manifest = replay_artifact.read_replay_artifact(output)
    original = output.read_bytes(), manifest.read_bytes()
    assert first_manifest["sha256"] == hashlib.sha256(original[0]).hexdigest()

    def fail(*args):
        raise OSError("simulated manifest I/O failure")

    with monkeypatch.context() as patch:
        patch.setattr(replay_artifact, "atomic_write", fail)
        assert invoke(source.bars[-1]).exit_code != 0
    assert (output.read_bytes(), manifest.read_bytes()) == original
    sync = replay_artifact._sync_directory

    def fail_after_switch(path):
        if path == pinned.parent.parent and (path / "current").resolve() != pinned.parent:
            raise OSError("simulated final directory sync failure")
        sync(path)

    with monkeypatch.context() as patch:
        patch.setattr(replay_artifact, "_sync_directory", fail_after_switch)
        switched = invoke(source.bars[-1])
        assert switched.exit_code == 0
        assert json.loads(switched.stdout)["publication_status"] == "VISIBLE_DURABILITY_UNCONFIRMED"
    selected, second_manifest = replay_artifact.read_replay_artifact(output)
    assert pinned != selected and pinned.read_bytes() == original[0]
    assert second_manifest["sha256"] == hashlib.sha256(selected.read_bytes()).hexdigest()
    assert (
        json.loads(selected.read_bytes())["market_asof"] == source.bars[-1].session_date.isoformat()
    )


@pytest.mark.parametrize("omit_declared", [False, True])
def test_weekly_research_does_not_fill_a_gap_with_week_nine(omit_declared):
    daily = demo_bundle("AAPL")
    calendar = load_calendar(
        daily.instrument, daily.bars[0].session_date, daily.bars[-1].session_date
    )
    sessions = {s.date: s for s in calendar.sessions}
    actual = tuple(
        bar.model_copy(
            update={
                "start_at": sessions[bar.session_date].open_at,
                "end_at": sessions[bar.session_date].close_at,
                "available_at": sessions[bar.session_date].close_at,
            }
        )
        for bar in daily.bars
        if bar.session_date in sessions
    )
    daily = daily.model_copy(
        update={"bars": actual, "raw_bars": actual, "sessions": tuple(sessions)}
    )
    normal = as_weekly(daily)
    marker = normal.bars[-10]
    expected = normal.bars[-9:-1]
    week = expected[1].session_date.isocalendar()[:2]
    assert _future_bars(normal, marker, "1w", 8) == (expected, None)
    changes = {
        name: tuple(
            bar for bar in getattr(daily, name) if bar.session_date.isocalendar()[:2] != week
        )
        for name in ("bars", "raw_bars")
    }
    if omit_declared:
        changes["sessions"] = tuple(day for day in daily.sessions if day.isocalendar()[:2] != week)
    gapped = as_weekly(daily.model_copy(update=changes))
    observed, status = _future_bars(gapped, marker, "1w", 8)
    assert status == "INCOMPLETE_DATA"
    assert observed == (expected[0], *expected[2:])
    last_incomplete = expected[-1].session_date - timedelta(days=1)
    prefix = tuple(bar for bar in actual if bar.session_date <= last_incomplete)
    truncated = as_weekly(
        daily.model_copy(update={"bars": prefix, "raw_bars": prefix, "as_of": prefix[-1].usable_at})
    )
    assert _future_bars(truncated, marker, "1w", 8) == (expected[:-1], "RIGHT_CENSORED")


def test_offline_receipt_fingerprint_binds_protocols(tmp_path):
    (tmp_path / "pyproject.toml").touch()
    for name in ("tests", "scripts", "docs/protocols"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "tests" / "conftest.py").touch()
    protocol = tmp_path / "docs" / "protocols" / "frozen.json"
    protocol.write_text('{"schema_version": "1.0"}')
    original = support_test_inputs_digest(tmp_path)
    protocol.write_text('{"schema_version": "1.1"}')
    assert original is not None and support_test_inputs_digest(tmp_path) != original


def test_snapshot_validator_matches_frozen_replay_and_labels_unverified_rules(
    tmp_path, monkeypatch
):
    source = demo_bundle("AAPL")
    rows = tuple(bar.model_copy(update={"observed_at": bar.usable_at}) for bar in source.bars)
    cache = tmp_path / "cache"
    sid = SnapshotStore(cache).save(source.model_copy(update={"bars": rows, "raw_bars": rows}))
    config, receipt = tmp_path / "audit.yaml", tmp_path / "receipt.json"
    config.write_text("analysis:\n  engine_profile: classical_v1\nsearch:\n  max_expansions: 5\n")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "validate_snapshots",
            "--case",
            f"frozen:{sid}:1d",
            "--config",
            str(config),
            "--cache-root",
            str(cache),
            "--output",
            str(receipt),
            "--reports",
            str(tmp_path / "reports"),
        ],
    )
    validate_snapshots.main()
    report = json.loads(receipt.read_bytes())
    (case,) = report["cases"]
    assert case["prefix_parity"] == "PASS" and case["prefix_count"] == 3
    assert case["source_evidence"] == "SYNTHETIC"
    assert case["status"] == "SEARCH_LIMITED" and case["hard_rules"] == "NOT_VERIFIED"
    assert "Sina" not in report["scope"]


@pytest.mark.parametrize("timeframe", ("1d", "1w", "15m"))
def test_prefix_oracle_detects_a_shared_replay_leak(monkeypatch, timeframe):
    source = demo_bundle("AAPL", timeframe=timeframe)
    service = AnalysisService(Settings())
    assert validate_snapshots.validate_replay_prefixes(service, source, allow_gaps=False) == 3
    analyze = service.analyze_bundle
    seen = []

    def include_future_bar(point, bundle):
        seen.append(len(bundle.bars))
        # A common fault in the analyzer applies to both calls when the
        # validator reuses the full input, regardless of the request.
        return analyze(
            point.model_copy(update={"as_of": bundle.as_of, "end": None, "bar_end_at": None}),
            bundle,
        )

    monkeypatch.setattr(service, "analyze_bundle", include_future_bar)
    with pytest.raises(RuntimeError, match="Replay prefix differs at"):
        validate_snapshots.validate_replay_prefixes(service, source, allow_gaps=False)
    assert seen == [len(source.bars), len(source.bars) - 2]


def test_minute_prefix_oracle_distinguishes_slots_with_the_same_nominal_clock():
    source = demo_bundle("AAPL", timeframe="15m")
    final_rows = tuple(
        b.model_copy(update={"available_at": source.as_of}) for b in source.bars[-3:]
    )
    rows = (*source.bars[:-3], *final_rows)
    same_clock = source.model_copy(update={"bars": rows, "raw_bars": rows})
    service = AnalysisService(Settings())
    assert validate_snapshots.validate_replay_prefixes(service, same_clock, allow_gaps=False) == 3


@pytest.mark.parametrize(
    ("completed", "case_digest", "p95", "expected"),
    [
        (0, "same", 1, "INCOMPLETE_WORKLOAD"),
        (90, "different", 1, "INCOMPLETE_WORKLOAD"),
        (90, "same", 2, "PASS"),
        (90, "same", 2.01, "FAIL"),
    ],
)
def test_benchmark_requires_complete_matched_work(completed, case_digest, p95, expected):
    baseline = {
        "decisions": 30,
        "rounds": 3,
        "case_digest": "same",
        "completed_runs": 90,
        "brief": {"p95_ms": 1},
    }
    result = {
        **baseline,
        "case_digest": case_digest,
        "completed_runs": completed,
        "brief": {"p95_ms": p95},
    }
    assert comparison_gate(result, baseline) == (
        expected,
        None if expected == "INCOMPLETE_WORKLOAD" else p95,
    )
