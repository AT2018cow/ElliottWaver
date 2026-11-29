"""Time actual report phases on one registered frozen cell, without a provider fetch."""

import argparse
import os
import resource
from collections import defaultdict
from contextlib import ExitStack
from functools import wraps
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import yaml

from elliottwaver import brief, service
from elliottwaver.engine import intraday_link
from elliottwaver.util import atomic_write, canonical_json, package_source_digest
from scripts import _search_usability_worker as worker
from scripts.compare_search_usability import CHECKPOINT_PREFIX, ROOT, Registration


class PhaseClock:
    """Measure nested phases without adding child elapsed time twice."""

    def __init__(self):
        self.stack = []
        self.stats = defaultdict(lambda: {"calls": 0, "inclusive_s": 0.0, "exclusive_s": 0.0})

    def around(self, target, phase, *, observe=None):
        @wraps(target)
        def timed(*args, **kwargs):
            name = phase(self.stack, args, kwargs) if callable(phase) else phase
            if observe is not None:
                observe(name, args, kwargs)
            entered = perf_counter()
            frame = [name, 0.0]
            self.stack.append(frame)
            try:
                return target(*args, **kwargs)
            finally:
                total = perf_counter() - entered
                self.stack.pop()
                row = self.stats[name]
                row["calls"] += 1
                row["inclusive_s"] += total
                row["exclusive_s"] += max(0.0, total - frame[1])
                if self.stack:
                    self.stack[-1][1] += total

        return timed


def measure(task: dict, rounds: int) -> list[dict]:
    main_timeframe = task["request"]["timeframe"]

    def analysis_phase(stack, args, kwargs):
        if any(frame[0] == "window_check" for frame in stack):
            return "window_analysis"
        request = args[1] if len(args) > 1 else kwargs["request"]
        return "primary_analysis" if request.timeframe == main_timeframe else "background_analysis"

    captured = []
    original_match = intraday_link.match_interval
    for _ in range(rounds):
        clock = PhaseClock()
        inputs = []
        link_queries = defaultdict(list)

        def note_input(phase, args, kwargs, *, rows=inputs):
            offset = 1 if phase.endswith("analysis") else 0
            request = args[offset] if len(args) > offset else kwargs["request"]
            bundle = args[offset + 1] if len(args) > offset + 1 else kwargs["bundle"]
            budget = kwargs.get("shared_budget")
            rows.append((phase, request, bundle, budget.expansions if budget else None))

        @wraps(original_match)
        def measure_link_query(left, right, allowed, bars, zigzags, *, rows=link_queries, **kwargs):
            local = kwargs["budget"]
            key = (
                left,
                right,
                allowed,
                id(bars),
                id(zigzags),
                id(kwargs["interval_cache"]),
                kwargs["depth"],
                kwargs["parent_path"],
            )
            entered = perf_counter()
            match = original_match(left, right, allowed, bars, zigzags, **kwargs)
            limited = local.truncated or local.denied_expansions > 0 or match.search_limited
            rows[key].append((perf_counter() - entered, bool(limited)))
            return match

        targets = (
            (worker.SnapshotStore, "load", "snapshot_read"),
            (worker, "prepare_bundle", "prepare"),
            (service, "prepare_bundle", "prepare"),
            (brief, "prepare_bundle", "prepare"),
            (service.AnalysisService, "analyze_with_context", analysis_phase),
            (brief, "_advanced_windows", "window_check"),
            (brief, "background_bundle", "background_resample"),
            (brief, "link_timeframes", "period_links"),
            (brief, "link_intraday_timeframes", "period_links"),
            (worker, "build_brief", "build_brief"),
            (worker, "publish_brief", "publish"),
            (worker, "read_brief_report", "read_back"),
        )
        with ExitStack() as patches:
            patches.enter_context(patch.object(intraday_link, "match_interval", measure_link_query))
            for owner, attr, phase in targets:
                patches.enter_context(
                    patch.object(
                        owner,
                        attr,
                        clock.around(
                            getattr(owner, attr),
                            phase,
                            observe=note_input
                            if attr in {"prepare_bundle", "analyze_with_context"}
                            else None,
                        ),
                    )
                )
            packet = worker.run_search_cell(task)
        fingerprints: dict[int, str] = {}
        call_trace = []
        for phase, request, bundle, spent in inputs:
            if id(bundle) not in fingerprints:
                fingerprints[id(bundle)] = bundle.snapshot_id
            call_trace.append(
                {
                    "phase": phase,
                    "request": request.model_dump(mode="json"),
                    "input_snapshot_id": fingerprints[id(bundle)],
                    "spent_budget": spent,
                }
            )
        groups = tuple(link_queries.values())
        repeats = [row for group in groups for row in group[1:]]
        captured.append(
            {
                "packet": packet,
                "phases": dict(clock.stats),
                "inputs": call_trace,
                "intraday_link_queries": {
                    "unique": len(groups),
                    "calls": sum(map(len, groups)),
                    "actual_match_s": sum(row[0] for group in groups for row in group),
                    "repeat_calls": len(repeats),
                    "repeat_s": sum(row[0] for row in repeats),
                    "repeats_of_completed": sum(
                        any(not row[1] for row in group[:i])
                        for group in groups
                        for i in range(1, len(group))
                    ),
                },
            }
        )
    return captured


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache-weight", type=int)
    args = parser.parse_args()
    if resource.getrlimit(resource.RLIMIT_AS)[0] == resource.RLIM_INFINITY:
        parser.error("set an address-space limit with prlimit before profiling")
    if args.rounds < 1 or args.out.exists():
        parser.error("choose positive rounds and a fresh output path")
    registration = Registration.model_validate_json(args.registration.read_bytes())
    cell = next((row for row in registration.cases if row.id == args.case), None)
    if cell is None or cell.request.mode != "FROZEN_DATA_REPLAY":
        parser.error("choose a registered frozen cell")
    for key in tuple(os.environ):
        if key.upper().startswith("ELLIOTTWAVER_"):
            del os.environ[key]
    sample = cell.source.model_dump(mode="json")
    sample["root"] = str((ROOT / sample["root"]).resolve())
    task = {
        **cell.model_dump(mode="json", exclude={"source", "id", "reason", "cohort"}),
        "sample": sample,
        "config_values": yaml.safe_load(args.config.read_bytes()),
        "change": {"axis": "classical_interval_cache_weight", "value": args.cache_weight}
        if args.cache_weight is not None
        else None,
        "expect_source_hash": package_source_digest(),
        "checkpoint_prefix": CHECKPOINT_PREFIX,
    }
    rows = measure(task, args.rounds)
    stable = len({r["packet"]["rounds"][0]["decision_signature"] for r in rows}) == 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        args.out,
        canonical_json(
            {
                "case": cell.id,
                "stable": stable,
                "network_fetch": "NOT_RUN",
                "rounds": rows,
            }
        ),
    )
    return 0 if stable else 1


if __name__ == "__main__":
    raise SystemExit(main())
