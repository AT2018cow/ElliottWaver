import argparse
import json
import shutil
from datetime import timedelta

import pytest
from pydantic import ValidationError

from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from scripts import compare_search_usability as compare


def _args(tmp_path, *, repeat=1):
    config = tmp_path / "config.yaml"
    config.write_text(
        "analysis:\n  engine_profile: classical_v1\nsearch:\n  max_expansions: 1500\n"
    )
    return argparse.Namespace(
        registration=tmp_path / "registration.json",
        config=config,
        case=None,
        variant=None,
        baseline_only=True,
        run_id="test-run",
        output_root=tmp_path / "reports",
        repeat=repeat,
        memory_mib=2048,
        timeout_seconds=25,
    )


def _cell(bundle, tmp_path, *, label="fixture"):
    return {
        "id": label,
        "cohort": "synthetic",
        "reason": "Synthetic independent check",
        "entrypoint": "analyze",
        "source": {
            "root": str(tmp_path / "cache"),
            "snapshot_id": bundle.snapshot_id,
            "symbol": bundle.instrument.canonical_symbol,
            "timeframe": bundle.timeframe,
            "feed": bundle.provenance.feed,
            "adjustment": bundle.provenance.adjustment,
        },
        "request": {
            "symbol": bundle.instrument.canonical_symbol,
            "timeframe": bundle.timeframe,
            "as_of": bundle.as_of.isoformat(),
            "mode": "FROZEN_DATA_REPLAY",
            "bar_end_at": bundle.raw_bars[-1].end_at.isoformat(),
        },
        "signal_bar_id": bundle.raw_bars[-1].bar_id,
    }


def _register(args, *cells, perturbations=()):
    args.registration.write_text(
        json.dumps({"schema_version": "1.0", "cases": cells, "perturbations": perturbations})
    )


def test_goal_runner_preserves_failure_denominator_and_resumes_records(tmp_path, monkeypatch):
    args = _args(tmp_path)
    case = _cell(demo_bundle("000688.SH"), tmp_path)
    _register(args, case)
    seen = []

    def timeout(task, **kwargs):
        seen.append(task)
        assert kwargs["memory_mib"] == 2048 and kwargs["timeout_s"] == 25
        assert kwargs["isolate_settings"]
        return {"outcome": "TIMEOUT", "last_checkpoint": {"stage": "PREPARED"}}

    monkeypatch.setattr(compare, "run_worker", timeout)
    path, valid = compare.execute(args)
    assert not valid
    receipt_path = path / "cases/fixture/baseline/1.json"
    old = receipt_path.read_bytes()
    summary = json.loads((path / "summary.json").read_text())
    assert summary["cases"]["fixture"]["variants"]["baseline"]["outcomes"] == ["TIMEOUT"]
    assert compare.execute(args) == (path, False)
    assert len(seen) == 1 and receipt_path.read_bytes() == old
    receipt_path.write_text(old.decode().replace("TIMEOUT", "RECORDED"))
    with pytest.raises(ValueError, match="invalid saved comparison receipt"):
        compare.execute(args)


def test_registration_cannot_claim_certified_or_retrospective_live(tmp_path):
    case = _cell(demo_bundle("000688.SH"), tmp_path)
    case["request"]["mode"] = "POINT_IN_TIME_REPLAY"
    with pytest.raises(ValidationError, match="no certified"):
        compare.Cell.model_validate(case)
    case["request"]["mode"] = "LIVE"
    with pytest.raises(ValidationError, match="explicit synthetic"):
        compare.Cell.model_validate(case)
    case["request"]["evidence_as_of"] = case["request"]["as_of"]
    case["cohort"] = "diagnostic"
    with pytest.raises(ValidationError, match="explicit synthetic"):
        compare.Cell.model_validate(case)


def test_one_axis_comparison_rejects_different_prefixes_and_second_knob():
    baseline = {
        "outcome": "RECORDED",
        "source": {"snapshot_id": "frozen"},
        "request": {"as_of": "cutoff"},
        "prepared": {"last_raw_id": "signal"},
        "evidence_mode": "FROZEN_DATA_REPLAY",
        "source_hash": "source",
        "engine_version": "rules",
        "search": {"beam_width": 128, "max_expansions": 50000},
        "rounds": [{"status": "SEARCH_LIMITED", "scope": None, "scenarios": [], "diagnostics": {}}],
    }
    variant = {**baseline, "search": {**baseline["search"], "beam_width": 192}}
    assert compare._comparison(baseline, variant, "beam_width")["comparison"] == "SAME_INPUT"
    shifted = {**variant, "prepared": {"last_raw_id": "newer"}}
    assert compare._comparison(baseline, shifted, "beam_width")["input_changes"] == ["prepared"]
    mixed = {**variant, "search": {"beam_width": 192, "max_expansions": 75000}}
    assert compare._comparison(baseline, mixed, "beam_width")["comparison"] == "INPUT_MISMATCH"


@pytest.mark.skipif(shutil.which("prlimit") is None, reason="bounded worker requires prlimit")
def test_worker_pins_both_clocks_and_does_not_import_daily_preferences(tmp_path, monkeypatch):
    args = _args(tmp_path)
    bundle = demo_bundle("000688.SH")
    late_at = bundle.as_of + timedelta(seconds=10)

    def receipts(bars):
        return tuple(
            bar.model_copy(update={"observed_at": late_at if i == len(bars) - 1 else bar.usable_at})
            for i, bar in enumerate(bars)
        )

    late = bundle.model_copy(
        update={
            "raw_bars": receipts(bundle.raw_bars),
            "bars": receipts(bundle.bars),
        }
    )
    SnapshotStore(tmp_path / "cache").save(late)
    historical = _cell(late, tmp_path, label="frozen")
    minutes_before_receipt = _cell(late, tmp_path, label="live-simulation")
    minutes_before_receipt["request"].update(mode="LIVE", evidence_as_of=bundle.as_of.isoformat())
    preceding = late.raw_bars[-2]
    minutes_before_receipt["signal_bar_id"] = preceding.bar_id
    _register(args, historical, minutes_before_receipt)
    monkeypatch.setenv("ELLIOTTWAVER_SEARCH__BEAM_WIDTH", "256")
    path, valid = compare.execute(args)

    def outcome(label):
        return json.loads((path / f"cases/{label}/baseline/1.json").read_text())["result"]

    old, new = outcome("frozen"), outcome("live-simulation")
    assert valid, (old.get("detail"), new.get("detail"))
    assert old["prepared"]["last_raw_id"] == late.raw_bars[-1].bar_id
    assert new["prepared"]["last_raw_id"] == preceding.bar_id
    assert old["search"]["beam_width"] == new["search"]["beam_width"] == 128
    assert old["source"]["manifest_sha256"] == new["source"]["manifest_sha256"]
    assert new["evidence_mode"] == "LIVE_CLOCK_SIMULATION"
