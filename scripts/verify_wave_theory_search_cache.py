"""Compare long-window proof results with normal and zero retained interval cache."""

import argparse
from datetime import datetime
from pathlib import Path
from time import perf_counter

from elliottwaver.config import Settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.theory_grid import load_theory_grid, read_sealed_grid
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.util import atomic_write, canonical_json, digest

PROTOCOLS = Path("docs/protocols")


def compare(slot: str, output: Path, *, bridge: int) -> None:
    protocol = load_theory_grid(PROTOCOLS / "elliott-wave-history-v1.yaml")
    grid = read_sealed_grid(PROTOCOLS / "elliott-wave-history-grid-v1.json", protocol)
    cell = next((row for row in grid["slots"] if row["key"] == slot), None)
    if not cell or cell["split"] == "holdout" or cell["timeframe"] != "1d":
        raise ValueError("choose one registered non-holdout daily slot")
    if cell["status"] != "PRESENT":
        raise ValueError("cannot compare interval caches without a registered signal bar")
    sample = next(row for row in protocol.samples if row.key == cell["sample"])
    request = AnalysisRequest(
        symbol=sample.symbol,
        timeframe="1d",
        as_of=datetime.fromisoformat(cell["cutoff"]),
        bar_end_at=datetime.fromisoformat(cell["end"]),
        mode="FROZEN_DATA_REPLAY",
    )
    source = SnapshotStore(sample.root).load(sample.snapshot_id)
    prepared = prepare_bundle(request, source)
    if prepared.raw_bars[-1].bar_id != cell["signal_bar_id"] or len(prepared.bars) < 300:
        raise ValueError("long-window comparison requires at least 300 bars and the original slot")
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", max_analysis_bars=600),
        search=dict(max_expansions=180000, max_subwave_depth=1, max_bridge_intervals=bridge),
    )
    output.mkdir(parents=True, exist_ok=True)
    signatures, diagnostics = {}, {}
    for label, setting in (
        ("retained", settings),
        (
            "no-retention",
            settings.model_copy(
                update={
                    "search": settings.search.model_copy(
                        update={"classical_interval_cache_weight": 0}
                    )
                }
            ),
        ),
    ):
        start = perf_counter()
        context = AnalysisService(setting).analyze_with_context(request, prepared)
        result = context.result
        elapsed = perf_counter() - start
        dl = result.diagnostics
        # Compare the full ranked sets, including all attached proof and
        # guidance rows, and all non-accounting fields in the issued analysis.
        signatures[label] = {
            "business": digest(
                result.model_dump(
                    mode="json",
                    exclude={
                        "run_id",
                        "result_digest",
                        "analyzed_at",
                        "config_hash",
                        "diagnostics",
                    },
                )
            ),
            "qualified_count": len(context.qualified),
            "qualified": digest(context.qualified),
            "root_domain": digest(
                (
                    dl.candidates_found,
                    dl.anchors,
                    dl.anchor_times,
                    dl.pivot_counts,
                    dl.root_frontier_stop,
                    dl.truncation_reason,
                )
            ),
            "root_outlines": digest(dl.compound_outlines_deferred),
            "ambiguities": digest(dl.zigzag_ambiguities),
        }
        diagnostics[label] = {
            "resource_seconds": elapsed,
            "config_hash": result.config_hash,
            "diagnostics": dl.model_dump(mode="json"),
            "status": result.status,
        }
        archive = output / f"{label}.json"
        atomic_write(archive, result.model_dump_json() + "\n")
        if AnalysisResult.model_validate_json(archive.read_text()) != result:
            raise ValueError("analysis changed during archival round trip")
        print(
            label, result.status, dl.candidates_found, dl.expansions, round(elapsed, 2), flush=True
        )
        del context, result
    checks = {
        "both_complete": all(
            not row["diagnostics"]["search_truncated"] for row in diagnostics.values()
        ),
        "same_ranked_proof_set": signatures["retained"] == signatures["no-retention"],
        "retained_paths_exercised": bool(
            diagnostics["retained"]["diagnostics"]["interval_grammar_cache_hits"]
        ),
        "comparison_retains_no_intervals": (
            diagnostics["no-retention"]["diagnostics"]["interval_grammar_cache_hits"] == 0
        ),
        "nonempty_result": signatures["retained"]["qualified_count"] > 0,
    }
    atomic_write(
        output / "comparison.json",
        canonical_json(
            dict(
                slot=slot,
                source_snapshot_id=sample.snapshot_id,
                grid_digest=grid["grid_digest"],
                signal_bar_id=cell["signal_bar_id"],
                prepared_bars=len(prepared.bars),
                settings=settings.model_dump(mode="json"),
                signatures=signatures,
                runs=diagnostics,
                checks=checks,
            )
        )
        + "\n",
    )
    if not all(checks.values()):
        raise ValueError(f"long-window cache comparison not signed: {checks}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slot")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bridge", type=int, choices=(1, 3, 5), default=1)
    args = parser.parse_args()
    compare(args.slot, args.output, bridge=args.bridge)
