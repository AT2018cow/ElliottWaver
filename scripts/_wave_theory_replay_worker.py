"""Single-process replay adapter usable with the sealed release wheel or this checkout."""

import hashlib
import json
import resource
import sys
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from elliottwaver import service as service_module
from elliottwaver.brief import build_brief
from elliottwaver.config import load_settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report


def _rusage_mib() -> float:
    # The repository's replay machine runs Linux, where ru_maxrss is KiB.
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 3)


def _verified_depth(analysis) -> int:
    return max(
        (item.structure.verified_depth for item in analysis.scenarios if item.structure),
        default=0,
    )


def _brief_cutoffs(brief, main_result) -> tuple[str, ...]:
    """An OK primary analysis does not certify every panel in a brief."""
    parts = []
    if brief.status == "SEARCH_LIMITED" or main_result.diagnostics.search_truncated:
        parts.append("MAIN")
    for attribute, name in (("weekly", "WEEKLY"), ("background", "BACKGROUND")):
        if getattr(getattr(brief, attribute, None), "status", None) == "SEARCH_LIMITED":
            parts.append(name)
    comparison = getattr(brief, "window_comparison", None)
    if any(row.status == "SEARCH_LIMITED" for row in getattr(comparison, "participants", ())):
        parts.append("WINDOW_COMPARISON")
    if any(
        row.reason.startswith("SEARCH_LIMITED:") for row in getattr(brief, "wave_relations", ())
    ):
        parts.append("CROSS_TIMEFRAME")
    return tuple(parts)


def _brief_periods(brief) -> dict:
    periods = {}
    for name in ("weekly", "background"):
        period = getattr(brief, name, None)
        periods[name] = (
            {
                "timeframe": period.timeframe,
                "market_asof": period.market_asof.isoformat(),
                "input_snapshot_id": period.input_snapshot_id,
                "status": period.status,
                "cards": len(period.cards),
                "verified_depth": max(
                    (card.structure.verified_depth for card in period.cards if card.structure),
                    default=0,
                ),
            }
            if period is not None
            else None
        )
    return periods


def _verify_signal(slot: dict, source, prepared) -> tuple[str, str]:
    """A weekly slot is registered against its last constituent daily bar."""
    original = source.raw_bars[-1]
    start, end = (datetime.fromisoformat(slot[field]) for field in ("start", "end"))
    if (
        not original.is_final
        or original.bar_id != slot["signal_bar_id"]
        or original.end_at != end
        or original.session_date.isoformat() != slot["session"]
    ):
        raise ValueError("source signal bar differs from the frozen grid")
    last = prepared.raw_bars[-1]
    if last.start_at != start or last.end_at != end or last.session_date != original.session_date:
        raise ValueError("prepared interval differs from the frozen grid")
    if slot["timeframe"] == "1w" and source.timeframe == "1d":
        week = original.session_date.isocalendar()[:2]
        expected = (
            tuple(date.fromisoformat(day) for day in slot["constituent_sessions"])
            if slot.get("session_scope")
            else tuple(day for day in source.sessions if day.isocalendar()[:2] == week)
        )
        constituents = tuple(
            bar for bar in prepared.raw_daily_context if start <= bar.start_at < end
        )
        if (
            not constituents
            or tuple(bar.session_date for bar in constituents) != expected
            or constituents[-1].bar_id != original.bar_id
        ):
            raise ValueError("prepared week does not contain the sealed daily close and full week")
    elif last.bar_id != original.bar_id:
        raise ValueError("prepared signal bar differs from the frozen grid")
    return original.bar_id, last.bar_id


def _verified_worker_identity(task: dict, config, wheel_path: str | None) -> dict[str, str]:
    engine = service_module.engine_rules_version(config)
    if expected := task.get("expect_engine"):
        if engine != expected:
            raise ValueError("replay analysis engine differs from the sealed profile")
    identities = {"engine_version": engine, "computation_hash": config.computation_hash}
    if expected_policy := task.get("expect_report_policy_hash"):
        if wheel_path:
            from elliottwaver.util import digest

            policy_hash = digest(config.index_guidance.model_dump(mode="json"))
        else:
            from elliottwaver.evaluation.theory_seal import report_policy_hash

            policy_hash = report_policy_hash(config)
        if policy_hash != expected_policy:
            raise ValueError("worker report policy differs from the registered benchmark")
        identities["report_policy_hash"] = policy_hash
    if wheel_path and (expected_wheel := task.get("expect_wheel_sha256")):
        wheel_sha256 = hashlib.sha256(Path(wheel_path).read_bytes()).hexdigest()
        if wheel_sha256 != expected_wheel:
            raise ValueError("worker wheel SHA-256 differs from the sealed baseline")
        identities["wheel_sha256"] = wheel_sha256
    if not wheel_path and (expected_source := task.get("expect_source_hash")):
        from elliottwaver.util import package_source_digest

        source_hash = package_source_digest()
        if source_hash != expected_source:
            raise ValueError("worker candidate source differs from the seal")
        identities["source_hash"] = source_hash
    return identities


def main() -> int:
    task = json.load(sys.stdin)
    if task.get("purpose") == "search_usability_v1":
        from _search_usability_worker import run_search_cell

        print(json.dumps(run_search_cell(task)))
        return 0
    started_at = perf_counter()
    checkpoint_prefix = task.get("checkpoint_prefix")

    def checkpoint(stage: str) -> None:
        if checkpoint_prefix:
            print(
                checkpoint_prefix
                + json.dumps(
                    {
                        "stage": stage,
                        "elapsed_s": round(perf_counter() - started_at, 3),
                        "peak_rss_mib": _rusage_mib(),
                    }
                ),
                file=sys.stderr,
                flush=True,
            )

    slot = task["slot"]
    wheel_path = task.get("wheel")
    implementation = str(Path(service_module.__file__).resolve())
    if wheel_path and not implementation.startswith(wheel_path + "/"):
        raise ValueError("the baseline was not imported from the sealed release wheel")
    if not wheel_path and not implementation.startswith(task["checkout"] + "/src/"):
        raise ValueError("the candidate was not imported from this checkout")
    config = load_settings(Path(task["config"]) if task["config"] else None)
    if task["expect_hash"] and config.computation_hash != task["expect_hash"]:
        raise ValueError("replay configuration does not match its sealed computation hash")
    if not wheel_path and config.analysis.engine_profile != "classical_v1":
        raise ValueError("the candidate settings must select classical_v1")
    worker_identity = _verified_worker_identity(task, config, wheel_path)

    cutoff = datetime.fromisoformat(slot["cutoff"])
    signal_end = datetime.fromisoformat(slot["end"])
    sample = task["sample"]
    snapshot = SnapshotStore(Path(sample["root"])).load(sample["snapshot_id"])
    if (
        snapshot.instrument.canonical_symbol != sample["symbol"]
        or snapshot.provenance.feed != sample["feed"]
        or snapshot.provenance.adjustment != sample["adjustment"]
        or snapshot.timeframe != sample["timeframe"]
        or (
            sample.get("archive_calendar_version") is not None
            and snapshot.provenance.calendar_version != sample["archive_calendar_version"]
        )
        or (
            sample.get("asset_type") is not None
            and snapshot.instrument.asset_type != sample["asset_type"]
        )
    ):
        raise ValueError("snapshot identity does not match the frozen slot input")
    session_scope = slot.get("session_scope")
    if session_scope != sample.get("session_scope"):
        raise ValueError("snapshot request and theory slot have different session scopes")
    if session_scope:
        # Import only for the new contract so v1 grids still run in old wheels.
        from elliottwaver.data.calendar import load_calendar
        from elliottwaver.data.scoped_forecast_calendar import forecast_signal_phase
        from elliottwaver.evaluation.theory_grid import TheorySessionScope

        binding = TheorySessionScope.model_validate(session_scope)
        start, end = (date.fromisoformat(day) for day in task["scope_calendar_window"])
        loaded_calendar = load_calendar(snapshot.instrument, start, end)
        if (
            not binding.matches(snapshot)
            or loaded_calendar.version != binding.calendar_version
            or slot["phase"]
            != forecast_signal_phase(
                sample["symbol"],
                binding.profile,
                slot["timeframe"],
                date.fromisoformat(slot["session"]),
                datetime.fromisoformat(slot["start"]),
                signal_end,
            )
        ):
            raise ValueError("theory slot does not match its declared exchange session interval")
    # Older AnalysisRequest has no specific bar-end pin. Physically truncate
    # both versions at the exact same bar, before either prepares the input.
    matched = tuple(
        (bar, raw)
        for bar, raw in zip(snapshot.bars, snapshot.raw_bars, strict=True)
        if bar.end_at <= signal_end and raw.end_at <= signal_end
    )
    if not matched:
        raise ValueError("signal bar falls outside the verified source")
    bars, raw = zip(*matched, strict=True)
    source = snapshot.model_copy(update={"bars": bars, "raw_bars": raw})
    request = AnalysisRequest(
        symbol=sample["symbol"],
        timeframe=slot["timeframe"],
        as_of=cutoff,
        mode="FROZEN_DATA_REPLAY",
        **({"bar_end_at": signal_end} if session_scope else {}),
    )
    prepared = prepare_bundle(request, source)
    signal_id, prepared_signal_id = _verify_signal(slot, source, prepared)
    service = AnalysisService(config)
    checkpoint("PREPARED")

    def execute(*, publish: bool) -> dict:
        started = perf_counter()
        analysis = service.analyze_prepared(request, prepared)
        analyzed = perf_counter()
        checkpoint("ANALYZED")
        if task["analysis_only"]:
            run, built, published = None, analyzed, analyzed
        else:
            run = build_brief(request, source, config)
            built = perf_counter()
            checkpoint("BRIEF_BUILT")
            if (
                run.brief.last_bar_id != prepared.bars[-1].bar_id
                or run.brief.last_bar_end_at != signal_end
                or run.prepared.raw_bars[-1].bar_id != prepared_signal_id
            ):
                raise ValueError("brief was not built on the registered interval")
            if publish:
                with TemporaryDirectory(prefix="wave-theory-replay-") as path:
                    # The publisher always includes its JSON contracts. It
                    # accepts only explicit human-readable formats here.
                    formats = tuple(name for name in task["formats"] if name != "json")
                    directory = publish_brief(run, Path(path), formats=formats)
                    published = perf_counter()
                    saved, saved_result = read_brief_report(directory)
                    if (
                        saved.brief_digest != run.brief.brief_digest
                        or saved.last_bar_id != run.brief.last_bar_id
                        or saved_result.result_digest != run.result.result_digest
                    ):
                        raise ValueError("published replay no longer matches the signal or result")
                    reread = perf_counter()
                    checkpoint("REPORT_VERIFIED")
            else:
                published = built
        cutoff_parts = _brief_cutoffs(run.brief, run.result) if run else None
        return {
            "analysis_s": analyzed - started,
            "brief_s": None if run is None else built - analyzed,
            "publish_s": None if not publish else published - built,
            "read_back_s": None if not publish else reread - published,
            "status": analysis.status,
            "brief_status": run.brief.status if run else None,
            "brief_digest": run.brief.brief_digest if run else None,
            "brief_periods": _brief_periods(run.brief) if run else None,
            "brief_verified_depth": _verified_depth(run.result) if run else None,
            "brief_truncated": bool(cutoff_parts) if run else None,
            "brief_cutoff_parts": list(cutoff_parts) if cutoff_parts is not None else None,
            "cards": len(run.brief.cards) if run else None,
            "result_digest": analysis.result_digest,
            "analysis_engine_version": analysis.engine_version,
            "signal_bar_id": signal_id,
            "prepared_signal_bar_id": prepared_signal_id,
            "scenarios": len(analysis.scenarios),
            "verified_depth": _verified_depth(analysis),
            "patterns": sorted({item.pattern_type for item in analysis.scenarios}),
            "expansions": analysis.diagnostics.expansions,
            "geometry_expansions": getattr(analysis.diagnostics, "geometry_expansions", None),
            "compound_outlines_deferred": sum(
                row.outlines
                for row in getattr(analysis.diagnostics, "compound_outlines_deferred", ())
            ),
            "proof_expansions": getattr(analysis.diagnostics, "proof_expansions", None),
            "mandatory_capacity_stops": getattr(
                analysis.diagnostics, "mandatory_capacity_stops", None
            ),
            "root_paths_deferred": getattr(analysis.diagnostics, "root_paths_deferred", None),
            "root_paths_resumed": getattr(analysis.diagnostics, "root_paths_resumed", None),
            "root_dead_ends": getattr(analysis.diagnostics, "root_dead_ends", None),
            "orthodox_backbones_reused": getattr(
                analysis.diagnostics, "orthodox_backbones_reused", None
            ),
            "root_frontier_stop": (
                stop.model_dump(mode="json")
                if (stop := getattr(analysis.diagnostics, "root_frontier_stop", None)) is not None
                else None
            ),
            "frontier_proof_expansions": getattr(
                analysis.diagnostics, "frontier_proof_expansions", None
            ),
            "frontier_proof_attempts": getattr(
                analysis.diagnostics, "frontier_proof_attempts", None
            ),
            "frontier_proofs_reused": getattr(analysis.diagnostics, "frontier_proofs_reused", None),
            "interval_rule_cache_hits": getattr(
                analysis.diagnostics, "interval_rule_cache_hits", None
            ),
            "interval_grammar_cache_hits": getattr(
                analysis.diagnostics, "interval_grammar_cache_hits", None
            ),
            "interval_stop_cache_hits": getattr(
                analysis.diagnostics, "interval_stop_cache_hits", None
            ),
            "anchor_unreachable_branches": getattr(
                analysis.diagnostics, "anchor_unreachable_branches", None
            ),
            "truncated": analysis.diagnostics.search_truncated,
            "cutoffs": analysis.diagnostics.truncation_reason,
            "peak_rss_mib": _rusage_mib(),
        }

    cold = execute(publish=False) if task["warm_up"] else None
    rounds = [
        execute(publish=bool(task["formats"] and not task["analysis_only"]))
        for _ in range(task["rounds"])
    ]
    records = rounds if cold is None else [cold, *rounds]
    if len({row["result_digest"] for row in records}) != 1:
        raise ValueError("frozen analysis result changed across repeated rounds")
    if len({row["brief_digest"] for row in records}) != 1:
        raise ValueError("frozen report decision changed across repeated rounds")
    if worker_identity != _verified_worker_identity(task, config, wheel_path):
        raise ValueError("worker implementation identity changed during replay")
    print(
        json.dumps(
            {
                "module": implementation,
                **worker_identity,
                "prefix_snapshot_id": prepared.snapshot_id,
                "rounds": rounds,
                "cold": cold,
                **(
                    {"session_scope": session_scope, "signal_phase": slot["phase"]}
                    if session_scope
                    else {}
                ),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
