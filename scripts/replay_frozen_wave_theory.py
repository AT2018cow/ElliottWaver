"""Replay verified theory slots serially against the release wheel and the candidate."""

import argparse
import fcntl
import hashlib
import json
import math
import os
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from uuid import uuid4

from elliottwaver.config import load_settings
from elliottwaver.errors import InputError
from elliottwaver.evaluation.theory_grid import load_theory_grid, read_sealed_grid
from elliottwaver.evaluation.theory_seal import (
    make_candidate_seal,
    read_candidate_seal,
)
from elliottwaver.util import atomic_write, canonical_json, digest

WORKER = Path(__file__).with_name("_wave_theory_replay_worker.py").resolve()
CHECKPOINT_PREFIX = "WAVE_REPLAY_CHECKPOINT "
CHECKPOINT_STAGES = {"PREPARED", "ANALYZED", "BRIEF_BUILT", "REPORT_VERIFIED"}
FAILED_SLOTS = {"UNPAIRED", "CANDIDATE_FAILED"}
SUCCESSFUL_SLOTS = {"PAIRED", "CANDIDATE_RECORDED"}


def _last_checkpoint(stderr: str | bytes | None) -> dict | None:
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    for line in reversed((stderr or "").splitlines()):
        if not line.startswith(CHECKPOINT_PREFIX):
            continue
        try:
            checkpoint = json.loads(line[len(CHECKPOINT_PREFIX) :])
        except json.JSONDecodeError:
            continue
        stage = checkpoint.get("stage") if isinstance(checkpoint, dict) else None
        if isinstance(stage, str) and stage in CHECKPOINT_STAGES:
            return checkpoint
    return None


def run_worker(
    task: dict,
    *,
    import_path: Path,
    timeout_s: float,
    root: Path,
    memory_mib: int | None = None,
    isolate_settings: bool = False,
) -> dict:
    env = {
        **{
            key: value
            for key, value in os.environ.items()
            if not isolate_settings or not key.upper().startswith("ELLIOTTWAVER_")
        },
        "PYTHONPATH": str(import_path),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
    }
    command = (sys.executable, str(WORKER))
    if memory_mib is not None:
        limit = memory_mib * 1024 * 1024
        command = ("prlimit", f"--as={limit}:{limit}", "--", *command)
    try:
        result = subprocess.run(
            command,
            input=canonical_json(task),
            cwd=root,
            env=env,
            timeout=timeout_s,
            capture_output=True,
            text=True,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        outcome = {"outcome": "TIMEOUT", "timeout_s": timeout_s}
        if checkpoint := _last_checkpoint(exc.stderr):
            outcome["last_checkpoint"] = checkpoint
        return outcome
    if result.returncode != 0:
        outcome = {
            "outcome": "WORKER_FAILED",
            "returncode": result.returncode,
            "detail": result.stderr[-2000:],
        }
        if checkpoint := _last_checkpoint(result.stderr):
            outcome["last_checkpoint"] = checkpoint
        return outcome
    try:
        payload = json.loads(result.stdout)
        if (
            isinstance(payload, dict)
            and isinstance(payload.get("rounds"), list)
            and (task.get("purpose") != "search_usability_v1" or len(payload["rounds"]) == 1)
        ):
            return {**payload, "outcome": "RECORDED"}
        return {"outcome": "INVALID_RESULT", "detail": "worker did not return replay records"}
    except json.JSONDecodeError:
        return {"outcome": "INVALID_RESULT", "detail": result.stdout[-500:]}


def _percentiles(values: list[float]) -> dict:
    return {"p50": median(values), "p95": sorted(values)[math.ceil(0.95 * len(values)) - 1]}


def _comparable_phase(left: dict, right: dict) -> bool:
    return (
        left["status"] == right["status"] == "OK"
        and bool(left["scenarios"] and right["scenarios"])
        and right["verified_depth"] >= left["verified_depth"]
        and not (left["truncated"] or right["truncated"])
    )


def _valid_measurements(row: dict, *, published: bool) -> bool:
    fields = ("analysis_s", "brief_s", "peak_rss_mib")
    if published:
        fields += ("publish_s", "read_back_s")
    return (
        type(row.get("expansions")) is int
        and row["expansions"] >= 0
        and all(
            type(value := row.get(name)) in (float, int) and math.isfinite(value) and value > 0
            for name in fields
        )
    )


def _comparable_briefs(left: dict, right: dict) -> bool:
    return (
        left.get("brief_status") == right.get("brief_status") == "OK"
        and bool(left.get("cards") and right.get("cards"))
        and left.get("brief_truncated") is False
        and right.get("brief_truncated") is False
        and left.get("brief_cutoff_parts") == right.get("brief_cutoff_parts") == []
        and type(left.get("brief_verified_depth")) is int
        and type(right.get("brief_verified_depth")) is int
        and right["brief_verified_depth"] >= left["brief_verified_depth"]
    )


def _keeps_brief_period_coverage(left: dict, right: dict) -> bool:
    earlier, current = left.get("brief_periods"), right.get("brief_periods")
    expected = {"weekly", "background"}
    if (
        not isinstance(earlier, dict)
        or not isinstance(current, dict)
        or earlier.keys() != expected
        or current.keys() != expected
    ):
        return False
    for name in expected:
        old, new = earlier[name], current[name]
        if old is None or old["status"] not in {"OK", "UNCLEAR"}:
            continue
        if (
            new is None
            or new["status"] not in {"OK", "UNCLEAR"}
            or any(
                old[field] != new[field]
                for field in ("timeframe", "market_asof", "input_snapshot_id")
            )
            or (old["status"] == "OK" and new["status"] != "OK")
            or (old["cards"] > 0 and new["cards"] == 0)
            or new["verified_depth"] < old["verified_depth"]
        ):
            return False
    return True


def _performance_pair_issue(left: dict, right: dict, rounds: int) -> str | None:
    a, b = left["rounds"], right["rounds"]
    cold_a, cold_b = left.get("cold"), right.get("cold")
    if len(a) != rounds or not cold_a or not cold_b:
        return "INCOMPLETE_ROUNDS"
    signal = a[0]["signal_bar_id"]
    if any(row.get("signal_bar_id") != signal for row in (*a, *b, cold_a, cold_b)):
        return "INPUT_MISMATCH"
    prepared_signal = a[0].get("prepared_signal_bar_id")
    if not prepared_signal or any(
        row.get("prepared_signal_bar_id") != prepared_signal for row in (*a, *b, cold_a, cold_b)
    ):
        return "INPUT_MISMATCH"
    hot = tuple(zip(a, b, strict=True))
    if not _comparable_phase(cold_a, cold_b) or any(
        not _comparable_briefs(x, y) for x, y in (*hot, (cold_a, cold_b))
    ):
        return "NOT_COMPARABLE_OR_LIMITED"
    if any(not _keeps_brief_period_coverage(x, y) for x, y in (*hot, (cold_a, cold_b))):
        return "BRIEF_COVERAGE_REGRESSION"
    if (
        not _valid_measurements(cold_a, published=False)
        or not _valid_measurements(cold_b, published=False)
        or any(not _valid_measurements(row, published=True) for row in (*a, *b))
    ):
        return "INCOMPLETE_TIMINGS"
    return None


def _coverage(rows: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for row in rows:
        slot = row["slot"]
        groups[(slot["sample"], slot.get("timeframe", ""), slot.get("split", ""))].append(row)
    result = []
    for (sample, timeframe, split), cells in sorted(groups.items()):
        group = {
            "sample": sample,
            "timeframe": timeframe,
            "split": split,
            "grid_slots": len(cells),
            "coverage_statuses": dict(
                Counter(cell["slot"].get("status", "UNKNOWN") for cell in cells)
            ),
        }
        for side in ("baseline", "candidate"):
            workers = [cell.get(side, {}) for cell in cells]
            first = [worker["rounds"][0] for worker in workers if worker.get("rounds")]
            expansions = [row["expansions"] for row in first if type(row.get("expansions")) is int]
            group[side] = {
                "worker_outcomes": dict(Counter(row.get("outcome", "NOT_RUN") for row in workers)),
                "analyzed_slots": len(first),
                "analysis_statuses": dict(Counter(row["status"] for row in first)),
                "patterns_by_slot": dict(
                    Counter(pattern for row in first for pattern in set(row.get("patterns", ())))
                ),
                "verified_depth_by_slot": dict(
                    Counter(str(row["verified_depth"]) for row in first)
                ),
                "search_limited_slots": sum(row["truncated"] is True for row in first),
                "expansions": _percentiles(expansions) if expansions else None,
                "brief_slots": sum(row.get("brief_status") is not None for row in first),
                "brief_limited_slots": sum(row.get("brief_truncated") is True for row in first),
            }
        result.append(group)
    return result


def summarize(
    rows: list[dict],
    expected_rows: int,
    policy,
    *,
    performance: bool,
    required_groups: set[tuple[str, str]] | None = None,
    candidate_only: bool = False,
) -> dict:
    """Estimate speed on identical usable inputs, keeping all other outcomes explicit."""
    excluded = Counter()
    pairs = defaultdict(list)
    paired_rows = [] if candidate_only else rows
    for row in paired_rows:
        slot = row["slot"]
        group_key = slot["sample"], slot.get("timeframe", "")
        left, right = (row.get(side, {}) for side in ("baseline", "candidate"))
        if any(x.get("outcome") != "RECORDED" for x in (left, right)):
            excluded[(*group_key, row.get("pair_issue", row["outcome"]))] += 1
            continue
        a, b = left["rounds"], right["rounds"]
        reason = None
        signal = row["slot"].get("signal_bar_id")
        if (
            not a
            or len(a) != len(b)
            or left["prefix_snapshot_id"] != right["prefix_snapshot_id"]
            or any(x["signal_bar_id"] != y["signal_bar_id"] for x, y in zip(a, b, strict=True))
            or (signal is not None and any(x["signal_bar_id"] != signal for x in a))
            or any(
                x.get("prepared_signal_bar_id") != y.get("prepared_signal_bar_id")
                for x, y in zip(a, b, strict=True)
            )
        ):
            reason = "INPUT_MISMATCH"
        elif any(not _comparable_phase(x, y) for x, y in zip(a, b, strict=True)):
            reason = "NOT_COMPARABLE_OR_LIMITED"
        elif performance:
            reason = _performance_pair_issue(left, right, policy.rounds)
        if reason:
            excluded[(*group_key, reason)] += 1
        else:
            pairs[group_key].append((left, right))
    groups = []
    metrics = (
        ("analysis_s", "rounds"),
        ("brief_s", "rounds"),
        ("publish_s", "rounds"),
        ("analysis_s", "cold"),
        ("brief_s", "cold"),
    )
    for (sample, timeframe), cells in sorted(pairs.items()):
        times = {}
        for field, phase in metrics:
            sides = []
            for side in (0, 1):
                samples = []
                for cell in cells:
                    records = cell[side]["rounds"] if phase == "rounds" else [cell[side]["cold"]]
                    samples.extend(r[field] for r in records if r and r[field] is not None)
                sides.append(samples)
            if all(sides):
                a, b = map(_percentiles, sides)
                name = field if phase == "rounds" else f"cold_{field}"
                times[name] = {
                    "baseline": a,
                    "candidate": b,
                    "p95_ratio": b["p95"] / max(a["p95"], 1e-12),
                }
        groups.append(
            {
                "sample": sample,
                **({"timeframe": timeframe} if timeframe else {}),
                "paired_slots": len(cells),
                "times": times,
                "peak_rss_mib": [
                    max(r["peak_rss_mib"] for cell in cells for r in cell[side]["rounds"])
                    for side in (0, 1)
                ],
            }
        )
    required = ("analysis_s", "brief_s", "cold_analysis_s", "cold_brief_s")
    pass_gate = (
        performance
        and len(rows) == expected_rows
        and (set(pairs) == required_groups if required_groups is not None else len(groups) >= 4)
        and not excluded
        and all(
            group["paired_slots"] >= policy.min_cases
            and "publish_s" in group["times"]
            and all(
                field in group["times"]
                and group["times"][field]["p95_ratio"] <= policy.p95_multiplier
                for field in required
            )
            for group in groups
        )
    )
    return {
        "requested_slots": expected_rows,
        "processed_slots": len(rows),
        "successful_timings": groups,
        "unpaired_slots": [
            {"sample": s, **({"timeframe": t} if t else {}), "reason": r, "count": n}
            for (s, t, r), n in sorted(excluded.items())
        ],
        "coverage_by_group": _coverage(rows),
        "p95_gate": "PASS" if pass_gate else "NOT_MET" if performance else "DIAGNOSTIC_ONLY",
    }


def _performance_keys(protocol, grid: dict) -> tuple[str, ...]:
    """Reproduce the preselection from coverage alone, without loading quotes."""
    samples = {sample.key: sample for sample in protocol.samples}
    if samples.keys() != grid["selection"].keys():
        raise ValueError("performance selection omits or adds a registered sample")
    selected = []
    for name, sample in samples.items():
        eligible = sorted(
            (
                row["key"]
                for row in grid["slots"]
                if row["sample"] == name
                and row["timeframe"] == sample.timeframe
                and row["split"] == "holdout"
                and row["status"] == "PRESENT"
                and row["available_bars"] >= protocol.performance.min_prefix_bars
            ),
            key=lambda key: (digest([protocol.sampling_seed, key]), key),
        )
        expected = eligible[: protocol.performance.min_cases]
        registered = grid["selection"][name]
        if registered["performance"] != expected or registered["eligible_before_analysis"] != len(
            eligible
        ):
            raise ValueError(f"performance selection differs for {name}")
        selected.extend(expected)
    return tuple(selected)


def _row_digest(scope: dict, row: dict) -> str:
    return digest([scope, {key: value for key, value in row.items() if key != "row_digest"}])


def _attempt_digest(scope: dict, attempt: dict) -> str:
    return digest([scope, {key: value for key, value in attempt.items() if key != "digest"}])


def _memory_limits() -> dict[str, str | None]:
    limits = {"memory.max": None, "memory.swap.max": None}
    try:
        group = next(
            line[3:]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
        path = Path("/sys/fs/cgroup") / group.lstrip("/")
        for field in limits:
            limits[field] = (path / field).read_text().strip()
    except (OSError, StopIteration):
        pass
    return limits


def _checked_resume(path: Path, scope: dict, slots: dict[str, dict]) -> dict:
    saved = json.loads(path.read_text(encoding="utf-8"))
    rows = saved["rows"]
    keys = scope["slots"]
    if (
        saved["scope"] != scope
        or not isinstance(rows, list)
        or len(rows) > len(keys)
        or any(
            row["slot"] != slots[key] or row["row_digest"] != _row_digest(scope, row)
            for row, key in zip(rows, keys, strict=False)
        )
    ):
        raise ValueError("existing output scope or slot receipt differs")
    originals = {row["slot"]["key"]: row for row in rows}
    attempts = saved.get("retry_attempts", [])
    if not isinstance(attempts, list):
        raise ValueError("existing retry ledger differs")
    seen = set()
    recovered = set()
    for attempt in attempts:
        key = attempt["slot_key"]
        original = originals.get(key)
        retry = attempt["row"]
        if (
            attempt["attempt_id"] in seen
            or key in recovered
            or original is None
            or original["outcome"] not in FAILED_SLOTS
            or attempt["original_row_digest"] != original["row_digest"]
            or not math.isfinite(attempt["worker_timeout_s"])
            or attempt["worker_timeout_s"] <= 0
            or attempt["digest"] != _attempt_digest(scope, attempt)
            or (
                retry is not None
                and (
                    retry["slot"] != original["slot"]
                    or retry["row_digest"] != _row_digest(scope, retry)
                    or retry["outcome"] not in FAILED_SLOTS | SUCCESSFUL_SLOTS
                )
            )
        ):
            raise ValueError("existing retry attempt or slot receipt differs")
        seen.add(attempt["attempt_id"])
        if retry is not None and retry["outcome"] in SUCCESSFUL_SLOTS:
            recovered.add(key)
    return {"scope": scope, "rows": rows, "retry_attempts": attempts}


def _recovered_rows(attempts: list[dict]) -> dict[str, dict]:
    return {
        attempt["slot_key"]: row
        for attempt in attempts
        if (row := attempt["row"]) is not None and row["outcome"] in SUCCESSFUL_SLOTS
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("protocol", "grid", "candidate-config", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--wheel", type=Path, help="Baseline wheel for paired replay")
    parser.add_argument("--wheel-sha256", help="Verified SHA-256 of the baseline wheel")
    parser.add_argument("--seal", type=Path, help="candidate seal required for any holdout slot")
    selected = parser.add_mutually_exclusive_group(required=True)
    selected.add_argument("--slot", action="append", help="Repeat to select explicit grid slots")
    selected.add_argument(
        "--preset", choices=("performance", "historical", "development", "calibration")
    )
    parser.add_argument(
        "--candidate-only",
        action="store_true",
        help="Replay explicitly selected slots without requiring a baseline wheel",
    )
    parser.add_argument("--analysis-only", action="store_true")
    parser.add_argument(
        "--require-legacy-p95",
        action="store_true",
        help="Enforce the archived relative P95 benchmark, not daily release acceptance",
    )
    parser.add_argument("--timeout-seconds", type=float, default=75)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--retry-slot",
        action="append",
        default=[],
        help="Explicitly retry a failed recorded slot in the same --resume scope",
    )
    parser.add_argument(
        "--retry-timeout-seconds",
        type=float,
        help="Worker timeout for these diagnostic retries only",
    )
    args = parser.parse_args()
    performance = args.preset == "performance"
    if not math.isfinite(args.timeout_seconds) or args.timeout_seconds <= 0:
        parser.error("use a finite positive worker timeout")
    if args.retry_slot and (not args.resume or len(set(args.retry_slot)) != len(args.retry_slot)):
        parser.error("--retry-slot requires --resume and distinct slot keys")
    if args.retry_timeout_seconds is not None and (
        not args.retry_slot
        or not math.isfinite(args.retry_timeout_seconds)
        or args.retry_timeout_seconds <= 0
    ):
        parser.error("--retry-timeout-seconds requires --retry-slot and a finite positive timeout")
    if args.analysis_only and performance:
        parser.error("performance must measure summary building and publishing")
    if args.require_legacy_p95 and not performance:
        parser.error("--require-legacy-p95 requires --preset performance")
    if args.candidate_only:
        if not args.slot or args.wheel or args.wheel_sha256:
            parser.error("--candidate-only requires explicit --slot and no baseline wheel")
    elif not args.wheel or not args.wheel_sha256:
        parser.error("paired replay requires --wheel and --wheel-sha256")
    root = Path.cwd().resolve()
    try:
        protocol = load_theory_grid(args.protocol)
        grid = read_sealed_grid(args.grid, protocol)
        slots = {row["key"]: row for row in grid["slots"]}
        if performance:
            keys = list(_performance_keys(protocol, grid))
        elif args.preset in {"development", "calibration"}:
            keys = [key for key, slot in slots.items() if slot["split"] == args.preset]
        else:
            keys = args.slot or list(slots)
        if not keys or len(set(keys)) != len(keys) or any(key not in slots for key in keys):
            raise ValueError("empty, unknown, or repeated slot selection")
        if args.seal is None and any(slots[key]["split"] == "holdout" for key in keys):
            raise ValueError(
                "holdout replay requires the precommitted --seal before opening inputs"
            )
        settings = load_settings(args.candidate_config)
        candidate = make_candidate_seal(grid["grid_digest"], settings)
        if args.seal is not None:
            read_candidate_seal(args.seal, candidate)
        targets = [
            ("candidate", root / "src", args.candidate_config, None, settings.computation_hash)
        ]
        baseline_meta = {}
        if not args.candidate_only:
            wheel = args.wheel.resolve()
            baseline_sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
            if baseline_sha != args.wheel_sha256.lower():
                raise ValueError("baseline wheel SHA-256 differs")
            baseline = protocol.baseline.profiles[protocol.performance.baseline_profile]
            baseline_settings = load_settings(root / baseline.config if baseline.config else None)
            if baseline_settings.computation_hash != baseline.computation_hash:
                raise ValueError("baseline configuration differs from the registered profile")
            if performance and (
                settings.search.max_expansions != baseline.max_expansions
                or settings.analysis.max_analysis_bars
                != baseline_settings.analysis.max_analysis_bars
                or settings.analysis.history_years != baseline_settings.analysis.history_years
                or settings.search.beam_width != baseline_settings.search.beam_width
            ):
                raise ValueError(
                    "paired performance requires the sealed lookback, beam and expansion budgets"
                )
            targets.insert(
                0,
                (
                    "baseline",
                    wheel,
                    baseline.config,
                    baseline.engine_version,
                    baseline.computation_hash,
                ),
            )
            baseline_meta = {
                "baseline_sha256": baseline_sha,
                "baseline_config_hash": baseline.computation_hash,
                # The registered release wheel predates the receipt grace field.
                "baseline_report_policy_hash": digest(
                    baseline_settings.index_guidance.model_dump(
                        mode="json", exclude={"daily_receipt_grace_minutes"}
                    )
                ),
            }
        meta = {
            "grid_digest": grid["grid_digest"],
            "mode": protocol.mode,
            "slots": keys,
            **baseline_meta,
            "candidate_only": args.candidate_only,
            "candidate_source_hash": candidate.candidate_source_hash,
            "candidate_config_hash": candidate.candidate_config_hash,
            "candidate_report_policy_hash": candidate.candidate_report_policy_hash,
            "candidate_seal_digest": candidate.seal_digest if args.seal else None,
            "adapter_hash": digest([Path(__file__).read_text(), WORKER.read_text()]),
            "preset": args.preset,
            "analysis_only": args.analysis_only,
            "worker_timeout_s": args.timeout_seconds,
        }
        if protocol.protocol_version == "2":
            meta["sample_calendars"] = {
                key: row["calendar_version"] for key, row in grid["samples"].items()
            }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        lock_path = args.out.with_name(args.out.name + ".lock")
        with lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("another replay is writing this output") from exc
            return _run_replay(args, root, protocol, meta, slots, targets, performance=performance)
    except (InputError, ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))


def _run_replay(args, root, protocol, meta, slots, targets, *, performance: bool) -> int:
    keys = meta["slots"]
    if args.out.exists():
        if not args.resume:
            raise ValueError("output exists; use --resume for the same scope")
        out = _checked_resume(args.out, meta, slots)
    elif args.resume:
        raise ValueError("--resume requires an existing replay checkpoint")
    else:
        out = {"scope": meta, "rows": [], "retry_attempts": []}
    rows, attempts = out["rows"], out["retry_attempts"]
    originals = {row["slot"]["key"]: row for row in rows}
    recovered = _recovered_rows(attempts)
    for key in args.retry_slot:
        if (
            key in recovered
            or key not in originals
            or originals[key]["outcome"] not in FAILED_SLOTS
        ):
            raise ValueError(f"Retry requires a recorded, unresolved failed slot: {key}")
    samples = {sample.key: sample for sample in protocol.samples}
    required = (
        {(sample.key, sample.timeframe) for sample in samples.values()} if performance else None
    )

    def save() -> None:
        out["summary"] = summarize(
            rows,
            len(keys),
            protocol.performance,
            performance=performance,
            required_groups=required,
            candidate_only=args.candidate_only,
        )
        out["summary"]["release_gate"] = "NOT_EVALUATED"
        if attempts:
            out["summary"]["diagnostic_recovery"] = {
                "recovered_slots": sorted(recovered),
                "attempt_outcomes": dict(
                    Counter(
                        attempt["row"]["outcome"] if attempt["row"] is not None else "UNFINISHED"
                        for attempt in attempts
                    )
                ),
                "coverage_by_group": _coverage(
                    [recovered.get(row["slot"]["key"], row) for row in rows]
                ),
                "included_in_p95_gate": False,
            }
        atomic_write(args.out, canonical_json(out) + "\n")

    def run_slot(key: str, timeout_s: float) -> dict:
        slot = slots[key]
        row = {"slot": slot}
        if not all(slot.get(field) for field in ("cutoff", "end", "signal_bar_id")) or (
            slot.get("session_scope") is not None and slot["status"] != "PRESENT"
        ):
            row["outcome"] = slot["status"]
        else:
            sample = samples[slot["sample"]]
            shared = {
                "slot": slot,
                "checkout": str(root),
                "sample": {
                    **sample.model_dump(mode="json"),
                    "root": str((root / sample.root).resolve()),
                },
                "rounds": protocol.performance.rounds if performance else 1,
                "warm_up": performance,
                "analysis_only": args.analysis_only,
                "checkpoint_prefix": None if performance else CHECKPOINT_PREFIX,
                "formats": protocol.performance.display_formats,
            }
            if sample.session_scope is not None:
                windows = protocol.decision_windows[
                    "intraday" if sample.timeframe.endswith("m") else "daily"
                ]
                shared["scope_calendar_window"] = (windows.development[0], windows.holdout[1])
            shared["sample"]["archive_calendar_version"] = meta.get("sample_calendars", {}).get(
                sample.key
            )
            for name, path, config, version, signature in targets:
                if name == "baseline" and sample.session_scope is not None:
                    # The pre-23-hour release cannot interpret these input or identity contracts.
                    row[name] = {"outcome": "BASELINE_SCOPE_UNSUPPORTED"}
                    continue
                row[name] = run_worker(
                    {
                        **shared,
                        "wheel": str(path) if name == "baseline" else None,
                        "config": str((root / config).resolve()) if config else None,
                        "expect_hash": signature,
                        "expect_engine": version,
                        "expect_wheel_sha256": meta.get("baseline_sha256")
                        if name == "baseline"
                        else None,
                        "expect_source_hash": meta["candidate_source_hash"]
                        if name == "candidate"
                        else None,
                        "expect_report_policy_hash": meta[f"{name}_report_policy_hash"],
                    },
                    import_path=path,
                    timeout_s=timeout_s,
                    root=root,
                )
                evidence = row[name]
                expected = {
                    "computation_hash": signature,
                    "report_policy_hash": meta[f"{name}_report_policy_hash"],
                }
                if name == "baseline":
                    expected.update(engine_version=version, wheel_sha256=meta["baseline_sha256"])
                else:
                    expected.update(source_hash=meta["candidate_source_hash"])
                if sample.session_scope is not None:
                    expected.update(session_scope=slot["session_scope"], signal_phase=slot["phase"])
                if evidence["outcome"] == "RECORDED" and any(
                    evidence.get(field) != value for field, value in expected.items()
                ):
                    evidence["outcome"] = "IDENTITY_MISMATCH"
                if args.retry_slot and evidence["outcome"] == "RECORDED":
                    rounds = evidence.get("rounds")
                    if (
                        not evidence.get("prefix_snapshot_id")
                        or not isinstance(rounds, list)
                        or len(rounds) != shared["rounds"]
                        or any(
                            not isinstance(record, dict)
                            or record.get("signal_bar_id") != slot["signal_bar_id"]
                            or not isinstance(record.get("status"), str)
                            or type(record.get("verified_depth")) is not int
                            for record in rounds
                        )
                    ):
                        evidence["outcome"] = "INVALID_RESULT"
            if args.candidate_only:
                row["outcome"] = (
                    "CANDIDATE_RECORDED"
                    if row["candidate"]["outcome"] == "RECORDED"
                    else "CANDIDATE_FAILED"
                )
            else:
                row["outcome"] = (
                    "PAIRED"
                    if all(row[side]["outcome"] == "RECORDED" for side in ("baseline", "candidate"))
                    else "UNPAIRED"
                )
                if row["baseline"]["outcome"] == "BASELINE_SCOPE_UNSUPPORTED":
                    row["pair_issue"] = "BASELINE_SCOPE_UNSUPPORTED"
                if (
                    args.retry_slot
                    and row["outcome"] == "PAIRED"
                    and row["baseline"]["prefix_snapshot_id"]
                    != row["candidate"]["prefix_snapshot_id"]
                ):
                    row.update(outcome="UNPAIRED", pair_issue="INPUT_MISMATCH")
        row["row_digest"] = _row_digest(meta, row)
        return row

    if not args.out.exists():
        save()  # Record the scope even if interrupted before the first result.
    if args.retry_slot:
        timeout_s = args.retry_timeout_seconds or args.timeout_seconds
        for key in args.retry_slot:
            attempt = {
                "attempt_id": uuid4().hex,
                "slot_key": key,
                "original_row_digest": originals[key]["row_digest"],
                "worker_timeout_s": timeout_s,
                "memory_limits": _memory_limits(),
                "row": None,
            }
            attempt["digest"] = _attempt_digest(meta, attempt)
            attempts.append(attempt)
            save()
            row = run_slot(key, timeout_s)
            attempt["row"] = row
            attempt["digest"] = _attempt_digest(meta, attempt)
            if row["outcome"] in SUCCESSFUL_SLOTS:
                recovered[key] = row
            save()
            print(key, attempt["attempt_id"], row["outcome"], flush=True)
    else:
        for key in keys[len(rows) :]:
            row = run_slot(key, args.timeout_seconds)
            rows.append(row)
            save()
            print(key, row["outcome"], flush=True)
    # An already-complete resume must not reuse a stale or edited summary.
    save()
    print(canonical_json(out["summary"]))
    if args.retry_slot and any(key not in recovered for key in args.retry_slot):
        return 2
    if args.slot and any(
        row["outcome"] in FAILED_SLOTS and row["slot"]["key"] not in recovered for row in rows
    ):
        return 2
    return 1 if args.require_legacy_p95 and out["summary"]["p95_gate"] != "PASS" else 0


if __name__ == "__main__":
    raise SystemExit(main())
