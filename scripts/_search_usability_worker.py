"""Offline cell execution for the search-usability comparison worker."""

import hashlib
import json
import resource
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import pyarrow

from elliottwaver.brief import build_brief
from elliottwaver.budget_reading import budget_baseline_identity
from elliottwaver.config import Settings
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.wave import WaveScenario
from elliottwaver.service import AnalysisService, engine_rules_version, prepare_bundle
from elliottwaver.util import digest, package_source_digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.brief_text import opening_reading


def _peak_rss_mib() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 3)


def _prefix(bundle: MarketDataBundle) -> dict:
    first, last = bundle.raw_bars[0], bundle.raw_bars[-1]
    return {
        "snapshot_id": bundle.snapshot_id,
        "price_coordinate_id": bundle.provenance.price_coordinate_id,
        "bar_count": len(bundle.bars),
        "first_start": first.start_at.isoformat(),
        "last_end": last.end_at.isoformat(),
        "last_session": last.session_date.isoformat(),
        "last_raw_id": last.bar_id,
        "last_available_at": last.usable_at.isoformat(),
        "last_observed_at": last.observed_at.isoformat() if last.observed_at is not None else None,
        "raw_digest": digest(bundle.raw_bars),
        "analysis_digest": digest(bundle.bars),
        "raw_context_digest": digest(bundle.raw_daily_context),
        "analysis_context_digest": digest(bundle.daily_context),
        "auxiliary_digest": digest(bundle.auxiliary),
        "sessions_digest": digest(bundle.sessions),
        "expected_grid_digest": digest(bundle.expected_bar_starts),
        "gaps": [gap.isoformat() for gap in missing_intervals(bundle)],
        "warnings": bundle.provenance.warnings,
    }


def _scenario(scenario: WaveScenario, prepared: MarketDataBundle) -> dict:
    structure = scenario.structure
    tip = scenario.developing_tip
    return {
        "scenario_id": scenario.scenario_id,
        "pattern": scenario.pattern_type,
        "variant": scenario.variant,
        "stage": scenario.stage,
        "pattern_direction": scenario.pattern_direction,
        "next_leg_bias": scenario.next_leg_bias,
        "parent_options": [option.model_dump(mode="json") for option in scenario.parent_options],
        "parent_position": [
            scenario.parent_context,
            scenario.parent_pattern,
            scenario.parent_degree,
            scenario.parent_wave_label,
        ],
        "endpoints": [
            {
                "label": wave.label,
                "raw_id": prepared.raw_bars[wave.pivot.index].bar_id,
                "confirmed_at": (
                    wave.pivot.confirmed_at.isoformat() if wave.pivot.confirmed_at else None
                ),
            }
            for wave in scenario.completed_waves
        ],
        "tip": {
            "raw_id": prepared.raw_bars[tip.index].bar_id,
            "price": tip.price,
            "state": tip.state,
        },
        "structure_status": structure.status if structure is not None else None,
        "proof_digest": digest(structure),
        "conditions": [row.model_dump(mode="json") for row in scenario.conditions],
        "target_zones": [row.model_dump(mode="json") for row in scenario.target_zones],
    }


def _candidate_diagnostics(
    ranked_before_display: tuple[WaveScenario, ...],
    displayed: tuple[WaveScenario, ...],
    prepared: MarketDataBundle,
) -> dict:
    pool = ranked_before_display
    return {
        "scenarios": [_scenario(row, prepared) for row in displayed],
        "displayed_triangle_projections": {
            row.scenario_id: {
                "scenario_id": row.scenario_id,
                "next_leg_bias": row.next_leg_bias,
                "conditions": [condition.model_dump(mode="json") for condition in row.conditions],
                "target_zones": [zone.model_dump(mode="json") for zone in row.target_zones],
            }
            for row in displayed
            if row.pattern_type == "TRIANGLE" and row.stage == "COMPLETE"
        },
        # Pool statistics must not reflect top_k-only proof or projection enrichment.
        "qualified_ids": sorted(row.scenario_id for row in pool),
        "qualified_by_next_leg": dict(Counter(row.next_leg_bias for row in pool)),
        "qualified_verified_by_next_leg": dict(
            Counter(
                row.next_leg_bias
                for row in pool
                if row.structure is not None and row.structure.status == "VERIFIED"
            )
        ),
        "qualified_by_direction": {
            direction: sorted(row.scenario_id for row in pool if row.next_leg_bias == direction)
            for direction in ("UP", "DOWN", "UNKNOWN")
        },
        "first_qualified_by_direction": {
            direction: _scenario(first, prepared)
            for direction in ("UP", "DOWN")
            if (first := next((row for row in pool if row.next_leg_bias == direction), None))
            is not None
        },
    }


def run_search_cell(task: dict) -> dict:
    """One setting and one cold process. No provider or live publisher is invoked."""
    started = perf_counter()
    pyarrow.set_cpu_count(1)
    pyarrow.set_io_thread_count(1)

    def checkpoint(stage: str) -> None:
        print(
            task["checkpoint_prefix"]
            + json.dumps(
                {
                    "stage": stage,
                    "elapsed_s": perf_counter() - started,
                    "peak_rss_mib": _peak_rss_mib(),
                }
            ),
            file=sys.stderr,
            flush=True,
        )

    source_hash = package_source_digest()
    if source_hash != task["expect_source_hash"]:
        raise ValueError("worker package differs from the registered checkout")
    config = Settings(**task["config_values"])
    if config.analysis.engine_profile != "classical_v1":
        raise ValueError("search usability comparisons require classical_v1 explicitly")
    if change := task["change"]:
        search = type(config.search).model_validate(
            {**config.search.model_dump(), change["axis"]: change["value"]}
        )
        if getattr(config.search, change["axis"]) == getattr(search, change["axis"]):
            raise ValueError("a perturbation must change exactly one actual setting")
        config = config.model_copy(update={"search": search})

    sample = task["sample"]
    store = SnapshotStore(Path(sample["root"]))
    snapshot_id = sample["snapshot_id"]
    manifest_path = store.root / "snapshots" / snapshot_id / "manifest.json"
    manifest = manifest_path.read_bytes()
    source = store.load(snapshot_id)
    if manifest_path.read_bytes() != manifest:
        raise ValueError("source manifest changed during verification")
    actual = (
        source.instrument.canonical_symbol,
        source.provenance.feed,
        source.provenance.adjustment,
        source.timeframe,
    )
    if actual != item_identity(sample):
        raise ValueError("snapshot identity differs from the registered source")
    scoped = sample.get("session_scope")
    if bool(scoped) != bool(source.instrument.scoped_us_calendar):
        raise ValueError("snapshot and registration differ on whether the market is scoped")
    if scoped:
        from elliottwaver.evaluation.theory_grid import TheorySessionScope

        binding = TheorySessionScope.model_validate(scoped)
        if (
            not binding.matches(source)
            or binding.calendar_version != source.provenance.calendar_version
        ):
            raise ValueError("snapshot identity differs from the registered session scope")
    request = AnalysisRequest.model_validate(task["request"])
    if request.symbol != source.instrument.canonical_symbol or request.mode not in {
        "FROZEN_DATA_REPLAY",
        "LIVE",
    }:
        raise ValueError("unregistered symbol or replay mode")
    if request.mode == "LIVE" and request.evidence_as_of is None:
        raise ValueError("a LIVE clock simulation requires its exact receipt cutoff")
    loaded = perf_counter()
    run = None
    read_back_s = publish_s = None
    if task["entrypoint"] == "analyze":
        prepared = prepare_bundle(request, source)
        prepared_at = perf_counter()
        checkpoint("PREPARED")
        context = AnalysisService(config).analyze_with_context(request, prepared)
        result, qualified = context.result, context.ranked_before_display
        analyzed_at = perf_counter()
        checkpoint("ANALYZED")
        stages = {"prepare_s": prepared_at - loaded, "analyze_s": analyzed_at - prepared_at}
    else:
        # A simulated LIVE object is never published as an actual receipt.
        run = build_brief(
            request,
            source,
            config,
            intraday_issued_at=request.knowledge_cutoff if request.mode == "LIVE" else None,
            outlook_issued_at=request.knowledge_cutoff if request.mode == "LIVE" else None,
        )
        prepared, result = run.prepared, run.result
        qualified = run.ranked_before_display
        built_at = perf_counter()
        checkpoint("BRIEF_BUILT")
        stages = {"brief_build_s": built_at - loaded}
        if request.mode == "FROZEN_DATA_REPLAY":
            with TemporaryDirectory(prefix="search-usability-") as directory:
                path = publish_brief(run, Path(directory), formats=("md", "html"))
                published_at = perf_counter()
                saved_brief, saved_result = read_brief_report(path)
                read_back_s = perf_counter() - published_at
                publish_s = published_at - built_at
                if (
                    saved_brief.brief_digest != run.brief.brief_digest
                    or saved_result.result_digest != result.result_digest
                ):
                    raise ValueError("published brief does not match the frozen decision")
                checkpoint("REPORT_VERIFIED")

    last = prepared.raw_bars[-1]
    expected = task.get("signal_bar_id")
    if request.timeframe == "1w" and source.timeframe == "1d":
        signal = next((bar for bar in source.raw_bars if bar.end_at == last.end_at), None)
    else:
        signal = last
    if expected is not None and (signal is None or signal.bar_id != expected):
        raise ValueError("result did not use the registered source signal bar")
    if (
        start := task.get("prepared_start")
    ) is not None and last.start_at != datetime.fromisoformat(start):
        raise ValueError("result did not use the registered prepared interval start")
    if scoped:
        from elliottwaver.data.scoped_forecast_calendar import forecast_signal_phase

        phase = forecast_signal_phase(
            sample["symbol"],
            binding.profile,
            request.timeframe,
            last.session_date,
            last.start_at,
            last.end_at,
        )
        if phase is None or phase != task.get("signal_phase"):
            raise ValueError("result did not use the registered exchange phase")

    periods = {}
    if run is not None:
        for name in ("weekly", "background"):
            if period := getattr(run.brief, name):
                periods[name] = {
                    "period": period.model_dump(mode="json"),
                    "market_cutoff": request.as_of.isoformat(),
                    "evidence_cutoff": request.knowledge_cutoff.isoformat(),
                    "prepared": (
                        _prefix(run.weekly_prepared)
                        if name == "weekly" and run.weekly_prepared is not None
                        else None
                    ),
                }
    decision = {
        "status": result.status,
        "result_digest": result.result_digest,
        "brief_digest": run.brief.brief_digest if run is not None else None,
        "brief_reading": (
            run.brief.reading.model_dump(mode="json")
            if run is not None and run.brief.reading is not None
            else None
        ),
        "brief_opening": opening_reading(run.brief) if run is not None else (),
        "scope": result.observation_scope.model_dump(mode="json")
        if result.observation_scope
        else None,
        "diagnostics": result.diagnostics.model_dump(mode="json"),
        "display_limit": request.top_k or config.analysis.top_k,
        **_candidate_diagnostics(qualified, result.scenarios, prepared),
        "periods": periods,
    }
    return {
        "source": {
            **sample,
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "files": json.loads(manifest)["files"],
        },
        "request": request.model_dump(mode="json"),
        "evidence_mode": "LIVE_CLOCK_SIMULATION" if request.mode == "LIVE" else request.mode,
        "prepared": {
            **_prefix(prepared),
            **({"signal_phase": phase, "session_scope": scoped} if scoped else {}),
        },
        "engine_version": engine_rules_version(config),
        "computation_hash": config.computation_hash,
        "non_search_config_digest": digest(config.model_dump(mode="json", exclude={"search"})),
        "source_hash": source_hash,
        "brief_budget_identity": budget_baseline_identity(run.brief) if run is not None else None,
        "search": config.search.model_dump(mode="json"),
        "rounds": [
            {
                **decision,
                "decision_signature": digest(decision),
                "measurements": {
                    "load_s": loaded - started,
                    **stages,
                    "publish_s": publish_s,
                    "read_back_s": read_back_s,
                    "total_worker_s": perf_counter() - started,
                    "peak_rss_mib": _peak_rss_mib(),
                    "address_space_limit_mib": resource.getrlimit(resource.RLIMIT_AS)[0] // 1024**2,
                },
            }
        ],
    }


def item_identity(sample: dict) -> tuple[str, ...]:
    return tuple(sample[key] for key in ("symbol", "feed", "adjustment", "timeframe"))
