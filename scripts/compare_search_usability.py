"""Run serial, resumable search comparisons without changing the sealed theory grid."""

import argparse
import fcntl
import hashlib
import json
import math
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.budget_reading import (
    BudgetReference,
    BudgetSessionScope,
    budget_cache_path,
    read_budget_reference,
)
from elliottwaver.config import CLASSICAL_STRATIFIED_ID
from elliottwaver.evaluation.theory_grid import TheorySessionScope
from elliottwaver.schemas.market import AnalysisRequest, Contract
from elliottwaver.timeframes import Timeframe
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from scripts.replay_frozen_wave_theory import CHECKPOINT_PREFIX, WORKER, run_worker

ROOT = Path(__file__).resolve().parents[1]
NAME = r"^[a-z0-9][a-z0-9-]{0,63}$"
CHECKSUM = r"^[a-f0-9]{64}$"


class Source(Contract):
    root: str
    snapshot_id: str = Field(pattern=CHECKSUM)
    symbol: str
    feed: str
    adjustment: str
    timeframe: Timeframe
    session_scope: TheorySessionScope | None = Field(None, exclude_if=lambda value: value is None)


class Cell(Contract):
    id: str = Field(pattern=NAME)
    reason: str = Field(min_length=1)
    cohort: Literal["development", "calibration", "diagnostic", "synthetic"]
    entrypoint: Literal["analyze", "brief"]
    source: Source
    request: AnalysisRequest
    signal_bar_id: str | None = None
    prepared_start: AwareDatetime | None = None
    signal_phase: str | None = Field(None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def registered_request(self):
        if self.request.symbol != self.source.symbol:
            raise ValueError("request symbol differs from the source")
        allowed_period = self.request.timeframe == self.source.timeframe or (
            self.request.timeframe == "1w" and self.source.timeframe == "1d"
        )
        if not allowed_period:
            raise ValueError("request timeframe differs from the source")
        if self.request.mode == "LIVE":
            if self.cohort != "synthetic" or self.request.evidence_as_of is None:
                raise ValueError("LIVE is only accepted as an explicit synthetic clock simulation")
        elif self.request.mode != "FROZEN_DATA_REPLAY":
            raise ValueError("no certified point-in-time replay in this manifest")
        if self.signal_bar_id is not None and self.request.bar_end_at is None:
            raise ValueError("a registered signal bar requires an exact interval end")
        if self.source.session_scope is not None and not (
            self.signal_phase and self.signal_bar_id and self.prepared_start
        ):
            raise ValueError(
                "a scoped comparison requires a registered phase and exact signal interval"
            )
        if self.signal_phase is not None and self.source.session_scope is None:
            raise ValueError("a signal phase requires a registered session scope")
        return self


class Perturbation(Contract):
    id: str = Field(pattern=NAME)
    axis: Literal[
        "max_expansions",
        "classical_max_candidates",
        "beam_width",
        "classical_interval_cache_weight",
        "classical_retention_policy",
    ]
    value: Annotated[int, Field(strict=True, ge=0)] | Literal["stratified_v1"]

    @model_validator(mode="after")
    def compatible_axis_value(self):
        if (self.axis == "classical_retention_policy") != (self.value == "stratified_v1"):
            raise ValueError("the stratified policy is a separate, non-numeric perturbation")
        return self


class Registration(Contract):
    schema_version: Literal["1.0"]
    cases: tuple[Cell, ...] = Field(min_length=1)
    perturbations: tuple[Perturbation, ...] = ()

    @model_validator(mode="after")
    def unique_keys(self):
        for group in (self.cases, self.perturbations):
            if len({row.id for row in group}) != len(group):
                raise ValueError("registration IDs must be unique")
        if any(row.id == "baseline" for row in self.perturbations):
            raise ValueError("baseline is reserved")
        return self


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _selected(available: tuple, requested: list[str] | None) -> tuple:
    if not requested:
        return available
    if unknown := set(requested) - {row.id for row in available}:
        raise ValueError(f"unknown names: {', '.join(sorted(unknown))}")
    return tuple(row for row in available if row.id in requested)


def _read_receipt(path: Path, signature: str) -> dict:
    row = json.loads(path.read_text())
    claimed = row.pop("receipt_digest")
    if claimed != digest(row) or row["task_digest"] != signature:
        raise ValueError(f"invalid saved comparison receipt: {path}")
    return row


def _write_receipt(path: Path, signature: str, result: dict) -> dict:
    row = {"task_digest": signature, "result": result}
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, canonical_json({**row, "receipt_digest": digest(row)}))
    return row


def _repeat_status(rows: list[dict]) -> str:
    if any(row.get("outcome") != "RECORDED" for row in rows):
        return "INCOMPLETE"
    if len(rows) < 2:
        return "NOT_CHECKED"
    identities = {
        digest((row["source"], row["prepared"], row["rounds"][0]["decision_signature"]))
        for row in rows
    }
    return "MATCH" if len(identities) == 1 else "MISMATCH"


_SCENARIO_FIELDS = (
    "scenario_id",
    "pattern",
    "variant",
    "stage",
    "pattern_direction",
    "next_leg_bias",
    "endpoints",
    "tip",
    "parent_position",
    "parent_options",
    "structure_status",
    "proof_digest",
    "conditions",
    "target_zones",
)


def _scenario_delta(before: dict | None, after: dict | None) -> dict:
    if before is None or after is None:
        fields = ["available"] if before != after else []
    else:
        fields = [key for key in _SCENARIO_FIELDS if before.get(key) != after.get(key)]
    return {"before": before, "after": after, "changed_fields": fields}


def _decision_delta(old: dict, new: dict) -> dict:
    shown = min(3, old["display_limit"], new["display_limit"])
    unexamined = list(range(shown + 1, 4))
    before, after = old["scenarios"][:shown], new["scenarios"][:shown]
    ranks = [
        {
            "rank": index + 1,
            **_scenario_delta(
                before[index] if index < len(before) else None,
                after[index] if index < len(after) else None,
            ),
        }
        for index in range(max(len(before), len(after)))
    ]
    old_qualified, new_qualified = (
        set(old.get("qualified_ids", ())),
        set(new.get("qualified_ids", ())),
    )
    witnesses = {}
    pools = {}
    for direction in ("UP", "DOWN", "UNKNOWN"):
        previous, current = (
            set(row.get("qualified_by_direction", {}).get(direction, ())) for row in (old, new)
        )
        pools[direction] = {
            "before_count": len(previous),
            "after_count": len(current),
            "gained_count": len(current - previous),
            "lost_count": len(previous - current),
            "before_verified": old.get("qualified_verified_by_next_leg", {}).get(direction, 0),
            "after_verified": new.get("qualified_verified_by_next_leg", {}).get(direction, 0),
        }
        if direction != "UNKNOWN":
            witnesses[direction] = _scenario_delta(
                old.get("first_qualified_by_direction", {}).get(direction),
                new.get("first_qualified_by_direction", {}).get(direction),
            )
    old_triangles, new_triangles = (
        row.get("displayed_triangle_projections", {}) for row in (old, new)
    )
    triangle_changes = []
    for scenario_id in sorted(old_triangles.keys() | new_triangles.keys()):
        delta = _scenario_delta(old_triangles.get(scenario_id), new_triangles.get(scenario_id))
        if delta["changed_fields"]:
            triangle_changes.append({"scenario_id": scenario_id, **delta})
    if (
        old["status"] != new["status"]
        or any(row["changed_fields"] for row in ranks)
        or any(row["changed_fields"] for row in witnesses.values())
        or triangle_changes
    ):
        finding = "CHANGED"
    elif unexamined:
        finding = "PARTIAL_RANK_COVERAGE"
    elif not before and not after:
        finding = "NO_RANKED_CANDIDATES"
    else:
        finding = "UNCHANGED_IN_PAIR"
    return {
        "finding": finding,
        "search_status": {"before": old["status"], "after": new["status"]},
        "top_three": ranks,
        "unexamined_ranks": unexamined,
        "displayed_triangle_projection_changes": triangle_changes,
        "best_qualified_by_direction": witnesses,
        "baseline_top_three_missing_from_qualified_pool": [
            row["scenario_id"]
            for row in before
            if row["scenario_id"] in old_qualified - new_qualified
        ],
        "qualified_pool": pools,
        "qualified_pool_changed": old_qualified != new_qualified,
    }


def _comparison(baseline: dict, variant: dict, axis: str) -> dict:
    if any(row.get("outcome") != "RECORDED" for row in (baseline, variant)):
        return {"comparison": "INCOMPLETE"}
    inputs = (
        "source",
        "request",
        "prepared",
        "evidence_mode",
        "source_hash",
        "non_search_config_digest",
    )
    differences = [key for key in inputs if baseline[key] != variant[key]]
    changed_engine = None
    if baseline["engine_version"] != variant["engine_version"]:
        if (
            axis == "classical_retention_policy"
            and baseline["search"].get(axis) == "first_seen"
            and variant["search"].get(axis) == "stratified_v1"
            and variant["engine_version"]
            == f"{baseline['engine_version']}/{CLASSICAL_STRATIFIED_ID}"
        ):
            changed_engine = CLASSICAL_STRATIFIED_ID
        else:
            differences.append("engine_version")
    previous, current = baseline["search"], variant["search"]
    search_axes = sorted(
        key
        for key in previous.keys() | current.keys()
        if key not in previous or key not in current or previous[key] != current[key]
    )
    if axis not in previous or axis not in current:
        differences.append("unregistered_search_axis")
    if differences or search_axes != [axis]:
        return {
            "comparison": "INPUT_MISMATCH",
            "input_changes": differences,
            "changed_search_settings": search_axes,
        }
    old, new = (row["rounds"][0] for row in (baseline, variant))
    return {
        "comparison": "SAME_INPUT",
        "changed_search_settings": search_axes,
        "setting": {"axis": axis, "before": previous[axis], "after": current[axis]},
        **({"registered_engine_change": changed_engine} if changed_engine else {}),
        "changed_main_fields": [
            field
            for field in ("status", "scope", "scenarios", "diagnostics")
            if old[field] != new[field]
        ],
        "decision_delta": _decision_delta(old, new),
    }


_BIAS = {"UP": "偏上", "DOWN": "偏下", "UNKNOWN": "未定"}
_PAIR = {
    "CHANGED": "本次对照有变化",
    "UNCHANGED_IN_PAIR": "本次对照未变",
    "NO_RANKED_CANDIDATES": "两侧均无可比较候选",
    "PARTIAL_RANK_COVERAGE": "只比较了部分排名，不能判定前三未变",
}
_REPEATS = {
    "MATCH": "复跑一致",
    "MISMATCH": "复跑结果不一致",
    "INCOMPLETE": "复跑记录不完整",
    "NOT_CHECKED": "只运行一次，未做复跑",
}
_CHANGE = {
    "available": "有无候选",
    "scenario_id": "数法身份",
    "pattern": "浪型",
    "variant": "亚型",
    "stage": "阶段",
    "pattern_direction": "浪型方向",
    "next_leg_bias": "下一段",
    "endpoints": "端点",
    "tip": "发展端点",
    "parent_position": "父位",
    "parent_options": "父位备选",
    "structure_status": "证明状态",
    "proof_digest": "证明内容",
    "conditions": "关键条件",
    "target_zones": "候选价区",
}


def _comparison_markdown(cases: dict) -> str:
    lines = [
        "# 冻结行情的单设置对照",
        "",
        "每对固定输入、两道时钟和非搜索配置。正常对照每次只变一个设置。"
        "「本次对照未变」只描述已比较的主备和方向代表，不表示搜索完毕或结果更可信。",
        "",
    ]
    for case_id, case in cases.items():
        lines.extend((f"## {case_id}", ""))
        baseline = case["variants"]["baseline"]
        lines.append(
            f"- 基线复跑：{_REPEATS[baseline['repeat']]}（{', '.join(baseline['outcomes'])}）。"
        )
        for label, record in case["variants"].items():
            if (pair := record["pair"]) is None:
                continue
            repeat = record["repeat"]
            lines.append(
                f"- `{label}` 对照组复跑：{_REPEATS[repeat]}（{', '.join(record['outcomes'])}）。"
            )
            if {baseline["repeat"], repeat} & {"INCOMPLETE", "MISMATCH"}:
                lines.append("  - 至少一侧未通过复跑检查，不采用首轮结果作结论。")
                continue
            if pair["comparison"] != "SAME_INPUT":
                lines.append(f"  - 未做有效对照（{pair['comparison']}）。")
                continue
            setting, delta = pair["setting"], pair["decision_delta"]
            status = delta["search_status"]
            lines.append(
                f"  - `{setting['axis']}` {setting['before']} → {setting['after']}。"
                f"{_PAIR[delta['finding']]}。状态 {status['before']} → {status['after']}。"
            )
            if unexamined := delta["unexamined_ranks"]:
                ranks = "、".join(str(rank) for rank in unexamined)
                lines.append(f"  - 受展示上限限制，未检查第 {ranks} 名。")
            if missing := delta["baseline_top_three_missing_from_qualified_pool"]:
                lines.append(
                    f"  - 原前三有 {len(missing)} 项未见于新合格池，不等于已被硬规则否决。"
                )
            for row in delta["top_three"]:
                if not row["changed_fields"]:
                    continue
                before, after = (row[side] for side in ("before", "after"))
                left, right = (
                    _BIAS.get(item.get("next_leg_bias"), "未定") if item else "无候选"
                    for item in (before, after)
                )
                fields = "、".join(_CHANGE[key] for key in row["changed_fields"])
                lines.append(f"  - 排名 {row['rank']}：{left} → {right}。变化项：{fields}。")
            for bias, row in delta["best_qualified_by_direction"].items():
                if row["changed_fields"]:
                    fields = "、".join(_CHANGE[key] for key in row["changed_fields"])
                    lines.append(f"  - {_BIAS[bias]}的首个合格候选变化：{fields}。")
            for row in delta["displayed_triangle_projection_changes"]:
                fields = "、".join(
                    "进出展示范围" if field == "available" else _CHANGE[field]
                    for field in row["changed_fields"]
                )
                lines.append(
                    f"  - 展示层三角形 `{row['scenario_id']}` 变化：{fields}。不计入合格池方向变化。"
                )
            pools = delta["qualified_pool"]
            lines.append(
                "  - 展示增强前的合格池方向计数："
                + "，".join(
                    f"{_BIAS[bias]} {pools[bias]['before_count']} → {pools[bias]['after_count']}"
                    for bias in ("UP", "DOWN", "UNKNOWN")
                )
                + "。"
            )
        lines.append("")
    lines.append("精确条件、候选价区、证明身份和各方向代表见同目录 `summary.json`。")
    return "\n".join(lines) + "\n"


def _cache_budget_reference(root: Path, run_id: str, case: Cell, rows: dict, summary: dict) -> None:
    record = summary.get("retain-8000")
    if case.request.timeframe != "1d" or record is None:
        return
    pair = record["pair"]
    if pair["comparison"] != "SAME_INPUT":
        return
    setting = pair["setting"]
    if (setting["axis"], setting["after"]) != ("classical_max_candidates", 8000):
        return
    baseline = rows["baseline"][0]
    delta = pair["decision_delta"]
    scope = case.source.session_scope
    binding = (
        BudgetSessionScope(
            profile=scope.profile,
            instrument_id=scope.instrument_id,
            nominal_delay_minutes=scope.nominal_delay_minutes,
        )
        if scope
        else None
    )
    reference = BudgetReference(
        run_id=run_id,
        case_id=case.id,
        symbol=case.source.symbol,
        feed=case.source.feed,
        adjustment=case.source.adjustment,
        entrypoint=case.entrypoint,
        mode=baseline["evidence_mode"],
        last_end_at=baseline["prepared"]["last_end"],
        market_session=baseline["prepared"]["last_session"],
        market_cutoff=case.request.as_of,
        evidence_cutoff=case.request.knowledge_cutoff,
        recorded_at=datetime.now(UTC),
        source_hash=baseline["source_hash"],
        baseline_identity=baseline.get("brief_budget_identity"),
        old_limit=setting["before"],
        new_limit=8000,
        repeated=summary["baseline"]["repeat"] == record["repeat"] == "MATCH",
        ranks=tuple(
            {
                "rank": item["rank"],
                "before": (item["before"] or {}).get("next_leg_bias"),
                "after": (item["after"] or {}).get("next_leg_bias"),
                "changed": bool(item["changed_fields"]),
            }
            for item in delta["top_three"]
        ),
        unexamined_ranks=tuple(delta["unexamined_ranks"]),
        finding=delta["finding"],
        session_scope=binding,
    )
    series = (reference.symbol, reference.feed, reference.adjustment)
    paths = []
    if reference.mode == "FROZEN_DATA_REPLAY":
        paths.append(budget_cache_path(root, *series, session_scope=binding))
    if reference.entrypoint == "brief" and reference.baseline_identity:
        paths.append(
            budget_cache_path(
                root, *series, baseline_identity=reference.baseline_identity, session_scope=binding
            )
        )
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            previous = read_budget_reference(path)
            if (
                previous is None
                or previous.mode != reference.mode
                or (previous.last_end_at, previous.entrypoint == "brief", previous.recorded_at)
                <= (reference.last_end_at, reference.entrypoint == "brief", reference.recorded_at)
            ):
                atomic_write(
                    path, canonical_json({"reference": reference, "digest": digest(reference)})
                )


def execute(args: argparse.Namespace) -> tuple[Path, bool]:
    reg_bytes = args.registration.read_bytes()
    config_bytes = args.config.read_bytes()
    registration = Registration.model_validate_json(reg_bytes)
    config = yaml.safe_load(config_bytes)
    if (
        not isinstance(config, dict)
        or (config.get("analysis") or {}).get("engine_profile") != "classical_v1"
    ):
        raise ValueError("the explicit YAML must select classical_v1")
    cases = _selected(registration.cases, args.case)
    changes = () if args.baseline_only else _selected(registration.perturbations, args.variant)
    variants = {"baseline": None, **{row.id: row for row in changes}}
    source_hash = package_source_digest()
    manifest = {
        "schema_version": "1.0",
        "registration_sha256": _sha(reg_bytes),
        "config_sha256": _sha(config_bytes),
        "source_hash": source_hash,
        "runner_sha256": {
            path.name: _sha(path.read_bytes())
            for path in (
                Path(__file__),
                WORKER,
                WORKER.with_name("_search_usability_worker.py"),
                WORKER.with_name("replay_frozen_wave_theory.py"),
            )
        },
        "cases": [row.id for row in cases],
        "variants": list(variants),
        "repeat": args.repeat,
        "timeout_s": args.timeout_seconds,
        "worker_address_space_mib": args.memory_mib,
    }
    run_id = args.run_id or digest(manifest)[:20]
    output = args.output_root / run_id
    output.mkdir(parents=True, exist_ok=True)
    with (output / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (identity := output / "run_manifest.json").is_file():
            if json.loads(identity.read_text()) != manifest:
                raise ValueError("run registration changed; use a fresh --run-id")
        else:
            atomic_write(identity, canonical_json(manifest))
        summary = {}
        valid = True
        cache_rows = []
        for case in cases:
            sample = case.source.model_dump(mode="json")
            sample["root"] = str((ROOT / sample["root"]).resolve())
            complete = {}
            for label, change in variants.items():
                task = {
                    **case.model_dump(mode="json", exclude={"source", "id", "reason", "cohort"}),
                    "purpose": "search_usability_v1",
                    "sample": sample,
                    "config_values": config,
                    "change": change.model_dump(mode="json", exclude={"id"}) if change else None,
                    "expect_source_hash": source_hash,
                    "checkpoint_prefix": CHECKPOINT_PREFIX,
                }
                signature = digest(task)
                rows = []
                for number in range(1, args.repeat + 1):
                    path = output / "cases" / case.id / label / f"{number}.json"
                    if path.is_file():
                        receipt = _read_receipt(path, signature)
                    else:
                        result = run_worker(
                            task,
                            import_path=ROOT / "src",
                            root=ROOT,
                            timeout_s=args.timeout_seconds,
                            memory_mib=args.memory_mib,
                            isolate_settings=True,
                        )
                        receipt = _write_receipt(path, signature, result)
                    rows.append(receipt["result"])
                complete[label] = rows
            reports = {}
            for label, rows in complete.items():
                repeat = _repeat_status(rows)
                comparison = (
                    _comparison(complete["baseline"][0], rows[0], variants[label].axis)
                    if variants[label] is not None
                    else None
                )
                if repeat in {"INCOMPLETE", "MISMATCH"} or (
                    comparison is not None and comparison["comparison"] != "SAME_INPUT"
                ):
                    valid = False
                reports[label] = {
                    "repeat": repeat,
                    "outcomes": [row["outcome"] for row in rows],
                    "pair": comparison,
                }
            summary[case.id] = {"reason": case.reason, "cohort": case.cohort, "variants": reports}
            if getattr(args, "brief_cache", None) is not None and "retain-8000" in reports:
                # Keep only the small export inputs, not every worker's candidate pool.
                original = complete["baseline"][0]
                cache_rows.append(
                    (
                        case,
                        {
                            "baseline": [
                                {
                                    key: original[key]
                                    for key in (
                                        "prepared",
                                        "source_hash",
                                        "evidence_mode",
                                        "brief_budget_identity",
                                    )
                                    if key in original
                                }
                            ]
                        },
                        {name: reports[name] for name in ("baseline", "retain-8000")},
                    )
                )
            atomic_write(
                output / "summary.json",
                canonical_json(
                    {
                        "cases": summary,
                        "valid": valid,
                        "all_cases_recorded": len(summary) == len(cases),
                    }
                ),
            )
            atomic_write(output / "comparison.md", _comparison_markdown(summary))
        if valid:
            for case, rows, reports in cache_rows:
                _cache_budget_reference(args.brief_cache, run_id, case, rows, reports)
    return output, valid


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--case", action="append")
    variants = parser.add_mutually_exclusive_group()
    variants.add_argument(
        "--variant", action="append", help="a perturbation ID, in addition to baseline"
    )
    variants.add_argument("--baseline-only", action="store_true")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--time-limit", "--timeout-seconds", dest="timeout_seconds", type=float, default=120
    )
    parser.add_argument(
        "--memory-mib", type=int, required=True, help="hard per-worker address space limit"
    )
    parser.add_argument("--run-id")
    parser.add_argument("--output-root", type=Path, default=ROOT / "reports/search-usability")
    parser.add_argument(
        "--brief-cache", type=Path, help="export valid retain-8000 pairs to a daily CLI cache root"
    )
    args = parser.parse_args()
    if (
        args.repeat < 1
        or args.memory_mib < 1
        or not math.isfinite(args.timeout_seconds)
        or args.timeout_seconds <= 0
    ):
        parser.error("repeat, memory and timeout must be positive")
    if args.run_id and not re.fullmatch(NAME, args.run_id):
        parser.error("use a lowercase alphanumeric --run-id with optional hyphens")
    if shutil.which("prlimit") is None:
        parser.error("prlimit is required to enforce the worker memory limit")
    try:
        output, valid = execute(args)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    print(output / "summary.json")
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
