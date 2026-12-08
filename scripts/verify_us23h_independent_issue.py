"""Exercise formal issuance, archive, tracking and settlement on fixed functional terms."""

import argparse
import json
from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

from elliottwaver.brief import build_brief
from elliottwaver.cli.equity_independent import resolve_independent_plans
from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.equity_intraday_watch import attach_equity_intraday_watch
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import LevelCondition, PriceZone, WaveStructure
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from scripts.evaluate_us23h_history import HistoricalStudy, _sha, _validate_snapshot
from scripts.verify_us23h_equity_plans import CASES, _clock


def run(manifest: Path, output: Path):
    study = HistoricalStudy.model_validate_json(manifest.read_bytes())
    rows = {row.id: row for row in study.rows}
    original = SnapshotStore(manifest.parent / study.snapshot_store)
    local = SnapshotStore(output / "cache")
    history = HistoryStore(local.root)
    seed, followup = (
        original.load(rows[name].snapshot_id)
        for name in ("spy-night-contiguous", "spy-premarket-recorded")
    )
    for name, source in (("spy-night-contiguous", seed), ("spy-premarket-recorded", followup)):
        assert (
            _sha(original.root / "snapshots" / source.snapshot_id / "manifest.json")
            == rows[name].snapshot_manifest_sha256
        )
        _validate_snapshot(rows[name], source, study.market_through)
    settings = Settings(
        analysis={"engine_profile": "classical_v1"},
        search={"max_expansions": 12000},
        index_guidance={
            "intraday_trigger_timeframe": "1m",
            "equity_independent_policy": "INDEPENDENT_BIDIRECTIONAL",
        },
    )

    def form(source):
        request = AnalysisRequest(
            symbol="SPY", timeframe="1m", as_of=source.as_of, mode="FROZEN_DATA_REPLAY"
        )
        return build_brief(request, source, settings, include_weekly=False, check_windows=False)

    origin = form(seed)
    main = origin.brief.cards[0]
    case = CASES["UP"]
    terms = dict(
        coordinate_id=origin.brief.price_coordinate_id,
        reason="FUNCTIONAL_TERMS_NOT_STRATEGY_OUTCOMES",
        active_from=origin.brief.as_of,
    )
    # Exercise the positive issuance plumbing with a supplied proof result and
    # frozen thresholds. No strategy success is inferred from this substitution.
    fixture_proof = WaveStructure(root_id="functional-only", status="VERIFIED", nodes=())
    origin = replace(
        origin,
        brief=origin.brief.model_copy(
            update={
                "cards": (
                    main.model_copy(
                        update={
                            "structure": fixture_proof,
                            "classical_guidance": None,
                            "next_leg_bias": "UP",
                            "conditions": (
                                LevelCondition(
                                    kind="CONFIRMATION",
                                    side="HIGH",
                                    op=">=",
                                    price=case["threshold"],
                                    **terms,
                                ),
                                LevelCondition(
                                    kind="INVALIDATION",
                                    side="LOW",
                                    op="<=",
                                    price=case["stop"],
                                    **terms,
                                ),
                            ),
                            "target_zones": (
                                PriceZone(
                                    low=case["target"],
                                    high=case["target"],
                                    label="functional-only",
                                    methods=("fixture",),
                                    independent_method_count=1,
                                ),
                            ),
                        }
                    ),
                ),
                "status": "OK",
                "decision_atr": 1.0,
            }
        ),
    )
    issued = attach_equity_intraday_watch(origin, settings)
    plans = issued.brief.equity_intraday_watch.plans
    assert len(plans) == 2, issued.brief.equity_intraday_watch.formal_reason
    assert all(
        (p.direction, p.confirmation_timeframe, p.intraday_background_timeframe)
        == ("UP", "1m", "5m")
        for p in plans
    )
    for bundle in (seed, issued.prepared, followup):
        local.save(bundle)
    path = publish_brief(issued, output / "reports", formats=())
    issued_read, _ = read_brief_report(path)
    history.register(issued_read, path)
    later = form(followup)
    recorded = resolve_independent_plans(later, history, local)
    assert len(recorded) == 2, recorded
    assert all(
        row.origin_brief_digest == issued_read.brief_digest
        and row.status == "TRIGGERED"
        and row.lifecycle.observation.activation_bar_id == case["bar"]
        and row.lifecycle.observation.activation_at == _clock(case["seen_at"])
        for row in recorded
    ), recorded
    tracked = attach_equity_intraday_watch(later, settings, recorded)
    local.save(tracked.prepared)
    later_path = publish_brief(tracked, output / "reports", formats=())
    readback, _ = read_brief_report(later_path)
    history.register(readback, later_path)
    assert all(
        history.latest_equity_lifecycle(p, retrospective=False, visible_by=followup.as_of)
        for p in plans
    )
    assert history.query("SPY", timeframe="1m", session="exchange-23h", mode="FROZEN_DATA_REPLAY")
    args = [
        "settle",
        str(later_path / "brief.json"),
        "--snapshot",
        followup.snapshot_id,
        "--cache-root",
        str(local.root),
        "--json",
    ]
    runner = CliRunner()
    settled = runner.invoke(app, args)
    assert settled.exit_code == 0, (settled.output, settled.exception)
    result = json.loads(settled.output)["equity_intraday_plans"]
    assert {row["plan_digest"] for row in result} == {digest(p) for p in plans}
    assert all(sum(t["to_state"] == "TRIGGERED" for t in row["transitions"]) == 1 for row in result)
    assert json.loads(runner.invoke(app, args).output)["equity_intraday_plans"] == result
    summary = output / "summary.json"
    atomic_write(
        summary,
        canonical_json(
            {
                "scope": "FUNCTIONAL_TERMS_NOT_STRATEGY_OUTCOMES",
                "manifest_sha256": _sha(manifest),
                "package_sha256": package_source_digest(),
                "origin_brief": issued_read.brief_digest,
                "tracked_brief": readback.brief_digest,
                "source_snapshot_id": followup.snapshot_id,
                "settled": result,
                "repeated_equal": True,
            }
        ),
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(run(args.manifest.resolve(), args.output_dir.resolve()))
