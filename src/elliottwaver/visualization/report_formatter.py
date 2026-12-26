"""Markdown and atomic report publication from the canonical JSON result."""

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from elliottwaver.errors import DataError, ExportError
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import structure_evidence
from elliottwaver.visualization.brief_text import (
    CLASSICAL_TERMS_RENDER_VERSION,
    alternation_lines,
    appearance_lines,
    classical_channel_lines,
    classical_purpose_text,
    classical_terminology,
    compound_stage_lines,
    correction_ratio_lines,
    degree_hint_text,
    degree_text,
    guideline_target_lines,
    has_confirmed_parent_step,
    impulse_detail_sections,
    impulse_detail_summary,
    observation_scope_text,
    retracement_lines,
    triangle_thrust_lines,
    wave_character_lines,
    wave_multiple_lines,
    wave_timing_lines,
    zigzag_ambiguity_lines,
)
from elliottwaver.visualization.chart_builder import (
    PLOTLY_RENDER_VERSION,
    build_plotly,
    render_html,
    svg_chart,
)
from elliottwaver.visualization.report_index import catalog_metadata


def _parent_summary(scenario) -> str:
    if has_confirmed_parent_step(scenario):
        return "相对已证父腿低一级"
    if scenario.parent_context == "UNKNOWN":
        return "UNKNOWN"
    return f"{scenario.parent_context}/{scenario.parent_degree}/{scenario.parent_wave_label}"


def markdown_report(result: AnalysisResult) -> str:
    lines = [
        f"# ElliottWaver · {result.instrument.canonical_symbol}",
        "",
        f"行情截止：{result.market_asof}；周期：{result.timeframe}；来源：{result.feed}；调整口径：{result.adjustment}。",
        f"数据模式：`{result.mode}`；决策截止：`{result.as_of.isoformat()}`。",
        *(
            [observation_scope_text(result.observation_scope, result.instrument)]
            if result.observation_scope
            else []
        ),
        *(
            [f"实时证据截止：`{result.evidence_as_of.isoformat()}`。"]
            if result.evidence_as_of is not None
            else []
        ),
        *(
            ["品种：指数；指数无复权，价格为原始点位。"]
            if result.instrument.asset_type == "INDEX"
            else []
        ),
        f"分析状态：**{result.status}**；结构歧义：{result.ambiguity}；分析价格：{result.latest_price:.4f}。",
        "",
        "候选权重仅表示本次枚举候选之间的相对评分，统计成功概率尚未校准。",
        "",
        "| 剧本 | 浪级 | 父级 | 当前阶段 | 子浪 | 质量分 | 证据覆盖 | 候选权重 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for i, scenario in enumerate(result.scenarios, 1):
        classical = (
            scenario.structure is not None
            and scenario.structure.version == "classical_structure_v1"
        )
        label = degree_text(scenario) if classical else scenario.degree
        lines.append(
            f"| S{i} | {label} | {_parent_summary(scenario)} | {scenario.name} | {scenario.subwave_status} | {scenario.score.quality_score:.1f}/100 | {scenario.score.coverage:.1%} | {scenario.relative_weight:.1%} |"
        )
    if not result.scenarios:
        lines += ["", "当前没有达到质量与证据门槛的候选，不强行给出数浪结论。"]
    excluded = [w for w in result.warnings if w.startswith("EXCLUDED_STRUCTURE:")]
    if excluded:
        lines += [
            "",
            "候选权重仅在通过质量/覆盖门槛的候选之间归一化；硬规则通过但评分未达标的候选见下方 `EXCLUDED_STRUCTURE`。",
        ]
        if result.scenarios and not result.scenarios[0].target_zones:
            with_targets = [
                i for i, scenario in enumerate(result.scenarios, 1) if scenario.target_zones
            ]
            if with_targets:
                label = "、".join(f"S{i}" for i in with_targets)
                lines.append(f"S1 当前无合法目标；{label} 提供条件性目标，可在图表中切换。")
    lines += ["", f"未列入候选榜的权重：{result.omitted_weight:.1%}。"]
    for i, scenario in enumerate(result.scenarios, 1):
        lines += [
            "",
            f"## S{i} · {scenario.name}",
            "",
            f"剧本 ID：`{scenario.scenario_id}`；下一段方向：{scenario.next_leg_bias}。",
            "",
            (
                f"父级上下文：{scenario.parent_context}；关系：{scenario.parent_relation}；"
                f"父级模板：{scenario.parent_pattern or '—'}；父级浪级：{scenario.parent_degree or '—'}；"
                f"父级浪段：{scenario.parent_wave_label or '—'}；父候选：`{scenario.parent_scenario_id or '—'}`。"
            ),
            *(
                f"父浪跨度参考 · {degree_hint_text(opt.parent_degree_estimate)}"
                for opt in scenario.parent_options[:3]
                if opt.parent_degree_estimate is not None
            ),
            f"子浪认证：{scenario.subwave_status}。",
            *(
                [purpose]
                if (
                    purpose := classical_purpose_text(
                        scenario, as_of=result.evidence_as_of or result.as_of
                    )
                )
                else []
            ),
            "",
            "### 关键条件",
            "",
        ]
        for condition in scenario.conditions:
            lines.append(
                f"- {condition.kind}：{condition.side} {condition.op} **{condition.price:.4f}**，{condition.reason}。"
            )
        for zone in scenario.target_zones:
            lines.append(
                f"- {zone.label}：**{zone.low:.4f}–{zone.high:.4f}**；来源：{', '.join(zone.methods)}；独立方法数 {zone.independent_method_count}。"
            )
        if scenario.subwave_evidence:
            lines += [
                "",
                "### 子浪认证",
                "",
                "| 腿 | 状态 | 子模板 | 点数 | 尺度 | 深度 | 说明 |",
                "| --- | --- | --- | ---: | ---: | ---: | --- |",
            ]
            for item in scenario.subwave_evidence:
                scale = f"{item.scale:g}" if item.scale is not None else "—"
                lines.append(
                    f"| {item.leg} | {item.status} | {item.pattern or '—'} | {item.point_count} | {scale} | {item.depth} | {item.reason} |"
                )
        lines += [
            "",
            "### 得分依据",
            "",
            "| 特征 | 状态 | 实测值 | 匹配度 | 说明 |",
            "| --- | --- | --- | --- | --- |",
        ]
        for item in scenario.score.evidence:
            value = f"{item.value:.4f}" if item.value is not None else "—"
            lines.append(
                f"| {item.feature} | {item.status} | {value} | {item.fit:.1%} | {item.explanation} |"
            )
        lines += ["", "### 硬规则", ""]
        for rule in scenario.rules:
            lines.append(f"- {rule.rule_id}：{rule.status}，{rule.reason}。")
        if scenario.structure is not None:
            lines += [
                "",
                "### 子浪证据",
                "",
                *(f"- {line}" for line in structure_evidence(scenario.structure)),
            ]
        if channel := classical_channel_lines(scenario.classical_guidance, result.instrument):
            lines += ["", "### 越轨观察", "", *(f"- {line}" for line in channel)]
        if references := guideline_target_lines(
            scenario.classical_guidance
        ) + correction_ratio_lines(scenario.classical_guidance):
            lines += ["", "### 条件比例参考", "", *(f"- {line}" for line in references)]
        if scenario.classical_guidance and (
            multiples := wave_multiple_lines(scenario.classical_guidance.multiples)
        ):
            lines += ["", "### 已完结浪段比例对照", "", *(f"- {line}" for line in multiples)]
        if alternation := alternation_lines(scenario.classical_guidance):
            lines += ["", "### 交替观察", "", *(f"- {line}" for line in alternation)]
        if appearance := appearance_lines(
            scenario.classical_guidance, scenario.score.appearance_rank_bonus
        ):
            lines += ["", "### 浪级协调性", "", *(f"- {line}" for line in appearance)]
        if retracements := retracement_lines(scenario.classical_guidance):
            lines += ["", "### 回撤区域参考", "", *(f"- {line}" for line in retracements)]
        if thrust := triangle_thrust_lines(scenario.classical_guidance, result.instrument):
            lines += ["", "### 三角形短推观察", "", *(f"- {line}" for line in thrust)]
        if timing := wave_timing_lines(scenario.classical_guidance, result.instrument):
            lines += ["", "### 时间观察", "", *(f"- {line}" for line in timing)]
        if character := wave_character_lines(scenario.classical_guidance, result.instrument):
            lines += ["", "### 浪位观察", "", *(f"- {line}" for line in character)]
        lines += ["", *[f"- {warning}" for warning in scenario.warnings]]
    if summary := impulse_detail_summary(result):
        lines += ["", "## 榜外推动证据", "", summary]
        for title, items in impulse_detail_sections(result):
            lines += ["", f"### {title}", "", *(f"- {line}" for line in items)]
    if terms := classical_terminology(result.engine_version):
        lines += ["", "## 经典术语与旧称", "", *(f"- {line}" for line in terms)]
    if ambiguous := zigzag_ambiguity_lines(result):
        lines += ["", "## 同根双向歧义", "", *(f"- {line}" for line in ambiguous)]
    if stages := compound_stage_lines(result):
        lines += ["", "## 复合调整阶段", "", *(f"- {line}" for line in stages)]
    lines += [
        "",
        "## 数据与搜索状态",
        "",
        *[f"- {w}" for w in result.warnings],
        f"- 扩展状态：{result.diagnostics.expansions}；截断：{result.diagnostics.search_truncated}。",
        f"- 输入快照：`{result.input_snapshot_id}`。",
        f"- 业务结果：`{result.result_digest}`。",
        f"- 引擎：`{result.engine_version}`。",
        "",
    ]
    return "\n".join(lines)


def read_analysis_archive(directory: Path) -> tuple[AnalysisResult, datetime]:
    """Validate the catalog against the archived business result before using it."""
    try:
        manifest = json.loads((directory / "manifest.json").read_bytes())
        files = manifest["files"]
        allowed = {"analysis.json", "report.md", "chart.html", "chart.png"}
        if (
            manifest["schema_version"] != "1.0"
            or not {"analysis.json"} <= set(files) <= allowed
            or {path.name for path in directory.iterdir()} != {*files, "manifest.json"}
        ):
            raise ValueError("analysis archive inventory mismatch")
        payload = {}
        for filename, checksum in files.items():
            content = (directory / filename).read_bytes()
            if hashlib.sha256(content).hexdigest() != checksum:
                raise ValueError("analysis archive checksum mismatch")
            if filename == "analysis.json":
                payload = json.loads(content)
        result = AnalysisResult.model_validate(payload)
        actual = digest(
            {
                key: value
                for key, value in payload.items()
                if key not in {"run_id", "result_digest", "analyzed_at", "mode"}
            }
        )
        info = manifest["catalog"]
        bar_end = datetime.fromisoformat(info["bar_end"])
        expected_end = result.last_bar_end_at or (
            result.observation_scope.end_at if result.observation_scope else None
        )
        if (
            actual != result.result_digest
            or actual != manifest["result_digest"]
            or manifest["input_snapshot_id"] != result.input_snapshot_id
            or bar_end.utcoffset() is None
            or bar_end > result.as_of
            or (expected_end is not None and bar_end != expected_end)
            or canonical_json(info)
            != canonical_json(
                catalog_metadata(
                    timeframe=result.timeframe,
                    feed=result.feed,
                    mode=result.mode,
                    status=result.status,
                    market_asof=result.market_asof,
                    bar_end=bar_end,
                    as_of=result.as_of,
                    continuous=result.instrument.continuous_calendar is not None,
                    us_equity_calendar=result.instrument.us_equity_calendar,
                    us_native_index_calendar=result.instrument.us_native_index_calendar,
                    us_archive_profile=(
                        result.instrument.us_session_profile
                        if result.instrument.us_archive_calendar
                        else None
                    ),
                )
            )
        ):
            raise ValueError("analysis catalog or result identity mismatch")
        return result, bar_end
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise DataError(f"ANALYSIS_REPORT_INVALID: {exc}") from exc


def _update_analysis_pointer(
    parent: Path, destination: Path, result: AnalysisResult, bar_end: datetime
) -> None:
    suffix = "" if result.mode == "LIVE" else f"_{result.mode.lower()}"
    if calendar := result.instrument.scoped_us_calendar:
        suffix = f"_{calendar}{suffix}"
    pointer = (
        parent / f"latest_{result.timeframe}_{result.config_hash[:12]}_{result.feed}{suffix}.json"
    )
    with (parent / ".latest.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            old = json.loads(pointer.read_bytes())
            if not isinstance(old["path"], str) or Path(old["path"]).name != old["path"]:
                raise ValueError("invalid previous pointer path")
            prior, prior_end = read_analysis_archive(parent / old["path"])
            if (
                old["result_digest"] == prior.result_digest
                and prior.mode == result.mode
                and prior.instrument.canonical_symbol == result.instrument.canonical_symbol
                and prior.timeframe == result.timeframe
                and prior.feed == result.feed
                and prior.instrument.scoped_us_calendar == result.instrument.scoped_us_calendar
                and prior.config_hash == result.config_hash
                and (prior_end, prior.as_of, prior.evidence_as_of or prior.as_of)
                >= (bar_end, result.as_of, result.evidence_as_of or result.as_of)
            ):
                return
        except (OSError, KeyError, TypeError, ValueError, DataError):
            pass
        atomic_write(
            pointer,
            canonical_json(
                {
                    "schema_version": "1.1",
                    "market_asof": result.market_asof,
                    "bar_end": bar_end,
                    "as_of": result.as_of,
                    "mode": result.mode,
                    "result_digest": result.result_digest,
                    "path": destination.name,
                }
            ),
        )


def publish_report(
    result: AnalysisResult,
    bundle: MarketDataBundle,
    root: Path,
    formats=("html", "md"),
    renderer="plotly",
) -> Path:
    formats = tuple(sorted(set(formats)))
    if set(formats) - {"html", "md", "png"}:
        raise ExportError("Unsupported report format")
    if result.input_snapshot_id != bundle.snapshot_id:
        raise ExportError("Report input snapshot does not match the analyzed input")
    parent = root / result.instrument.canonical_symbol / "archive" / "analysis"
    if renderer not in {"plotly", "svg"}:
        raise ExportError("Unsupported renderer; choose plotly or svg")
    render_identity = [result.result_digest, formats, renderer, result.mode]
    if "md" in formats and classical_terminology(result.engine_version):
        render_identity.append(CLASSICAL_TERMS_RENDER_VERSION)
    if renderer == "plotly" and ("html" in formats or "png" in formats):
        render_identity.append(PLOTLY_RENDER_VERSION)
    destination = parent / f"{result.market_asof}_{digest(render_identity)}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".report-", dir=destination.parent))
    try:
        atomic_write(staging / "analysis.json", canonical_json(result))
        if "md" in formats:
            atomic_write(staging / "report.md", markdown_report(result))
        if "html" in formats:
            atomic_write(staging / "chart.html", render_html(result, bundle, renderer))
        if "png" in formats:
            if renderer == "svg":
                atomic_write(staging / "chart.png", svg_chart(result, bundle, png=True))
            else:
                build_plotly(result, bundle).write_image(str(staging / "chart.png"), scale=2)
        files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in staging.iterdir()}
        atomic_write(
            staging / "manifest.json",
            canonical_json(
                {
                    "schema_version": "1.0",
                    "published_at": datetime.now(UTC),
                    "input_snapshot_id": bundle.snapshot_id,
                    "result_digest": result.result_digest,
                    "renderer": renderer,
                    "catalog": catalog_metadata(
                        timeframe=result.timeframe,
                        feed=result.feed,
                        mode=result.mode,
                        status=result.status,
                        market_asof=result.market_asof,
                        bar_end=bundle.bars[-1].end_at,
                        as_of=result.as_of,
                        continuous=result.instrument.continuous_calendar is not None,
                        us_equity_calendar=result.instrument.us_equity_calendar,
                        us_native_index_calendar=result.instrument.us_native_index_calendar,
                        us_archive_profile=(
                            result.instrument.us_session_profile
                            if result.instrument.us_archive_calendar
                            else None
                        ),
                    ),
                    "files": files,
                }
            ),
        )
        if destination.exists():
            manifest = json.loads((destination / "manifest.json").read_text())
            if (
                manifest.get("schema_version") != "1.0"
                or manifest.get("result_digest") != result.result_digest
                or manifest.get("input_snapshot_id") != bundle.snapshot_id
                or manifest.get("renderer") != renderer
                or set(manifest.get("files", {})) != set(files)
            ):
                raise ExportError("Existing report has a mismatched business identity")
            for filename, checksum in manifest["files"].items():
                if (
                    filename not in files
                    or hashlib.sha256((destination / filename).read_bytes()).hexdigest() != checksum
                ):
                    raise ExportError("Existing report failed integrity verification")
            recorded, _ = read_analysis_archive(destination)
            if recorded.result_digest != result.result_digest or recorded.mode != result.mode:
                raise ExportError(
                    "Existing report contents do not match its declared result identity"
                )
        else:
            os.replace(staging, destination)
        if result.status in {"OK", "UNCLEAR", "SEARCH_LIMITED"}:
            checked, bar_end = read_analysis_archive(destination)
            _update_analysis_pointer(parent, destination, checked, bar_end)
        return destination
    except ExportError:
        raise
    except Exception as exc:
        raise ExportError(
            f"Report export failed ({type(exc).__name__}); no incomplete report was published"
        ) from exc
    finally:
        if staging.exists():
            shutil.rmtree(staging)
