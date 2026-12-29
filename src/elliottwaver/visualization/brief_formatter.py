"""Markdown/HTML publication for the one-page close brief."""

from __future__ import annotations

import errno
import hashlib
import html
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from elliottwaver.brief import BriefRun
from elliottwaver.brief_reading import search_reading
from elliottwaver.compound_grammar import COMPOUND_PROOF
from elliottwaver.engine.rules import RUNNING_FLAT_PROOF
from elliottwaver.errors import DataError, ExportError
from elliottwaver.schemas.brief import Brief, BriefCard, forecast_message
from elliottwaver.schemas.wave import AnalysisResult, StructureNode, WaveScenario, WaveStructure
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_text import (
    CLASSICAL_TERMS_RENDER_VERSION,
    COMPOUND_OUTLINES,
    METRIC_NOTE,
    PATTERN,
    adjustment_text,
    alternation_lines,
    anchor_text,
    appearance_lines,
    brief_feed_text,
    candidate_title,
    card_role,
    classical_channel_lines,
    classical_purpose_text,
    classical_terminology,
    comparison_text,
    compound_endpoint_lines,
    compound_stage_lines,
    condition_text,
    correction_ratio_lines,
    degree_text,
    diagnostic_text,
    diagonal_geometry_line,
    diagonal_overlap_line,
    diagonal_unplaced_line,
    equity_intraday_watch_text,
    extension_evidence_lines,
    fifth_ending_line,
    flat_endpoint_line,
    forecast_row,
    guidance_sections,
    guideline_target_lines,
    has_confirmed_parent_step,
    impulse_detail_sections,
    impulse_detail_summary,
    index_context_sections,
    market_time_text,
    mode_text,
    observation_evidence_lines,
    omission_text,
    opening_reading,
    orthodox_excursion_lines,
    outlook_heading,
    price_text,
    retracement_lines,
    stage_text,
    status_text,
    structure_pattern_text,
    summary_cards,
    timeframe_text,
    triangle_course_line,
    triangle_expansion_line,
    triangle_geometry_line,
    triangle_thrust_lines,
    us_core_close_text,
    us_coverage_text,
    us_equity_desk_text,
    us_index_desk_text,
    us_scoped_phase_text,
    wave_multiple_lines,
    wave_timing_lines,
    zigzag_ambiguity_lines,
    zigzag_c_evidence_line,
)
from elliottwaver.visualization.chart_builder import PLOTLY_RENDER_VERSION, render_html
from elliottwaver.visualization.decision_text import (
    decision_evidence,
    decision_reading,
    watch_history,
)
from elliottwaver.visualization.report_index import (
    ISSUANCE_FILE,
    ISSUANCE_PENDING,
    catalog_metadata,
)

BRIEF_TEXT_RENDER_VERSION = "brief-render-v24"
BRIEF_FORMATS = frozenset({"html", "md"})
_PATTERN_CODE = re.compile(r"\b(?:" + "|".join(map(re.escape, PATTERN)) + r")\b", re.ASCII)


class PublicationWindowElapsed(ExportError):
    def __init__(self, observed_at: datetime, *, forecast_expired: bool = False):
        super().__init__(
            "FORECAST_VALIDITY_ELAPSED: 概率模型已到期，需要重新发行"
            if forecast_expired
            else "BRIEF_WINDOW_ELAPSED: 首个观察期已开始，需要重新发行"
        )
        self.observed_at = observed_at


def _check_publication_time(brief: Brief, readable_at: datetime) -> None:
    outlook = brief.outlook
    if readable_at < max(brief.evidence_as_of or brief.as_of, brief.generated_at):
        raise ValueError("publication clock precedes analysis")
    if (
        brief.index_context
        and (reference_cutoff := brief.index_context.reference_evidence_as_of)
        and readable_at < reference_cutoff
    ):
        raise ValueError("publication clock precedes the reference evidence cutoff")
    if outlook and outlook.issued_at and readable_at < outlook.issued_at:
        raise ValueError("publication clock precedes frozen outlook")
    if any(
        item.status == "APPROVED"
        and item.model_expires_at is not None
        and item.model_expires_at <= readable_at
        for item in brief.forecasts
    ):
        raise PublicationWindowElapsed(readable_at, forecast_expired=True)
    if outlook and outlook.periods and outlook.periods[0].start_at < readable_at:
        raise PublicationWindowElapsed(readable_at)
    if (
        brief.index_decision
        and brief.index_decision.periods
        and brief.index_decision.periods[0].start_at < readable_at
    ):
        raise PublicationWindowElapsed(readable_at)
    if brief.index_guidance is not None and any(
        track.plan is not None
        and track.plan.decision_at == brief.as_of
        and (
            track.plan.intraday_binding.intraday_start_at
            if track.plan.intraday_binding is not None
            else track.plan.periods[0].start_at
        )
        < readable_at
        for track in brief.index_guidance.tracks
    ):
        raise PublicationWindowElapsed(readable_at)
    if (
        (watch := brief.equity_intraday_watch) is not None
        and watch.terms is not None
        and (
            watch.terms.periods[0].start_at < readable_at
            or any(plan.equity.intraday_start_at < readable_at for plan in watch.plans)
        )
    ):
        raise PublicationWindowElapsed(readable_at)


def read_issuance(
    directory: Path, brief: Brief, *, _files: dict[str, str] | None = None
) -> datetime | None:
    """Check a newly published report's receipt against its manifest and cutoff."""
    if (directory / ISSUANCE_PENDING).exists():
        raise ValueError("publication receipt is still being committed")
    manifest_bytes = (directory / "manifest.json").read_bytes()
    if _files is not None and _files["manifest.json"] != hashlib.sha256(manifest_bytes).hexdigest():
        raise ValueError("manifest changed during verification")
    manifest = json.loads(manifest_bytes)
    if manifest["schema_version"] != "1.3" and not (
        manifest["schema_version"] in {"1.4", "1.5"} and manifest.get("mode") == "LIVE"
    ):
        if brief.issuance_required:
            raise ValueError("brief requires a publication receipt")
        return None
    if "issued_manifest" in manifest:
        # The receipt signs the original machine-readable decision. A later rendering
        # can add or omit human-readable files, but cannot replace the evidence.
        issued = manifest["issued_manifest"]
        if not isinstance(issued, dict) or "issued_manifest" in issued:
            raise ValueError("invalid original issuance manifest")
        for m in (issued, manifest):
            if not isinstance(m.get("files"), dict):
                raise ValueError("missing issuance files")

        def business_fields(data):
            return {
                k: v
                for k, v in data.items()
                if k not in {"issued_manifest", "presentation", "files", "renderer"}
            }

        if business_fields(issued) != business_fields(manifest) or any(
            issued["files"].get(name) != manifest["files"].get(name)
            for name in ("brief.json", "daily.json", "weekly.json")
        ):
            raise ValueError("presentation differs from issued evidence")
        manifest_bytes = canonical_json(issued).encode()
    raw_receipt = (directory / ISSUANCE_FILE).read_bytes()
    if _files is not None:
        _files[ISSUANCE_FILE] = hashlib.sha256(raw_receipt).hexdigest()
    receipt = json.loads(raw_receipt)
    checksum = receipt.pop("receipt_sha256")
    if (
        receipt.get("schema_version") != "1.0"
        or digest(receipt) != checksum
        or receipt.get("manifest_sha256") != hashlib.sha256(manifest_bytes).hexdigest()
        or receipt.get("brief_digest") != brief.brief_digest
        or brief.mode != "LIVE"
    ):
        raise ValueError("publication receipt identity mismatch")
    readable_at = datetime.fromisoformat(receipt["readable_at"])
    signal_start = datetime.fromisoformat(receipt["signal_bar_start_at"])
    if (
        readable_at.utcoffset() is None
        or signal_start.utcoffset() is None
        or not (signal_start < brief.last_bar_end_at <= brief.last_bar_available_at <= brief.as_of)
    ):
        raise ValueError("publication receipt has invalid signal/decision times")
    _check_publication_time(brief, readable_at)
    return readable_at


def rule_evidence(scenario: WaveScenario) -> tuple[str, ...]:
    """Render the hard-rule evidence already recorded for a candidate."""
    labels = {"PASS": "通过", "FAIL": "违反", "PENDING": "证据不足"}
    price_rules = {
        "C_NEAR_A",
        "C_PROGRESS",
        "TRIANGLE_C_EXPANDS",
        "TRIANGLE_C_INSIDE",
        "TRIANGLE_D_EXPANDS",
        "TRIANGLE_D_INSIDE",
        "TRIANGLE_E_EXPANDS",
        "TRIANGLE_E_INSIDE",
        "TRIANGLE_NET_RETRACEMENT",
        "W2_OR_B_ORIGIN",
        "W3_PROGRESS",
        "W4_NO_FULL_RETRACE",
        "W4_NO_OVERLAP",
        "W4_OVERLAP",
        "W5_LENGTH_CAP",
        "W5_PROGRESS",
        "X_ORIGIN",
        "Y_BEYOND_W",
        "ZIGZAG_B_ORIGIN",
    }
    lines = []
    for rule in scenario.rules:
        text = f"{labels[rule.status]} · {rule.reason}"
        sign = -1 if scenario.pattern_direction == "DOWN" and rule.rule_id in price_rules else 1
        if rule.observed is not None:
            text += f" · 实测 {sign * rule.observed:.4f}"
        if rule.boundary is not None:
            text += f" · 判定边界 {sign * rule.boundary:.4f}"
        if rule.evidence_bar_ids:
            text += f" · 原始栏 {'、'.join(rule.evidence_bar_ids)}"
        lines.append(text)
    return tuple(lines)


def _nested_triangle_lines(
    parent: StructureNode,
    nodes: dict[str, StructureNode],
    *,
    containing_at: datetime | None = None,
) -> tuple[str, ...]:
    if (
        parent.pattern_type != "TRIANGLE"
        or parent.variant != "CONTRACTING_TRIANGLE"
        or parent.stage != "COMPLETE"
        or parent.status != "VERIFIED"
        or len(parent.points) != 6
    ):
        return ()
    lines = []
    choices = []
    parent_times = tuple(p.pivot.confirmed_at for p in parent.points)
    for leg in parent.child_links:
        if (
            leg.leg_number in {3, 4, 5}
            and leg.relative_degree is not None
            and (child := nodes.get(leg.child_node_id)) is not None
            and child.pattern_type == "TRIANGLE"
            and child.status == "VERIFIED"
            and len(child.points) == 6
            and len(parent.child_links) == 5
            and all(peer.relative_degree is not None for peer in parent.child_links)
            and all(stamp is not None for stamp in parent_times)
        ):
            known_at = max(
                *(stamp for stamp in parent_times if stamp is not None),
                *(peer.relative_degree.known_at for peer in parent.child_links),
            )
            choices.append((leg.leg_number, child, known_at, "采用分浪"))
    for choice in parent.nested_triangle_alternatives:
        inner = next(n for n in choice.tree.nodes if n.node_id == choice.tree.root_id)
        choices.append((choice.leg_number, inner, choice.known_at, "同端点备选分浪"))
    for number, inner, known_at, mode in choices:
        points = (*parent.points[:number], *inner.points[1:], *parent.points[number + 1 :])
        chain = " → ".join(price_text(p.pivot.price) for p in points)
        if containing_at is not None:
            known_at = max(known_at, containing_at)
        lines.append(
            f"浪 {'ABCDE'[number - 1]} 嵌套三角形 · {mode} · 展开为 9 段"
            f" · {chain} · 已可见 {known_at.isoformat()}"
        )
    for reason in parent.reasons:
        label, _, code = reason.partition(":")
        if code == "NESTED_TRIANGLE_ALTERNATIVE_LIMIT":
            lines.append(f"浪 {label} 的嵌套备选查证达到上限 · 原分浪不变")
    return tuple(lines)


def _triangle_compound_line(parent: StructureNode, nodes: dict[str, StructureNode]) -> str | None:
    if (
        parent.pattern_type != "TRIANGLE"
        or parent.status != "VERIFIED"
        or parent.stage != "COMPLETE"
    ):
        return None
    children = tuple((leg, nodes.get(leg.child_node_id)) for leg in parent.child_links)
    for leg, child in children:
        if child is not None and child.variant in {"DOUBLE_ZIGZAG", "TRIPLE_ZIGZAG"}:
            if (
                leg.relative_degree is not None
                and sum(
                    peer is not None
                    and peer.pattern_type == "ZIGZAG_ABC"
                    and link.status == "VERIFIED"
                    for link, peer in children
                )
                == 4
            ):
                return f"三角形已证五腿 · 四条单锯齿，浪 {leg.wave_label} 为{structure_pattern_text(child)}"
    return None


def structure_evidence(structure: WaveStructure) -> tuple[str, ...]:
    nodes = {node.node_id: node for node in structure.nodes}
    root = nodes.get(structure.root_id)
    if root is None:
        return ("没有找到这套浪形的结构证据",)
    reasons = {
        "ALL_ALLOWED_STRUCTURES_FAILED": "可用子浪均未通过规则",
        "BUDGET_EXHAUSTED": "搜索达到上限",
        "COMPOUND_COMPONENT_EVIDENCE_NOT_READY": "组合的必要子浪证据不足",
        "DEPTH_DISABLED": "未开启更深层的子浪验证",
        "DEVELOPING_LEG": "这一浪仍在形成",
        "EMPTY_INTERVAL": "该浪没有足够的行情区间",
        "INCOMPLETE_DATA": "浪内有尚不可用的必要行情",
        "INCOMPLETE_TEMPLATE_COVERAGE": "现有浪型无法覆盖这段结构",
        "INSUFFICIENT_FINER_PIVOTS": "细一级的已确认拐点不足",
        "MANDATORY_SUBDIVISION_EVIDENCE_NOT_READY": "端点已见，但必要细分未证实",
        "NO_ALLOWED_TEMPLATE": "未找到适用的子浪模板",
        "ORTHODOX_ENDPOINT_UNEXPLAINED": "端点已见，但越包络的必要子证不足",
        "UNVERIFIED_OHLC_RANGE": "行情未提供可核验的真实区间高低价",
        "RUNNING_FLAT_SUBDIVISION_UNVERIFIED": "顺势平台的 3-3-5 子浪尚未证实",
        "UNAVAILABLE_BAR_IN_INTERVAL": "浪内缺少必要 K 线",
        "UNCONFIRMED_BOUNDARY": "端点尚未确认",
        "WXY_SUBDIVISION_UNVERIFIED": "组合调整的子浪尚未确认",
    }
    depth_type = (
        "可选检查深度" if structure.verified_depth > structure.requested_depth else "检查深度"
    )
    lines = [
        f"{structure_pattern_text(root, classical=structure.version == 'classical_structure_v1')} · "
        f"{status_text(structure.status)} · 子浪已验证 {structure.verified_depth} 层，"
        f"{depth_type}为 {structure.requested_depth} 层"
    ]
    if root.points and (tip := root.points[-1]).pivot.state == "DEVELOPING":
        lines.append(f"当前末端 {price_text(tip.pivot.price)} 尚未确认，不作为已完成端点")
    if running_proof := next(
        (r for r in root.rules if r.rule_id == RUNNING_FLAT_PROOF and r.status == "PASS"), None
    ):
        if running_proof.known_at is not None:
            lines.append(f"3-3-5 子浪证据齐备 · 已可见 {running_proof.known_at.isoformat()}")

    if evidence := triangle_course_line(root):
        lines.append(evidence)
    if rails := triangle_geometry_line(root):
        lines.append(rails)
    if ratios := triangle_expansion_line(root):
        lines.append(ratios)
    if structure.version == "classical_structure_v1" and (
        parts := _triangle_compound_line(root, nodes)
    ):
        lines.append(parts)
    lines.extend(_nested_triangle_lines(root, nodes))
    if geometry := diagonal_geometry_line(root):
        lines.append(geometry)
    if overlap := diagonal_overlap_line(root):
        lines.append(overlap)
    if unplaced := diagonal_unplaced_line(root):
        lines.append(unplaced)
    if ending := fifth_ending_line(root):
        lines.append(ending)
    if c_evidence := zigzag_c_evidence_line(root):
        lines.append(c_evidence)
    if flat := flat_endpoint_line(root):
        lines.append(flat)
    lines.extend(compound_endpoint_lines(root))
    lines.extend(extension_evidence_lines(root))
    lines.extend(orthodox_excursion_lines(root))

    def visit(node, path: str) -> None:
        for leg in node.child_links:
            label = f"{path}{leg.wave_label}"
            child = nodes.get(leg.child_node_id)
            if child is None:
                evidence = reasons.get(leg.reason_code or "", "等待结构证据")
                if leg.failed_rule_ids:
                    evidence += f" · {len(leg.failed_rule_ids)} 项规则未通过"
            else:
                prices = " → ".join(f"{point.pivot.price:.4f}" for point in child.points)
                pattern = structure_pattern_text(
                    child, classical=structure.version == "classical_structure_v1"
                )
                evidence = f"{pattern} · {prices} · {status_text(child.status)}"
                if context := triangle_course_line(child):
                    evidence += f" · {context}"
                if geometry := diagonal_geometry_line(child):
                    evidence += f" · {geometry}"
                if overlap := diagonal_overlap_line(child):
                    evidence += f" · {overlap}"
                if unplaced := diagonal_unplaced_line(child):
                    evidence += f" · {unplaced}"
                if ending := fifth_ending_line(child):
                    evidence += f" · {ending}"
                if c_evidence := zigzag_c_evidence_line(child):
                    evidence += f" · {c_evidence}"
                if flat := flat_endpoint_line(child):
                    evidence += f" · {flat}"
            relative = " · 子结构低一级" if leg.relative_degree is not None else ""
            function = {"ACTIONARY": "作用浪", "REACTIONARY": "反作用浪"}.get(leg.wave_function)
            mode = {"MOTIVE": "驱动结构", "CORRECTIVE": "调整结构"}.get(leg.child_mode)
            evidence_type = (
                " · " + " / ".join(filter(None, (function, mode))) if function or mode else ""
            )
            lines.append(
                f"浪 {label} · {status_text(leg.status)}{evidence_type} · {evidence}{relative}"
            )
            if child is not None:
                lines.extend(f"浪 {label} 内 · {line}" for line in extension_evidence_lines(child))
                lines.extend(
                    f"浪 {label} 内 · {line}" for line in _nested_triangle_lines(child, nodes)
                )
                lines.extend(f"浪 {label} 内 · {line}" for line in compound_endpoint_lines(child))
            if child is not None and path.count(".") + 1 < structure.requested_depth:
                visit(child, f"{label}.")

    visit(root, "")
    return tuple(lines)


def relation_evidence(brief: Brief, *, terminal: bool = False) -> tuple[str, ...]:
    daily = {card.scenario_id: card_role(index) for index, card in enumerate(brief.cards)}
    background_cards = (
        brief.background.cards if brief.background else brief.weekly.cards if brief.weekly else ()
    )
    background = {card.scenario_id: card_role(index) for index, card in enumerate(background_cards)}
    parent_label = (
        timeframe_text(brief.background.timeframe)
        if brief.background
        else timeframe_text(brief.cross_timeframe.background_timeframe)
        if brief.cross_timeframe and brief.cross_timeframe.background_timeframe
        else "周线"
    )
    child_label = timeframe_text(brief.timeframe)
    classical = bool(classical_terminology(brief.engine_version))
    lines = []
    for item in brief.wave_relations:
        guidance = (
            classical_channel_lines(item.classical_guidance, brief)
            + triangle_thrust_lines(item.classical_guidance, brief)
            + guideline_target_lines(item.classical_guidance, limit=1)
            + correction_ratio_lines(item.classical_guidance)
        )
        tree = item.structure
        node = (
            next((row for row in tree.nodes if row.node_id == tree.root_id), None)
            if tree is not None and item.status == "VERIFIED"
            else None
        )
        ending = fifth_ending_line(node) if node is not None else None
        flat = flat_endpoint_line(node) if node is not None else None
        action_clue = tree.expanding_action_clue() if tree is not None else None
        if terminal and not (
            guidance
            or item.relative_degree
            or (ending and node is not None and node.fifth_ending == "TRUNCATED")
        ):
            continue
        parent = background.get(item.weekly_scenario_id or "", "其他候选")
        if (evidence := item.parent_evidence) is not None:
            pattern = PATTERN.get(evidence.variant or "", PATTERN[evidence.pattern_type])
            stage = stage_text(evidence.stage)
            if classical and not evidence.variant and evidence.pattern_type in COMPOUND_OUTLINES:
                pattern = COMPOUND_OUTLINES[evidence.pattern_type]
                if evidence.stage == "COMPLETE":
                    stage = "轮廓已闭合"
            parent += f"（{pattern}，{stage}）"
        child = (
            daily.get(item.daily_scenario_id, "其他候选") if item.daily_scenario_id else "历史区间"
        )
        reason = item.reason.removeprefix("SEARCH_LIMITED: ")
        if classical:
            names = {**PATTERN, **COMPOUND_OUTLINES}
            if node is not None and node.pattern_type in COMPOUND_OUTLINES:
                names[node.pattern_type] = structure_pattern_text(node, classical=True)
            reason = _PATTERN_CODE.sub(lambda code, aliases=names: aliases[code[0]], reason)
        else:
            for key, value in PATTERN.items():
                reason = reason.replace(key, value)
        child_role = ""
        geometry = None
        overlap = None
        if node is not None:
            if node.diagonal_role is not None:
                role_name = "引导楔形" if node.diagonal_role == "LEADING" else "终结楔形"
                child_role = f" · {role_name}"
                if node.diagonal_subdivision:
                    child_role += f"（{node.diagonal_subdivision}）"
            geometry = diagonal_geometry_line(node)
            overlap = diagonal_overlap_line(node)
        wave = f"浪 {item.parent_wave_label}" if item.parent_wave_label else "浪段待定"
        lines.append(
            f"{parent_label}{parent} · {wave} · {child_label}{child}"
            f" · {status_text(item.status)}{child_role} · {reason}"
            + (
                " · 子结构低一级 · 可核 " + market_time_text(item.relative_degree.known_at, brief)
                if item.relative_degree is not None
                else ""
            )
        )
        if geometry:
            lines.append(f"↳ {geometry}")
        if overlap:
            lines.append(f"↳ {overlap}")
        if ending:
            lines.append(f"↳ {ending}")
        if flat:
            lines.append(f"↳ {flat}")
        if action_clue is not None:
            prices = " → ".join(price_text(p.pivot.price) for p in action_clue.points)
            lines.append(f"↳ Y 浪扩散几何（未证实） · {prices} · 不作确认或交易条件")
        if node is not None:
            if any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in node.rules):
                children = {child.node_id: child for child in tree.nodes}
                parts = " / ".join(
                    f"{leg.wave_label} {structure_pattern_text(child)}"
                    for leg in node.child_links
                    if (child := children.get(leg.child_node_id)) is not None
                )
                lines.append(f"↳ {structure_pattern_text(node)} · {parts}")
                if (terminal_c := tree.terminal_compound_diagonal()) is not None:
                    label, diagonal = terminal_c
                    lines.append(
                        f"↳ 浪 {label}.C · 已证终结楔形（{diagonal.diagonal_subdivision}）"
                    )
            lines.extend(f"↳ {line}" for line in compound_endpoint_lines(node))
        if node is not None and (triangle := triangle_geometry_line(node)):
            lines.append(f"↳ {triangle}")
            if evidence := triangle_course_line(node):
                lines.append(f"↳ {evidence}")
            if ratios := triangle_expansion_line(node):
                lines.append(f"↳ {ratios}")
            nodes = {n.node_id: n for n in tree.nodes}
            if tree.version == "classical_structure_v1" and (
                parts := _triangle_compound_line(node, nodes)
            ):
                lines.append(f"↳ {parts}")
            containing_at = item.relative_degree.known_at if item.relative_degree else None
            lines.extend(
                f"↳ {line}"
                for line in _nested_triangle_lines(node, nodes, containing_at=containing_at)
            )
        lines.extend(f"↳ {line}" for line in guidance)
        if not terminal:
            if (b_ratio := item.triangle_b_retracement) is not None:
                form = "顺势" if b_ratio.form == "RUNNING" else "普通"
                low, high = b_ratio.expected_band
                lines.append(
                    f"↳ {parent_label}锯齿 B 为已证{form}三角形 · 实际回撤 {b_ratio.value:.2%}"
                    f" · 常见带 {low:.0%}–{high:.0%} · 不作为硬规则"
                )
            lines.extend(f"↳ {line}" for line in wave_multiple_lines(item.ratio_multiples))
            if (pair := item.target_confluence) is not None:
                basis = "点数" if pair.parent_axis == "POINTS" else "百分比"
                first, last = pair.band
                lines.append(
                    f"↳ 同一父链双来源参考 {price_text(first)}–{price_text(last)}"
                    f" · {parent_label}浪 1 {basis} ×{pair.parent_ratio:g}"
                    f" · {child_label}三角形推力 · 非交易条件"
                )
    return tuple(lines)


def transition_evidence(brief: Brief) -> tuple[str, ...]:
    if brief.previous is None:
        return ()
    kinds = {
        "CONFIRMATION": "确认条件",
        "INVALIDATION": "失效条件",
        "STAGE_EXIT": "重新数浪条件",
        "TARGET": "目标区",
    }
    recorded = tuple(
        f"{event['session']} · {kinds.get(event.get('kind'), '价格触及记录')} · "
        f"{status_text(event['status'])}"
        for event in brief.previous.events
        if event.get("type") in {"condition", "outcome"}
    )
    return recorded or tuple(
        condition_text(condition) for condition in brief.previous.triggered_conditions
    )


def _other_structures(brief: Brief, result: AnalysisResult | None) -> tuple[str, ...]:
    cards = {card.scenario_id for card in brief.cards}
    return (
        tuple(
            line
            for scenario in result.scenarios
            if scenario.scenario_id not in cards and scenario.structure
            for line in structure_evidence(scenario.structure)
        )
        if result is not None
        else ()
    )


def _other_triangle_timing(brief: Brief, result: AnalysisResult | None) -> tuple[str, ...]:
    if result is None:
        return ()
    cards = {card.scenario_id for card in brief.cards}
    return tuple(
        f"分析候选 {rank} · {candidate_title(scenario)} · {line}"
        for rank, scenario in enumerate(result.scenarios, 1)
        if scenario.scenario_id not in cards
        and (guide := scenario.classical_guidance)
        and guide.triangle_apices
        for line in wave_timing_lines(guide, brief)
    )


def _card_metrics(card: BriefCard) -> str:
    parent = f"父浪关系{status_text(card.parent_context)}"
    if card.parent_pattern is not None and card.parent_wave_label is not None:
        parent += f"（{PATTERN[card.parent_pattern]}的浪 {card.parent_wave_label}）"
    if has_confirmed_parent_step(card):
        parent += " · 相对已证父腿低一级"
    attributes = [
        degree_text(card),
        parent,
        f"子浪{status_text(card.subwave_status)}",
        f"质量分 {card.quality_score:.1f}/100",
        f"证据覆盖 {card.coverage:.0%}",
        f"候选权重 {card.relative_weight:.1%}",
    ]
    return " · ".join(attributes)


def _window_details(brief: Brief) -> tuple[str, ...]:
    window = brief.window
    lines = [
        f"决策截止 {brief.as_of.isoformat()}",
        f"分析范围 {window.start} 至 {window.end} · {window.bar_count} 根 K 线",
    ]
    if brief.evidence_as_of is not None:
        lines.insert(1, f"实时证据截止 {brief.evidence_as_of.isoformat()}")
    if brief.last_bar_observed_at is not None:
        lines.append(f"信号栏实际接收 {brief.last_bar_observed_at.isoformat()}")
    if window.start_at is not None and window.end_at is not None:
        lines.append(
            f"精确范围 {market_time_text(window.start_at, brief)} 至 "
            f"{market_time_text(window.end_at, brief)}"
        )
    if brief.last_bar_end_at is not None:
        available = (
            market_time_text(brief.last_bar_available_at, brief)
            if brief.last_bar_available_at is not None
            else "未记录"
        )
        lines.append(
            f"最后一根已完成 K 线 {market_time_text(brief.last_bar_end_at, brief)}"
            f" · 可用 {available}"
        )
    if window.primary_pattern_start:
        lines.append(f"首选浪形起始于 {window.primary_pattern_start}")
    if (comparison := brief.window_comparison) and comparison.alternate_start:
        lines.append(f"另用 {comparison.alternate_start} 作为起点复核")
    lines.extend(anchor_text(anchor) for anchor in window.anchor_details)
    return tuple(lines)


def _display_issues(brief: Brief) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(diagnostic_text(issue.code, issue.message) for issue in brief.issues)
    )


def _md_items(lines: tuple[str, ...]) -> list[str]:
    return [f"- {line}" for line in lines]


def brief_markdown(brief: Brief, result: AnalysisResult | None = None) -> str:
    scenarios = {item.scenario_id: item for item in result.scenarios} if result else {}
    title = "盘中简报" if brief.timeframe.endswith("m") else "收盘摘要"
    lines = [
        f"# {brief.symbol} · {title}",
        "",
        f"{timeframe_text(brief.timeframe)} · 行情截至 {brief.market_asof} · {status_text(brief.status)}",
        f"{mode_text(brief.mode)} · {brief_feed_text(brief)} · {adjustment_text(brief.adjustment)}",
        f"分析价格 {price_text(brief.latest_price)}",
        "",
    ]
    if phase := us_scoped_phase_text(brief):
        lines += [phase, ""]
    if coverage := us_coverage_text(brief, details=True):
        lines += [*_md_items(coverage), ""]
    if close := us_core_close_text(brief):
        lines += [close, ""]
    if desk := us_equity_desk_text(brief, details=True):
        lines += ["## 常规背景与全时段", "", *_md_items(desk), ""]
    if desk := us_index_desk_text(brief, details=True):
        lines += ["## 原生指数与独立夜盘工具", "", *_md_items(desk), ""]
    if watch := equity_intraday_watch_text(brief, details=True):
        lines += [*_md_items(watch), ""]
    opening = decision_reading(brief)
    if opening:
        lines += [*_md_items(opening), ""]
    if sections := guidance_sections(brief):
        lines += ["## 单标的预案" if brief.us_equity_calendar else "## 单指数预案", ""]
        for name, content in sections:
            lines += [f"### {name}", "", *_md_items(content), ""]
    for name, content in index_context_sections(brief):
        lines += [f"## {name}", "", *_md_items(content), ""]
    if (heading := outlook_heading(brief)) is not None:
        lines += [f"## {heading}", ""]
    if not opening:
        for title, content in summary_cards(brief):
            lines += [f"### {title}", "", *_md_items(content), ""]
    if not brief.cards:
        lines += ["当前没有达到规则和证据要求的候选。", ""]
    lines += [
        "## 与上次相比",
        "",
        *_md_items(watch_history(brief)),
        *_md_items(comparison_text(brief)),
        "",
        forecast_message(brief.forecast_status),
        "",
    ]
    if brief.retrospective:
        lines += ["模型结果为回顾性重算。", ""]
    if brief.forecasts:
        lines += [
            "| 事件 | 候选 | 期限 | 状态 | 概率 |",
            "| --- | --- | --- | --- | --- |",
            *("| " + " | ".join(forecast_row(brief, item)) + " |" for item in brief.forecasts),
            "",
        ]
    lines += ["## 核对依据", "", *_md_items(_window_details(brief)), ""]
    if rows := decision_evidence(brief):
        lines += ["### 合格池与观察条件", "", *_md_items(rows), ""]
    if opening:
        if brief.index_decision:
            lines += ["### 展示候选的判断与条件", "", *_md_items(opening_reading(brief)), ""]
        if references := observation_evidence_lines(brief):
            lines += ["### 仅观察条件的原始依据", "", *_md_items(references), ""]
        for title, content in summary_cards(brief):
            lines += [f"### {title}", "", *_md_items(content), ""]
    if brief.cards:
        lines += [METRIC_NOTE, ""]
        if omitted := omission_text(brief):
            lines += [omitted, ""]
    for index, card in enumerate(brief.cards):
        lines += [
            f"### {card_role(index)} · {candidate_title(card)}",
            "",
            _card_metrics(card),
            "",
        ]
        if purpose := classical_purpose_text(card, as_of=brief.evidence_as_of or brief.as_of):
            lines += [purpose, ""]
        if card.structure is not None:
            lines += [*_md_items(structure_evidence(card.structure)), ""]
        if alternation := alternation_lines(card.classical_guidance):
            lines += ["#### 交替观察", "", *_md_items(alternation), ""]
        if appearance := appearance_lines(card.classical_guidance, card.appearance_rank_bonus):
            lines += ["#### 浪级协调性", "", *_md_items(appearance), ""]
        if golden := guideline_target_lines(card.classical_guidance, golden_only=True):
            lines += ["#### 黄金分段", "", *_md_items(golden), ""]
        if card.classical_guidance and (
            multiples := wave_multiple_lines(card.classical_guidance.multiples)
        ):
            lines += ["#### 已完结浪段比例对照", "", *_md_items(multiples), ""]
        if retracement := retracement_lines(card.classical_guidance):
            lines += ["#### 回撤区域参考", "", *_md_items(retracement), ""]
        if scenario := scenarios.get(card.scenario_id):
            lines += ["#### 规则复核", "", *_md_items(rule_evidence(scenario)), ""]
    if brief.weekly is not None:
        weekly = brief.weekly
        lines += [
            "### 周线背景",
            "",
            f"行情截至 {weekly.market_asof} · {status_text(weekly.status)}",
            "",
            *(
                f"- {card_role(index)} · {candidate_title(card)}"
                for index, card in enumerate(weekly.cards)
            ),
            "",
        ]
    evidence = (
        ("经典术语与旧称", classical_terminology(brief.engine_version)),
        (
            "盘中跨周期父子浪" if brief.timeframe.endswith("m") else "日周父子浪",
            relation_evidence(brief),
        ),
        ("历史条件触发记录", transition_evidence(brief)),
        ("同根双向歧义", zigzag_ambiguity_lines(result)),
        ("复合调整阶段", compound_stage_lines(result)),
        ("其他候选的三角形时间观察", _other_triangle_timing(brief, result)),
        ("其他候选的结构证据", _other_structures(brief, result)),
        ("数据与搜索提示", _display_issues(brief)),
    )
    for title, items in evidence:
        if items:
            lines += [f"### {title}", "", *_md_items(items), ""]
    if summary := impulse_detail_summary(result):
        lines += ["### 榜外推动证据", "", summary, ""]
        for title, items in impulse_detail_sections(result):
            lines += [f"#### {title}", "", *_md_items(items), ""]
    lines += [
        "原始代码、精确分析字段和快照标识可查 [摘要 JSON](brief.json) 与 [规则 JSON](daily.json)。",
        "",
    ]
    return "\n".join(lines)


def brief_html(
    brief: Brief, result: AnalysisResult | None = None, *, charts=False, folder="."
) -> str:
    scenarios = {item.scenario_id: item for item in result.scenarios} if result else {}
    phase = us_scoped_phase_text(brief)
    phase_clock = f"<p>{html.escape(phase)}</p>" if phase else ""
    coverage = us_coverage_text(brief, details=True)
    if coverage:
        phase_clock += _item_list(coverage)
    close = us_core_close_text(brief)
    core_close = f"<p>{html.escape(close)}</p>" if close else ""
    desk = us_equity_desk_text(brief, details=True)
    desk_section = ("<h2>常规背景与全时段</h2>" + _item_list(desk)) if desk else ""
    if index_desk := us_index_desk_text(brief, details=True):
        desk_section += "<h2>原生指数与独立夜盘工具</h2>" + _item_list(index_desk)
    if watch := equity_intraday_watch_text(brief, details=True):
        desk_section += _item_list(watch)
    sections = guidance_sections(brief)
    guidance = (
        ("<h2>单标的预案</h2>" if brief.us_equity_calendar else "<h2>单指数预案</h2>")
        + "".join(
            f"<section><h3>{html.escape(name)}</h3>{_item_list(content)}</section>"
            for name, content in sections
        )
        if sections
        else ""
    )
    context = "".join(
        f"<section><h2>{html.escape(name)}</h2>{_item_list(content)}</section>"
        for name, content in index_context_sections(brief)
    )
    heading = outlook_heading(brief)
    outlook = f"<h2>{html.escape(heading)}</h2>" if heading else ""
    cards = "".join(
        f"<section class='card'><h3>{html.escape(title)}</h3>{_item_list(lines)}</section>"
        for title, lines in summary_cards(brief)
    )
    if not cards:
        cards = "<p>当前没有达到规则和证据要求的候选。</p>"
    comparisons = "".join(f"<p>{html.escape(line)}</p>" for line in comparison_text(brief))
    retrospective = "<p>模型结果为回顾性重算。</p>" if brief.retrospective else ""
    forecasts = ""
    if brief.forecasts:
        rows = "".join(
            "<tr>"
            + "".join(f"<td>{html.escape(cell)}</td>" for cell in forecast_row(brief, item))
            + "</tr>"
            for item in brief.forecasts
        )
        forecasts = (
            "<h2>概率结果</h2><table><thead><tr><th>事件</th><th>候选</th><th>期限</th>"
            f"<th>状态</th><th>概率</th></tr></thead><tbody>{rows}</tbody></table>"
        )

    opening = decision_reading(brief)
    evidence = [_evidence_details("分析范围和起点", _window_details(brief))]
    if rows := decision_evidence(brief):
        evidence.append(_evidence_details("合格池与观察条件", rows))
    if opening:
        if brief.index_decision:
            evidence.append(_evidence_details("展示候选的判断与条件", opening_reading(brief)))
        if refs := observation_evidence_lines(brief):
            evidence.append(_evidence_details("仅观察条件的原始依据", refs))
        if cards:
            evidence.append(f"<details><summary>候选条件与目标参考</summary>{cards}</details>")
            cards = ""
    for index, card in enumerate(brief.cards):
        lines = _evidence_details(
            "子浪证据", structure_evidence(card.structure) if card.structure is not None else ()
        )
        lines += _evidence_details("交替观察", alternation_lines(card.classical_guidance))
        lines += _evidence_details(
            "浪级协调性", appearance_lines(card.classical_guidance, card.appearance_rank_bonus)
        )
        lines += _evidence_details(
            "黄金分段", guideline_target_lines(card.classical_guidance, golden_only=True)
        )
        if card.classical_guidance:
            lines += _evidence_details(
                "已完结浪段比例对照", wave_multiple_lines(card.classical_guidance.multiples)
            )
        lines += _evidence_details("回撤区域参考", retracement_lines(card.classical_guidance))
        if scenario := scenarios.get(card.scenario_id):
            lines += _evidence_details("规则复核", rule_evidence(scenario))
        title = f"{card_role(index)} · {candidate_title(card)}"
        details = [_card_metrics(card)]
        if purpose := classical_purpose_text(card, as_of=brief.evidence_as_of or brief.as_of):
            details.append(purpose)
        paragraphs = "".join(f"<p>{html.escape(line)}</p>" for line in details)
        evidence.append(f"<section><h3>{html.escape(title)}</h3>{paragraphs}{lines}</section>")
    if weekly := brief.weekly:
        evidence.append(
            _evidence_details(
                "周线背景",
                (
                    f"行情截至 {weekly.market_asof} · {status_text(weekly.status)}",
                    *(
                        f"{card_role(index)} · {candidate_title(card)}"
                        for index, card in enumerate(weekly.cards)
                    ),
                ),
            )
        )
    evidence.extend(
        (
            _evidence_details("经典术语与旧称", classical_terminology(brief.engine_version)),
            _evidence_details(
                "盘中跨周期父子浪" if brief.timeframe.endswith("m") else "日周父子浪",
                relation_evidence(brief),
            ),
            _evidence_details("历史条件触发记录", transition_evidence(brief)),
            _evidence_details("同根双向歧义", zigzag_ambiguity_lines(result)),
            _evidence_details("复合调整阶段", compound_stage_lines(result)),
            _evidence_details("其他候选的三角形时间观察", _other_triangle_timing(brief, result)),
            _evidence_details("其他候选的结构证据", _other_structures(brief, result)),
            _evidence_details("数据与搜索提示", _display_issues(brief)),
        )
    )
    if summary := impulse_detail_summary(result):
        evidence.append(f"<p>{html.escape(summary)}</p>")
        evidence.extend(
            _evidence_details(title, items) for title, items in impulse_detail_sections(result)
        )
    metrics = f"<p>{METRIC_NOTE}</p>" if brief.cards else ""
    links = f"在简报目录中补图 <code>elliottwaver reports chart .</code>（{html.escape(folder)}）"
    if charts:
        links = '<a href="daily.html">打开 K 线图</a>'
        if brief.weekly:
            links += ' · <a href="weekly.html">打开周线图</a>'
    return f"""<!doctype html>
<html lang="zh"><meta charset="utf-8">
<title>{html.escape(brief.symbol)} · ElliottWaver 收盘摘要</title>
<style>
body{{font:15px/1.55 system-ui,sans-serif;margin:0;background:#f4f7fa;color:#1b2b3a}}
main{{max-width:1100px;margin:24px auto;padding:0 18px}}
header{{background:#12324a;color:#fff;padding:22px;border-radius:10px}}
.card{{background:#fff;border:1px solid #d8e2ea;border-radius:10px;padding:16px;margin:14px 0}}
table{{border-collapse:collapse;width:100%;background:#fff}}
th,td{{border:1px solid #d8e2ea;padding:8px;text-align:left}}
</style>
<main><header><h1>{html.escape(brief.symbol)} · 收盘摘要</h1>
<p>{html.escape(timeframe_text(brief.timeframe))} · 行情截至 {brief.market_asof} ·
{html.escape(status_text(brief.status))}</p>
<p>{html.escape(mode_text(brief.mode))} · {html.escape(brief_feed_text(brief))} ·
{html.escape(adjustment_text(brief.adjustment))}</p>
<p>分析价格 {price_text(brief.latest_price)}</p>{phase_clock}{core_close}{desk_section}
{_item_list(opening) if opening else ""}</header>
{guidance}{context}{outlook}{cards}<section id="history"><h2>与上次相比</h2>
{_item_list(watch_history(brief))}{comparisons}</section>{retrospective}
<p>{html.escape(forecast_message(brief.forecast_status))}</p>{forecasts}
<p>{links}</p>
<h2 id="evidence">核对依据</h2>{metrics}<p>{html.escape(omission_text(brief))}</p>
{"".join(evidence)}
<p><a href="brief.json">原始摘要 JSON</a> · <a href="daily.json">分析与规则 JSON</a></p>
</main></html>"""


def _item_list(lines: tuple[str, ...]) -> str:
    if not lines:
        return ""
    return "<ul>" + "".join(f"<li>{html.escape(line)}</li>" for line in lines) + "</ul>"


def _evidence_details(title: str, lines: tuple[str, ...]) -> str:
    if not lines:
        return ""
    return f"<details><summary>{html.escape(title)}</summary>{_item_list(lines)}</details>"


def read_brief_report(
    directory: Path, *, expected_digest: str | None = None
) -> tuple[Brief, AnalysisResult]:
    brief, main, _ = read_brief_report_components(directory, expected_digest=expected_digest)
    return brief, main


def read_brief_report_components(
    directory: Path, *, expected_digest: str | None = None, catalog: bool = False
) -> tuple[Brief, AnalysisResult, AnalysisResult | None]:
    """Read the brief and both analyses from the same verified archive."""
    try:
        manifest_bytes = (directory / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes.decode())
        files = manifest["files"]
        required = {"brief.json", "daily.json"}
        allowed = required | {"weekly.json", "report.md", "index.html", "daily.html", "weekly.html"}
        control_files = {"manifest.json"}
        requires_receipt = manifest["schema_version"] == "1.3" or (
            manifest["schema_version"] in {"1.4", "1.5"} and manifest.get("mode") == "LIVE"
        )
        if requires_receipt:
            control_files.add(ISSUANCE_FILE)
        if (
            manifest["schema_version"] not in {"1.0", "1.1", "1.2", "1.3", "1.4", "1.5"}
            or not required <= set(files) <= allowed
            or {p.name for p in directory.iterdir()} != set(files) | control_files
        ):
            raise ValueError("report file set or version mismatch")
        if "presentation" in manifest:
            presentation = manifest["presentation"]
            if (
                set(presentation) != {"version", "formats", "charts"}
                or presentation["version"] != "brief-render-v24"
                or type(presentation["charts"]) is not bool
                or not set(presentation["formats"]) <= BRIEF_FORMATS
            ):
                raise ValueError("invalid presentation policy")
            expected = set(required)
            if "weekly.json" in files:
                expected.add("weekly.json")
            if "html" in presentation["formats"]:
                expected.add("index.html")
            if "md" in presentation["formats"]:
                expected.add("report.md")
            if presentation["charts"]:
                if "index.html" not in expected:
                    raise ValueError("chart requires HTML")
                expected.add("daily.html")
                if "weekly.json" in files:
                    expected.add("weekly.html")
            if expected != set(files):
                raise ValueError("invalid presentation file set")
        elif "index.html" in files and (
            "daily.html" not in files or ("weekly.json" in files and "weekly.html" not in files)
        ):
            raise ValueError("missing archived chart")
        payload = {}
        for name, checksum in files.items():
            data = (directory / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != checksum:
                raise ValueError(f"checksum mismatch for {name}")
            if name.endswith(".json"):
                payload[name] = json.loads(data)
        brief_raw = payload["brief.json"]
        brief = Brief.model_validate(brief_raw)
        if brief.issuance_required and (brief.mode != "LIVE" or not requires_receipt):
            raise ValueError("brief requires a LIVE publication receipt")
        business_digest = digest(
            {k: v for k, v in brief_raw.items() if k not in {"brief_digest", "generated_at"}}
        )
        if not business_digest == brief.brief_digest == manifest["brief_digest"]:
            raise ValueError("brief digest mismatch")
        if expected_digest is not None and brief.brief_digest != expected_digest:
            raise ValueError("report identity mismatch")
        if (
            manifest["source_snapshot_id"],
            manifest["input_snapshot_id"],
            manifest["result_digest"],
        ) != (brief.source_snapshot_id, brief.input_snapshot_id, brief.result_digest):
            raise ValueError("report input identity mismatch")

        def checked_analysis(name, expected):
            raw = payload[name]
            result = AnalysisResult.model_validate(raw)
            identity = digest(
                {
                    k: v
                    for k, v in raw.items()
                    if k not in {"run_id", "result_digest", "analyzed_at", "mode"}
                }
            )
            if (
                identity != result.result_digest
                or result.result_digest != expected.result_digest
                or result.input_snapshot_id != expected.input_snapshot_id
                or result.instrument.canonical_symbol != brief.symbol
                or result.instrument.us_equity_calendar != brief.us_equity_calendar
                or result.instrument.us_native_index_calendar != brief.us_native_index_calendar
                or (
                    result.instrument.us_session_profile
                    if result.instrument.us_archive_calendar
                    else None
                )
                != brief.us_archive_profile
                or result.mode != brief.mode
                or result.as_of != brief.as_of
                or result.evidence_as_of != brief.evidence_as_of
                or result.observation_scope != expected.observation_scope
                or (
                    expected.reading is not None
                    and search_reading(result) != expected.reading.search
                )
            ):
                raise ValueError(f"analysis identity mismatch for {name}")
            return result

        result = checked_analysis("daily.json", brief)
        if brief.forecast_market is not None and (
            brief.forecast_market.instrument_id != result.instrument.instrument_id
            or brief.last_bar_end_at != result.last_bar_end_at
        ):
            raise ValueError("forecast market witness does not match the archived analysis")
        if brief.daily_fallback is not None and result.feed != brief.daily_fallback.selected_feed:
            raise ValueError("fallback brief does not use the audited source")
        weekly = checked_analysis("weekly.json", brief.weekly) if brief.weekly is not None else None
        if weekly is None and "weekly.json" in payload:
            raise ValueError("weekly analysis does not belong to this brief")
        for relation in brief.wave_relations:
            if (pair := relation.target_confluence) is not None and pair.max_distance != max(
                0.5 * (brief.decision_atr or 0), 2 * result.instrument.tick_size
            ):
                raise ValueError("invalid price confluence distance for its issuing input")
        planned_version = (
            "1.5"
            if brief.index_context is not None
            else "1.4"
            if brief.index_guidance is not None
            else None
        )
        actual_version = manifest["schema_version"]
        if (
            (actual_version if actual_version in {"1.4", "1.5"} else None) != planned_version
            or (planned_version is not None and manifest.get("mode") != brief.mode)
            or (
                brief.index_context is not None
                and brief.index_context.main_snapshot_id != brief.input_snapshot_id
            )
        ):
            raise ValueError("invalid index guidance report version, mode or input")
        if catalog:
            from elliottwaver.visualization.publication_stamp import remember

            checked = {**files, "manifest.json": hashlib.sha256(manifest_bytes).hexdigest()}
            stamp = read_issuance(directory, brief, _files=checked) if requires_receipt else None
            if brief.mode != "LIVE" or brief.retrospective:
                remember(directory, checked, result.instrument, None)
            elif stamp is not None:
                remember(directory, checked, result.instrument, stamp)
        elif requires_receipt:
            read_issuance(directory, brief)
        return brief, result, weekly
    except (
        OSError,
        TypeError,
        KeyError,
        ValueError,
        AttributeError,
        PublicationWindowElapsed,
    ) as exc:
        raise DataError(f"BRIEF_REPORT_INVALID: {exc}") from exc


def render_issued_brief(run: BriefRun, issued_from: Path, root: Path, formats, renderer) -> Path:
    """Render an already verified LIVE decision without opening a new issuance window."""
    if issued_from.parent == (root / run.brief.symbol / "archive" / "brief").resolve():
        # Chart-only retries use export_charts alongside the original lightweight report.
        files = {"html": "index.html", "md": "report.md"}
        if set(formats) == {fmt for fmt, name in files.items() if (issued_from / name).is_file()}:
            return issued_from
    return publish_brief(run, root, formats, renderer, issued_from=issued_from)


def publish_brief(
    run: BriefRun,
    root: Path,
    formats=("html", "md"),
    renderer=None,
    *,
    clock: Callable[[], datetime] | None = None,
    issued_from: Path | None = None,
) -> Path:
    formats = tuple(sorted(set(formats)))
    charts = renderer is not None and "html" in formats
    renderer = renderer or "plotly"
    if set(formats) - BRIEF_FORMATS or renderer not in {"plotly", "svg"}:
        raise ExportError("Unsupported brief format")
    if run.result.input_snapshot_id != run.prepared.snapshot_id:
        raise ExportError("Brief result does not match the prepared input snapshot")
    if any(
        result is not None and result.mode != run.brief.mode
        for result in (run.result, run.weekly_result)
    ):
        raise ExportError("Brief and analysis results must have the same mode")
    render_identity = [
        run.brief.brief_digest,
        formats,
        renderer,
        BRIEF_TEXT_RENDER_VERSION if formats else "brief-render-v2",
    ]
    if formats and classical_terminology(run.brief.engine_version):
        render_identity.append(CLASSICAL_TERMS_RENDER_VERSION)
    if "html" in formats:
        render_identity.append(charts)
    if charts and renderer == "plotly":
        render_identity.append(PLOTLY_RENDER_VERSION)
    live = run.brief.mode == "LIVE"
    with_guidance = run.brief.index_guidance is not None
    with_context = run.brief.index_context is not None
    if live:
        render_identity.append("live-issuance-v1")
    now = clock or (lambda: datetime.now(UTC))
    destination = (
        root
        / run.brief.symbol
        / "archive"
        / "brief"
        / f"{run.brief.market_asof}_{digest(render_identity)}"
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".brief-", dir=destination.parent))
    installed = False
    committed = False
    try:
        origin = None
        if issued_from is not None:
            issued = read_brief_report_components(
                issued_from, expected_digest=run.brief.brief_digest
            )
            if not live or issued != (run.brief, run.result, run.weekly_result):
                raise ExportError("Cannot render a different decision under this receipt")
            if destination.resolve() == issued_from.resolve():
                return destination
            origin = json.loads((issued_from / "manifest.json").read_bytes())
        atomic_write(staging / "brief.json", canonical_json(run.brief))
        atomic_write(staging / "daily.json", canonical_json(run.result))
        if run.weekly_result is not None and run.weekly_prepared is not None:
            if run.weekly_result.input_snapshot_id != run.weekly_prepared.snapshot_id:
                raise ExportError("Weekly result does not match the prepared input snapshot")
            atomic_write(staging / "weekly.json", canonical_json(run.weekly_result))
        if "md" in formats:
            atomic_write(staging / "report.md", brief_markdown(run.brief, run.result))
        if "html" in formats:
            atomic_write(
                staging / "index.html",
                brief_html(run.brief, run.result, charts=charts, folder=destination.name),
            )
        if charts:
            atomic_write(
                staging / "daily.html",
                render_html(run.result, run.prepared, renderer),
            )
            if run.weekly_result is not None and run.weekly_prepared is not None:
                atomic_write(
                    staging / "weekly.html",
                    render_html(run.weekly_result, run.weekly_prepared, renderer),
                )
        if origin:
            for name in ("brief.json", "daily.json", "weekly.json"):
                if name in origin["files"]:
                    shutil.copyfile(issued_from / name, staging / name)
        files = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in staging.iterdir()
        }
        atomic_write(
            staging / "manifest.json",
            canonical_json(
                {
                    "schema_version": (
                        "1.5"
                        if with_context
                        else "1.4"
                        if with_guidance
                        else (
                            "1.3"
                            if live
                            else ("1.2" if run.brief.schema_version == "1.2" else "1.1")
                        )
                    ),
                    **({"mode": run.brief.mode} if with_guidance or with_context else {}),
                    **(
                        {
                            "presentation": {
                                "version": "brief-render-v24",
                                "formats": formats,
                                "charts": charts,
                            }
                        }
                        if formats
                        else {}
                    ),
                    **({"issued_manifest": origin} if origin else {}),
                    "renderer": renderer,
                    "brief_digest": run.brief.brief_digest,
                    "source_snapshot_id": run.brief.source_snapshot_id,
                    "input_snapshot_id": run.brief.input_snapshot_id,
                    "result_digest": run.brief.result_digest,
                    "engine_version": run.brief.engine_version,
                    "config_hash": run.brief.config_hash,
                    "catalog": catalog_metadata(
                        timeframe=run.brief.timeframe,
                        feed=run.brief.feed,
                        mode=run.brief.mode,
                        status=run.brief.status,
                        market_asof=run.brief.market_asof,
                        bar_end=run.prepared.bars[-1].end_at,
                        as_of=run.brief.as_of,
                        retrospective=run.brief.retrospective,
                        continuous=run.brief.continuous_instrument_id is not None,
                        us_equity_calendar=run.brief.us_equity_calendar,
                        us_native_index_calendar=run.brief.us_native_index_calendar,
                        us_archive_profile=run.brief.us_archive_profile,
                    ),
                    "files": files,
                }
            ),
        )
        if origin:
            shutil.copyfile(issued_from / ISSUANCE_FILE, staging / ISSUANCE_FILE)
            read_brief_report(staging, expected_digest=run.brief.brief_digest)
        if live and destination.exists():
            read_brief_report(destination, expected_digest=run.brief.brief_digest)
            if (
                origin
                and (destination / ISSUANCE_FILE).read_bytes()
                != (staging / ISSUANCE_FILE).read_bytes()
            ):
                raise ExportError("Existing representation has a different receipt")
            return destination
        if live and not origin:
            (staging / ISSUANCE_PENDING).touch()
            _check_publication_time(run.brief, now())
        try:
            os.replace(staging, destination)
            installed = True
        except OSError as exc:
            if exc.errno not in {errno.ENOTEMPTY, errno.EEXIST}:
                raise
            read_brief_report(destination, expected_digest=run.brief.brief_digest)
            manifest = json.loads((destination / "manifest.json").read_text())
            if set(manifest["files"]) != set(files) or manifest.get("renderer") != renderer:
                raise ExportError("Existing brief representation mismatch") from exc
        if origin:
            committed = True
        elif live and installed:
            readable_at = now()
            _check_publication_time(run.brief, readable_at)
            manifest_hash = hashlib.sha256((destination / "manifest.json").read_bytes())
            receipt = {
                "schema_version": "1.0",
                "brief_digest": run.brief.brief_digest,
                "manifest_sha256": manifest_hash.hexdigest(),
                "readable_at": readable_at.isoformat(),
                "signal_bar_start_at": run.prepared.bars[-1].start_at.isoformat(),
            }
            receipt_path = destination / ISSUANCE_FILE
            atomic_write(
                receipt_path, canonical_json({**receipt, "receipt_sha256": digest(receipt)})
            )
            completed_at = now()
            _check_publication_time(run.brief, completed_at)
            if completed_at != readable_at:
                receipt["readable_at"] = completed_at.isoformat()
                atomic_write(
                    receipt_path, canonical_json({**receipt, "receipt_sha256": digest(receipt)})
                )
                _check_publication_time(run.brief, now())
            (destination / ISSUANCE_PENDING).unlink()
            committed = True
        return destination
    except ExportError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ExportError(
            f"Brief export failed ({type(exc).__name__}); no incomplete brief was published"
        ) from exc
    finally:
        if live and installed and not committed:
            # Keep an interrupted, unissued attempt out of report discovery.
            os.replace(destination, staging)
        if staging.exists():
            shutil.rmtree(staging)
