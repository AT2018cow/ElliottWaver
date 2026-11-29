import argparse
import json
import shutil
from datetime import timedelta

import pytest
from pydantic import ValidationError

from elliottwaver.budget_reading import budget_cache_path, read_budget_reference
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
    assert "基线复跑：复跑记录不完整（TIMEOUT）" in (path / "comparison.md").read_text()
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
        "non_search_config_digest": "same",
        "search": {"beam_width": 128, "max_expansions": 50000},
        "rounds": [
            {
                "status": "SEARCH_LIMITED",
                "display_limit": 3,
                "scope": None,
                "scenarios": [],
                "diagnostics": {},
            },
        ],
    }
    variant = {**baseline, "search": {**baseline["search"], "beam_width": 192}}
    assert compare._comparison(baseline, variant, "beam_width")["comparison"] == "SAME_INPUT"
    shifted = {**variant, "prepared": {"last_raw_id": "newer"}}
    assert compare._comparison(baseline, shifted, "beam_width")["input_changes"] == ["prepared"]
    mixed = {**variant, "search": {"beam_width": 192, "max_expansions": 75000}}
    assert compare._comparison(baseline, mixed, "beam_width")["comparison"] == "INPUT_MISMATCH"
    changed_config = {**variant, "non_search_config_digest": "changed"}
    assert compare._comparison(baseline, changed_config, "beam_width")["comparison"] == (
        "INPUT_MISMATCH"
    )


def test_decision_delta_detects_conditions_and_a_lost_reverse_even_with_same_direction():
    lead = {"scenario_id": "main", "next_leg_bias": "UP", "conditions": [{"price": 100}]}
    reverse = {"scenario_id": "reverse", "next_leg_bias": "DOWN"}
    old = {
        "status": "SEARCH_LIMITED",
        "display_limit": 3,
        "scenarios": [lead, reverse],
        "qualified_ids": ["main", "reverse"],
        "qualified_by_direction": {"UP": ["main"], "DOWN": ["reverse"]},
        "first_qualified_by_direction": {"UP": lead, "DOWN": reverse},
    }
    new_lead = {**lead, "conditions": [{"price": 101}]}
    new = {
        **old,
        "scenarios": [new_lead],
        "qualified_ids": ["main"],
        "qualified_by_direction": {"UP": ["main"]},
        "first_qualified_by_direction": {"UP": new_lead},
    }
    delta = compare._decision_delta(old, new)
    assert delta["finding"] == "CHANGED"
    assert delta["top_three"][0]["changed_fields"] == ["conditions"]
    assert delta["top_three"][1]["changed_fields"] == ["available"]
    assert delta["best_qualified_by_direction"]["DOWN"]["changed_fields"] == ["available"]
    assert delta["baseline_top_three_missing_from_qualified_pool"] == ["reverse"]
    assert delta["qualified_pool"]["DOWN"]["lost_count"] == 1
    unchanged = compare._decision_delta(old, old)
    assert unchanged["finding"] == "UNCHANGED_IN_PAIR"
    assert unchanged["search_status"] == {"before": "SEARCH_LIMITED", "after": "SEARCH_LIMITED"}


@pytest.mark.parametrize("side", ["baseline", "variant"])
@pytest.mark.parametrize("failure", ["TIMEOUT", "MISMATCH"])
def test_markdown_withholds_first_pair_for_bad_repeat(tmp_path, monkeypatch, side, failure):
    args = _args(tmp_path, repeat=2)
    args.baseline_only = False
    args.brief_cache = tmp_path / "reading-cache"
    _register(
        args,
        _cell(demo_bundle("000688.SH"), tmp_path),
        perturbations=[{"id": "retain-8000", "axis": "classical_max_candidates", "value": 8000}],
    )
    calls = {"baseline": 0, "variant": 0}

    def run(task, **_kwargs):
        label = "variant" if task["change"] else "baseline"
        calls[label] += 1
        affected = label == side and calls[label] == 2
        if affected and failure == "TIMEOUT":
            return {"outcome": "TIMEOUT"}
        return {
            "outcome": "RECORDED",
            "source": {},
            "request": task["request"],
            "prepared": {},
            "source_hash": task["expect_source_hash"],
            "evidence_mode": "FROZEN_DATA_REPLAY",
            "non_search_config_digest": "same",
            "engine_version": "engine",
            "search": {"classical_max_candidates": 8000 if task["change"] else 6000},
            "rounds": [
                {
                    "status": "OK",
                    "display_limit": 3,
                    "scope": None,
                    "scenarios": [{"scenario_id": "lead", "next_leg_bias": "UP"}],
                    "diagnostics": {},
                    "decision_signature": "other" if affected else "same",
                }
            ],
        }

    monkeypatch.setattr(compare, "run_worker", run)
    output, valid = compare.execute(args)
    assert not valid
    assert not args.brief_cache.exists()
    markdown = (output / "comparison.md").read_text()
    assert "基线复跑" in markdown and "对照组复跑" in markdown
    assert "复跑记录不完整" in markdown if failure == "TIMEOUT" else "复跑结果不一致" in markdown
    assert "不采用首轮结果作结论" in markdown and "本次对照未变。" not in markdown


@pytest.mark.parametrize("limit,omitted", [(1, [2, 3]), (2, [3])])
def test_top_three_cannot_be_called_unchanged_when_ranks_were_not_examined(limit, omitted):
    lead = {"scenario_id": "lead", "next_leg_bias": "UP"}
    row = {"status": "OK", "display_limit": limit, "scenarios": [lead]}
    delta = compare._decision_delta(row, row)
    assert delta["unexamined_ranks"] == omitted
    assert delta["finding"] == "PARTIAL_RANK_COVERAGE"
    first = {"repeat": "NOT_CHECKED", "outcomes": ["RECORDED"], "pair": None}
    other = {
        **first,
        "pair": {
            "comparison": "SAME_INPUT",
            "setting": {"axis": "beam_width", "before": 128, "after": 192},
            "decision_delta": delta,
        },
    }
    md = compare._comparison_markdown(
        {"fixture": {"variants": {"baseline": first, "other": other}}}
    )
    assert f"未检查第 {'、'.join(map(str, omitted))} 名" in md


def test_displayed_triangle_projection_is_reported_outside_directional_pool():
    row = {
        "status": "OK",
        "display_limit": 4,
        "scenarios": [],
        "qualified_ids": ["triangle"],
        "qualified_by_direction": {"UNKNOWN": ["triangle"]},
    }
    projected = {
        "triangle": {
            "scenario_id": "triangle",
            "next_leg_bias": "UP",
            "conditions": [{"price": 100}],
        }
    }
    delta = compare._decision_delta(row, {**row, "displayed_triangle_projections": projected})
    assert not delta["qualified_pool_changed"]
    assert delta["qualified_pool"]["UP"]["gained_count"] == 0
    assert delta["qualified_pool"]["UNKNOWN"]["lost_count"] == 0
    assert delta["best_qualified_by_direction"]["UP"]["after"] is None
    assert delta["displayed_triangle_projection_changes"][0]["after"] == projected["triangle"]


@pytest.mark.skipif(shutil.which("prlimit") is None, reason="bounded worker requires prlimit")
def test_worker_pins_both_clocks_and_does_not_import_daily_preferences(tmp_path, monkeypatch):
    args = _args(tmp_path)
    args.config.write_text(
        args.config.read_text().replace(
            "engine_profile: classical_v1", "engine_profile: classical_v1\n  top_k: 2"
        )
    )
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
    minutes_before_receipt["request"].update(
        mode="LIVE", evidence_as_of=bundle.as_of.isoformat(), top_k=1
    )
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
    assert old["rounds"][0]["display_limit"] == 2
    assert new["rounds"][0]["display_limit"] == 1
    assert old["source"]["manifest_sha256"] == new["source"]["manifest_sha256"]
    assert new["evidence_mode"] == "LIVE_CLOCK_SIMULATION"


def test_offline_worker_exports_frozen_fallback_and_simulation_separately(tmp_path):
    args = _args(tmp_path)
    args.baseline_only = False
    args.brief_cache = tmp_path / "reading-cache"
    bundle = demo_bundle("000688.SH")
    rows = tuple(bar.model_copy(update={"observed_at": bar.usable_at}) for bar in bundle.bars)
    bundle = bundle.model_copy(update={"bars": rows, "raw_bars": rows})
    SnapshotStore(tmp_path / "cache").save(bundle)
    cell = _cell(bundle, tmp_path)
    cell["entrypoint"] = "brief"
    simulation = _cell(bundle, tmp_path, label="live-simulation")
    simulation["entrypoint"] = "brief"
    simulation["request"].update(
        mode="LIVE", evidence_as_of=(bundle.as_of + timedelta(seconds=15)).isoformat()
    )
    _register(
        args,
        cell,
        simulation,
        perturbations=[{"id": "retain-8000", "axis": "classical_max_candidates", "value": 8000}],
    )
    output, valid = compare.execute(args)
    assert valid, (output / "comparison.md").read_text()
    note = read_budget_reference(
        budget_cache_path(
            args.brief_cache,
            bundle.instrument.canonical_symbol,
            bundle.provenance.feed,
            bundle.provenance.adjustment,
        )
    )
    assert note is not None and note.baseline_identity
    assert note.last_end_at == bundle.raw_bars[-1].end_at
    assert note.market_session == bundle.raw_bars[-1].session_date
    assert (note.old_limit, note.new_limit) == (6000, 8000)
    assert note.entrypoint == "brief" and not note.repeated and note.mode == "FROZEN_DATA_REPLAY"
    baseline = json.loads((output / "cases/live-simulation/baseline/1.json").read_text())["result"]
    exact_identity = baseline["brief_budget_identity"]
    simulated = read_budget_reference(
        budget_cache_path(
            args.brief_cache,
            note.symbol,
            note.feed,
            note.adjustment,
            baseline_identity=exact_identity,
        )
    )
    assert simulated is not None and simulated.mode == "LIVE_CLOCK_SIMULATION"
    assert simulated.baseline_identity == exact_identity != note.baseline_identity
    assert (
        simulated.last_end_at == note.last_end_at
        and simulated.evidence_cutoff > note.evidence_cutoff
    )
