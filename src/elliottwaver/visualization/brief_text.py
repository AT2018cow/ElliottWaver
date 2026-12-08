"""Shared user-facing wording for terminal and exported briefs."""

from datetime import datetime
from decimal import Decimal
from itertools import pairwise
from typing import NamedTuple
from zoneinfo import ZoneInfo

from elliottwaver.compound_grammar import COMBINATIONS, COMPOUND_PROOF
from elliottwaver.engine.rules import (
    RUNNING_FLAT_PROOF,
    SHORT_C_PROOF,
    SHORT_FIFTH_PROOF,
    TRIANGLE_TYPICAL_EXPANSION,
    triangle_expansion_ratio,
)
from elliottwaver.schemas.brief import (
    Brief,
    BriefAnchor,
    BriefCard,
    BriefForecast,
    BriefPeriod,
    GroupingFollowup,
)
from elliottwaver.schemas.classical_guidance import ClassicalGuidance, WaveMultiple
from elliottwaver.schemas.index_context import IntradayTrack
from elliottwaver.schemas.index_plan import IndexTrack
from elliottwaver.schemas.market import Instrument, asset_type_for
from elliottwaver.schemas.outlook import OutlookCase
from elliottwaver.schemas.wave import (
    AnalysisResult,
    DegreeEstimate,
    LevelCondition,
    PriceZone,
    RuleResult,
    StructureLeg,
    StructureNode,
    WaveObservationScope,
    WaveScenario,
    WaveStructure,
    compound_prefix_key,
)
from elliottwaver.util import digest

STATUS = {
    "OK": "分析正常",
    "UNCLEAR": "判断尚不明确",
    "INSUFFICIENT_DATA": "行情不足",
    "STALE_DATA": "行情已过期",
    "SEARCH_LIMITED": "搜索达到上限，候选可能不完整",
    "VERIFIED": "已验证",
    "PROVISIONAL": "待核实",
    "PENDING": "待确认",
    "UNVERIFIED": "尚未验证",
    "UNAVAILABLE": "暂无证据",
    "UNRESOLVED": "尚未找到匹配结构",
    "REJECTED": "未通过规则",
    "UNDETERMINED": "无法判断",
    "INCOMPATIBLE": "结构不匹配",
    "UNKNOWN": "未找到匹配",
    "APPROVED": "已验证可发布",
    "UNCALIBRATED": "尚未校准",
    "INSUFFICIENT_EVIDENCE": "验证证据不足",
    "OUT_OF_SCOPE": "超出模型适用范围",
    "UNDEFINED_EVENT": "缺少可观察条件",
    "UNSUPPORTED_BIN": "该概率区间的验证样本不足",
    "MODEL_INVALID": "模型不可用",
    "TRIGGERED": "已触发",
    "OBSERVED_AFTER_GAP": "缺口后观测到触及，无法判断是否为首次触发",
    "AMBIGUOUS_SAME_BAR": "同一根 K 线内先后无法判断",
}
DEGREE = {
    "SUBMINUETTE": "亚微浪级",
    "MINUETTE": "微浪级",
    "MINUTE": "细浪级",
    "MINOR": "小浪级",
    "INTERMEDIATE": "中浪级",
    "PRIMARY": "主浪级",
    "CYCLE": "循环浪级",
    "SUPERCYCLE": "超级循环浪级",
    "GRAND_SUPERCYCLE": "大超级循环浪级",
    "UNKNOWN": "浪级待定",
}
PATTERN = {
    "IMPULSE": "推动浪",
    "ZIGZAG_ABC": "锯齿形 ABC",
    "TRIANGLE": "三角形",
    "FLAT": "平台形",
    "DIAGONAL": "楔形",
    "WXY": "双锯齿 WXY",
    "DOUBLE_ZIGZAG": "双锯齿 WXY",
    "DOUBLE_THREE": "双重三浪 WXY",
    "WXYXZ": "三重复合调整 WXYXZ",
    "TRIPLE_ZIGZAG": "三重锯齿 WXYXZ",
    "TRIPLE_THREE": "三重三浪 WXYXZ",
    "SHORT_C_ZIGZAG": "短 C 锯齿",
    "TRUNCATED_FIFTH": "第 5 浪截短的推动浪",
    "REGULAR_FLAT": "普通平台形",
    "EXPANDED_FLAT": "扩展平台形",
    "RUNNING_FLAT": "顺势平台形",
    "CONTRACTING_TRIANGLE": "收敛三角形",
    "EXPANDING_TRIANGLE": "扩散三角形",
    "BARRIER_TRIANGLE": "阻挡三角形",
    "CONTRACTING_DIAGONAL": "收敛楔形",
    "EXPANDING_DIAGONAL": "扩散楔形",
    "LEADING_DIAGONAL": "引导楔形",
    "ENDING_DIAGONAL": "终结楔形",
}
CONDITION = {
    "ADVANCE": "推进信号",
    "CURRENT_EVIDENCE": "当前浪的验证条件",
    "CONFIRMATION": "确认条件",
    "INVALIDATION": "失效条件",
    "STAGE_EXIT": "需重新数浪",
}
STOP_REASONS = {
    "NO_ADVANCE_GATE": "暂无下一浪的推进门槛",
    "NO_VALID_TARGET": "当前暂无可用目标",
    "NO_STOP": "暂无可用的失效条件",
    "STOP_ALREADY_HIT": "发行时已触发停止条件，需重新数浪",
    "THRUST_WINDOW_SHORTER_THAN_HORIZON": "短推剩余观察期不足以发行固定期限事件",
}
METRIC_NOTE = (
    "质量分衡量形态吻合程度，覆盖率表示可用评分证据的比例。候选权重只衡量本次候选之间的相对支持度。"
)
CLASSICAL_TERMS_RENDER_VERSION = "classical-terms-v33"
_MOTIVE_PATTERNS = frozenset({"IMPULSE", "DIAGONAL"})


def classical_terminology(engine_version: str) -> tuple[str, ...]:
    if not engine_version.endswith("/classical_v1"):
        return ()
    return (
        "术语只用于解释数法。推动结构的数字 1–5 称主干浪，调整结构的分段通常用字母，"
        "例如 A–B–C 或 W–X–Y。数字 2、4 本身是调整，字母浪也可以有推动结构。",
        "经典用途词区分进展浪（progressive）、下行的回归浪（regressive）和调整内的反弹"
        "（proregressive）。数字或字母、局部涨跌和跨度均不能单独证明长期牛熊。",
        "不规则二型（irregular type 2）与不规则顶部不是独立浪型。经典书中的例子可重划为"
        "第三浪延长。遇到相似盘面须重新核对分浪证据，不能仅凭外形指定第三浪或判为顺势平台。",
        "所谓双重回撤不是第五浪延长后的硬规则。按已证的前级回撤参照和后续实际结构核对。"
        "半月是走势外观，A–B 底也不作独立形态。没有标准分浪证据时保留待定。",
    )


def classical_purpose_text(candidate: BriefCard | WaveScenario, *, as_of: datetime) -> str | None:
    """Explain the candidate only in its visible, structurally witnessed parent context."""
    if candidate.structure is None or candidate.structure.version != "classical_structure_v1":
        return None
    parents = tuple(
        option
        for option in candidate.parent_options
        if option.status == "VERIFIED"
        and option.parent_direction is not None
        and option.parent_witness_at is not None
        and option.parent_witness_at <= as_of
    )
    if not parents:
        return None
    if candidate.pattern_direction == "DOWN":
        return "在已证父浪的范围内，本段下行可用「回归」描述。这个称呼不是长期熊市判定。"
    corrective = [option for option in parents if option.parent_pattern not in _MOTIVE_PATTERNS]
    if corrective:
        if len(corrective) != len(parents):
            return "已证父位有不同用途解释，当前不能统一判作进展浪或调整内的反弹。"
        return "按已证的较大级别调整解释，本段上行是调整内的反弹。不据此判定长期反转。"
    if candidate.pattern_type not in _MOTIVE_PATTERNS or not all(
        option.parent_direction == "UP" and option.wave_label in {"1", "3", "5"}
        for option in parents
    ):
        return None
    labels = "、".join(sorted({option.wave_label for option in parents}))
    return (
        f"本段在已证父浪中对应数字浪 {labels}，跟随该级推动结构上行。"
        "只有排除更高一级及以上的调整，才能称为进展浪。"
    )


def price_text(value: float) -> str:
    text = format(Decimal(str(value)), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def target_range_text(zone: PriceZone, *, digits: int = 2) -> str:
    exact = f"{price_text(zone.low)}–{price_text(zone.high)}"
    low, high = f"{zone.low:.{digits}f}", f"{zone.high:.{digits}f}"
    if low == high or float(low) == 0:
        return exact
    if float(low) == zone.low and float(high) == zone.high:
        return exact
    return f"约 {low}–{high}"


def timeframe_text(value: str) -> str:
    labels = {"1d": "日线", "1w": "周线", "1mo": "月线", "1h": "60 分钟线"}
    return labels.get(value, f"{value[:-1]} 分钟线" if value.endswith("m") else value)


def status_text(value: str) -> str:
    return STATUS.get(value, "状态待查")


def direction_text(value: str | None) -> str:
    return {"UP": "偏上行", "DOWN": "偏下行"}.get(value, "方向待定")


def stage_text(stage: str) -> str:
    if stage == "COMPLETE":
        return "结构已完成"
    if stage.endswith("_DEVELOPING"):
        wave = stage.removesuffix("_DEVELOPING")
        if wave.startswith("W") and wave[1:].isdigit():
            return f"第 {wave[1:]} 浪进行中"
        return f"{wave} 浪进行中"
    return "阶段待定"


def degree_hint_text(hint: DegreeEstimate) -> str:
    interval = f"{hint.session_count} 个交易会话"
    if hint.trading_minutes is not None:
        interval += f"、覆盖 {hint.trading_minutes:g} 个交易分钟"
    if hint.anchor_status == "DEVELOPING":
        interval += "，末端仍在形成"
    return f"跨度提示 {DEGREE[hint.label]}（{interval}）"


def degree_text(candidate: BriefCard | WaveScenario) -> str:
    structure = candidate.structure
    classical = structure is not None and structure.version == "classical_structure_v1"
    text = (
        "绝对浪级未证"
        if candidate.degree == "UNKNOWN" and (classical or candidate.degree_estimate is not None)
        else DEGREE[candidate.degree]
    )
    if hint := candidate.degree_estimate:
        text += f" · {degree_hint_text(hint)}"
    return text


def observation_scope_text(scope: WaveObservationScope, symbol: str | Brief | Instrument) -> str:
    purpose = {
        "FAST_MARKET_DETAIL": "快市细看，核对日内摆动，不替代日线判断",
        "DAILY_SWINGS": "日线摆动，用独立证据核对较长趋势中的位置",
        "LONG_WINDOW_COMPRESSION": "长窗压缩，只用完整周，未闭合周不作已完成父腿",
    }[scope.purpose]
    start = market_time_text(scope.start_at, symbol)
    end = market_time_text(scope.end_at, symbol)
    return (
        f"{timeframe_text(scope.timeframe)}观察 · {purpose}。"
        f"所用行情 {start} 至 {end}，{scope.bar_count} 根已完成栏。"
    )


def has_confirmed_parent_step(candidate: BriefCard | WaveScenario) -> bool:
    return any(
        opt.status == "VERIFIED" and opt.relative_levels == 1 for opt in candidate.parent_options
    )


_PARTIAL_DEPTH_TEXT = "首层分浪已证，深层待证"


def _only_deeper_proof_pending(structure: WaveStructure, root: StructureNode) -> bool:
    return (
        structure.version == "classical_structure_v1"
        and structure.status in {"PENDING", "SEARCH_LIMITED"}
        and 1 <= structure.verified_depth < structure.requested_depth
        and set(structure.reasons) == {"DEEPER_EVIDENCE_INCOMPLETE"}
        and root.stage == "COMPLETE"
        and bool(root.child_links)
        and all(link.status == "VERIFIED" for link in root.child_links)
        and all(rule.status == "PASS" for rule in root.rules)
    )


def candidate_title(candidate: BriefCard | WaveScenario) -> str:
    name = PATTERN.get(candidate.variant or "", PATTERN[candidate.pattern_type])
    stage = stage_text(candidate.stage)
    structure = candidate.structure
    if structure is not None and structure.version == "classical_structure_v1" and structure.nodes:
        if candidate.stage == "COMPLETE" and structure.status != "VERIFIED":
            stage = "轮廓已闭合"
        root = structure.nodes[0]
        if root.node_id == structure.root_id and root.pattern_type == candidate.pattern_type:
            if root.pattern_type == "TRIANGLE":
                name = structure_pattern_text(root)
            elif root.pattern_type in COMBINATIONS:
                name = structure_pattern_text(root, classical=True)
                if root.stage == "COMPLETE" and not _compound_proven(root):
                    stage = "轮廓已闭合"
            if root.stage == "COMPLETE" and any(
                rule.status == "PENDING"
                and (
                    rule.rule_id in {SHORT_C_PROOF, RUNNING_FLAT_PROOF, SHORT_FIFTH_PROOF}
                    or rule.rule_id.startswith("SEGMENT_EXTREMA_")
                )
                for rule in root.rules
            ):
                stage = "轮廓已闭合 · 必要结构待证"
            elif _only_deeper_proof_pending(structure, root):
                stage = f"轮廓已闭合 · {_PARTIAL_DEPTH_TEXT}"
    direction = "上涨" if candidate.pattern_direction == "UP" else "下跌"
    return f"{direction}{name} · {stage}"


def _compound_proven(node: StructureNode) -> bool:
    return any(r.rule_id == COMPOUND_PROOF and r.status == "PASS" for r in node.rules)


COMPOUND_OUTLINES = {
    "WXY": "双重复合调整 WXY（组件待证）",
    "WXYXZ": "三重复合调整 WXYXZ（组件待证）",
}


def structure_pattern_text(node: StructureNode, *, classical: bool = False) -> str:
    name = PATTERN.get(node.variant or "", PATTERN[node.pattern_type])
    if (
        node.pattern_type in COMBINATIONS
        and (classical or any(r.rule_id == COMPOUND_PROOF for r in node.rules))
        and not _compound_proven(node)
    ):
        return COMPOUND_OUTLINES[node.pattern_type]
    if node.variant == "RUNNING_FLAT" and any(
        rule.rule_id == RUNNING_FLAT_PROOF and rule.status != "PASS" for rule in node.rules
    ):
        return "顺势平台轮廓（3-3-5 待证）"
    if node.variant == "SHORT_C_ZIGZAG" and not any(
        rule.rule_id == SHORT_C_PROOF and rule.status == "PASS" for rule in node.rules
    ):
        return "短 C 锯齿轮廓（5-3-5 待证）"
    if node.triangle_course is not None and node.triangle_course.form == "RUNNING":
        return f"顺势{name}"
    return name


def triangle_course_line(node: StructureNode) -> str | None:
    course = node.triangle_course
    if course is None:
        return None
    relation = "越过" if course.b_beyond_origin else "未越过"
    return (
        f"B 端点 {price_text(course.b_price)} {relation}起点 {price_text(course.origin_price)}"
        f" · 已可见 {course.known_at.isoformat()}"
    )


def triangle_geometry_line(node: StructureNode) -> str | None:
    if (
        node.triangle_course is None
        or node.status != "VERIFIED"
        or node.stage != "COMPLETE"
        or node.variant not in {"CONTRACTING_TRIANGLE", "BARRIER_TRIANGLE", "EXPANDING_TRIANGLE"}
    ):
        return None
    width = next(
        (rule for rule in node.rules if rule.rule_id == "TRIANGLE_SHAPE" and rule.status == "PASS"),
        None,
    )
    if width is None or width.observed is None or width.boundary is None:
        return None
    label = structure_pattern_text(node)
    barrier = " · B–D 为近水平的突破侧边" if node.variant == "BARRIER_TRIANGLE" else ""
    return (
        f"{label}{barrier} · A–C 与 B–D 同栏轨宽"
        f" {price_text(width.boundary)} → {price_text(width.observed)}"
    )


def triangle_expansion_line(node: StructureNode) -> str | None:
    if (
        node.pattern_type != "TRIANGLE"
        or node.status == "REJECTED"
        or any(rule.status == "FAIL" for rule in node.rules)
    ):
        return None
    complete = node.stage == "COMPLETE"
    records = {rule.rule_id: rule for rule in node.rules}
    if complete:
        if (
            node.variant != "EXPANDING_TRIANGLE"
            or node.status != "VERIFIED"
            or len(node.points) != 6
        ):
            return None
        label, positions = "扩散腿对前腿", "BCD"
    else:
        positions = {"D_DEVELOPING": "BC", "E_DEVELOPING": "BCD"}.get(node.stage)
        c_progress = records.get("TRIANGLE_C_EXPANDS")
        if (
            not positions
            or len(node.points) != len(positions) + 3
            or c_progress is None
            or c_progress.status != "PASS"
            or c_progress.known_at is None
            or not c_progress.evidence_bar_ids
            or any(
                p.pivot.state != "CONFIRMED" or p.pivot.confirmed_at is None
                for p in node.points[:-1]
            )
        ):
            return None
        label = "扩散候选的已确认腿对前腿"
    prices = tuple(p.pivot.price for p in node.points)
    lower, upper = TRIANGLE_TYPICAL_EXPANSION
    legs = []
    for position, leg in enumerate(positions, 2):
        ratio = triangle_expansion_ratio(prices, position)
        rule = records.get(f"TRIANGLE_{leg}_EXPANSION_RATIO")
        if rule is None or rule.status != "PASS" or rule.observed != float(ratio):
            return None
        description = "常见带内" if lower <= ratio <= upper else "常见带外"
        legs.append(f"{leg} {float(ratio):.6g}（{description}）")
    return f"{label} · {'、'.join(legs)} · 1.05–1.25 仅供参考，不作淘汰"


def diagonal_geometry_line(node: StructureNode) -> str | None:
    """Explain already-proved rail and leg tests without inferring a parent role."""
    if not node.diagonal_geometry or node.stage != "COMPLETE" or len(node.points) != 6:
        return None
    rules = {
        row.rule_id: (row.observed, row.boundary)
        for row in node.rules
        if row.status == "PASS" and row.observed is not None and row.boundary is not None
    }
    if not {"DIAGONAL_SHAPE", "DIAGONAL_LENGTH_4_2", "DIAGONAL_LENGTH_5_3"} <= rules.keys():
        return None
    expanded = node.diagonal_geometry == "EXPANDING"
    end, start = rules["DIAGONAL_SHAPE"]
    four, two = rules["DIAGONAL_LENGTH_4_2"]
    five, three = rules["DIAGONAL_LENGTH_5_3"]
    price = tuple(point.pivot.price for point in node.points)
    one = abs(price[1] - price[0])

    # Keep low-width valid rails distinct from an exact intersection.
    def points(value: float) -> str:
        label = f"{value:.8f}".rstrip("0").rstrip(".")
        return f"{value:.8g}" if value and label in {"0", "-0"} else label

    word, sign = ("扩散楔形", ">") if expanded else ("收缩楔形", "<")
    typical = three > one if expanded else three < one
    preference = "符合常见长短" if typical else "不符合常见长短"
    return (
        f"{word}几何 · 同坐标轨宽 {points(start)} → {points(end)} 点"
        f" · 浪4 {points(four)} {sign} 浪2 {points(two)}"
        f" · 浪5 {points(five)} {sign} 浪3 {points(three)}"
        f" · 浪3/浪1 {points(three)}/{points(one)} · {preference}，不是硬规则"
    )


def diagonal_overlap_line(node: StructureNode) -> str | None:
    """Distinguish the endpoint from the original observed range, not a veto."""
    if node.pattern_type != "DIAGONAL" or node.stage != "COMPLETE" or len(node.points) != 6:
        return None
    observed = next(
        (
            rule
            for rule in node.rules
            if rule.rule_id == "W4_NO_FULL_RETRACE"
            and rule.status == "PASS"
            and rule.observed is not None
            and rule.evidence_bar_ids
            and rule.known_at is not None
        ),
        None,
    )
    if observed is None:
        return None
    one, four = (node.points[i].pivot.price for i in (1, 4))
    sign = 1 if node.direction == "UP" else -1
    actual = sign * observed.observed
    if sign * (four - one) <= 0:
        relation = "终点触及或进入浪1"
    elif sign * (actual - one) <= 0:
        relation = "仅区间极值触及或进入浪1，终点未进入"
    else:
        relation = "终点与区间极值均未重叠"
    extreme = "最低" if sign > 0 else "最高"
    return (
        f"楔形重叠观察 · {relation} · 浪1界 {price_text(one)}"
        f" · 浪4终点 {price_text(four)} / 区间{extreme} {price_text(actual)}"
        f" · 原始栏 {observed.evidence_bar_ids[0]} · 不作硬性淘汰"
    )


def diagonal_unplaced_line(node: StructureNode) -> str | None:
    if (
        node.pattern_type == "DIAGONAL"
        and node.diagonal_role is None
        and node.diagonal_geometry is not None
        and "DIAGONAL_PARENT_UNVERIFIED" in node.reasons
        and any(rule.rule_id == "DIAGONAL_SHAPE" and rule.status == "PASS" for rule in node.rules)
    ):
        return "楔形父位未证 · 保留几何，不确认引导或终结角色"
    return None


def extension_evidence_lines(node: StructureNode) -> tuple[str, ...]:
    """Show alternative local counts without turning typicality into a rule."""
    if node.pattern_type != "IMPULSE" or not node.extension_brackets:
        return ()
    singles, pairs = [], []
    witnesses = {}
    for bracket in node.extension_brackets:
        group = "+".join(str(witness.leg_number) for witness in bracket.witnesses)
        (singles if len(bracket.witnesses) == 1 else pairs).append(group)
        witnesses.update((witness.leg_number, witness) for witness in bracket.witnesses)
    options = "延长分组备选"
    if singles:
        options += f" · 较常见的单腿 {'、'.join(singles)}"
    if pairs:
        options += f" · 可行的双腿 {'、'.join(pairs)}（较少见，不是违规）"
    return (
        options,
        *(
            f"浪 {witness.leg_number} 的内部五浪已证"
            f" · 相对同级其他作用腿的价格/栏数中位比"
            f" {witness.price_ratio:.3f} / {witness.bar_ratio:.3f}"
            f" · 内层证据可见 {witness.known_at.isoformat()}"
            for _, witness in sorted(witnesses.items())
        ),
    )


def impulse_detail_summary(result: AnalysisResult | None) -> str | None:
    if result is None or not result.impulse_details_eligible:
        return None
    return (
        f"保留合格榜外推动证据 {len(result.impulse_details)}/{result.impulse_details_eligible} 份"
        " · 仅供核对，不改变主备、权重或交易条件"
    )


def orthodox_excursion_lines(node: StructureNode) -> tuple[str, ...]:
    rows = []
    for leg, (left, right) in enumerate(zip(node.points, node.points[1:], strict=False), 1):
        rule = next(
            (r for r in node.rules if r.rule_id == f"SEGMENT_EXTREMA_{leg}" and r.evidence_bar_ids),
            None,
        )
        if rule is None or rule.observed is None or rule.known_at is None:
            continue
        label = next(
            (row.wave_label for row in node.child_links if row.leg_number == leg), str(leg)
        )
        proof = (
            "已由本腿内部子浪解释"
            if rule.status == "PASS" and rule.explanation_node_id
            else "内部子浪待证，不视为通过"
        )
        rows.append(
            f"浪 {label} 正统端点 {price_text(left.pivot.price)} → {price_text(right.pivot.price)}"
            f" · 包络外实测 {price_text(rule.observed)} · {proof}"
            f" · 原始栏 {'、'.join(rule.evidence_bar_ids)} · 可核 {rule.known_at.isoformat()}"
        )
    return tuple(rows)


def impulse_detail_sections(
    result: AnalysisResult | None,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if result is None:
        return ()
    sections = []
    for detail in result.impulse_details:
        tree = detail.structure
        nodes = {node.node_id: node for node in tree.nodes}
        root = nodes[tree.root_id]
        pivot_path = " → ".join(price_text(p.pivot.price) for p in root.points)
        direction = "上涨" if root.direction == "UP" else "下跌"
        title = f"补充数法 · 原合格序位 {detail.qualified_rank} · {direction}推动"
        lines = [
            f"正统点 {pivot_path} · 硬规则通过 · 可见 {detail.known_at.isoformat()}",
            *extension_evidence_lines(root),
            *orthodox_excursion_lines(root),
        ]
        for leg in root.child_links:
            child = nodes.get(leg.child_node_id)
            if child is not None and leg.relative_degree is not None and leg.status == "VERIFIED":
                lines.extend(
                    f"浪 {leg.wave_label} 内 · {row}" for row in extension_evidence_lines(child)
                )
        if detail.golden_sections:
            evidence = ClassicalGuidance(
                version="classical_guidance_v2", targets=detail.golden_sections
            )
            lines.extend(guideline_target_lines(evidence, golden_only=True))
        lines.extend(wave_multiple_lines(detail.ratio_multiples))
        sections.append((title, tuple(lines)))
    return tuple(sections)


def _short_fifth_witness(node: StructureNode) -> tuple[RuleResult, RuleResult, StructureLeg] | None:
    passed = {rule.rule_id: rule for rule in node.rules if rule.status == "PASS"}
    wick, proof = passed.get("TRUNCATION_RANGE"), passed.get(SHORT_FIFTH_PROOF)
    if (
        "W5_PROGRESS" not in passed
        or wick is None
        or wick.observed is None
        or not wick.evidence_bar_ids
        or wick.known_at is None
        or proof is None
        or proof.known_at is None
        or not proof.explanation_node_id
    ):
        return None
    fifth = next(
        (leg for leg in node.child_links if leg.wave_label == "5" and leg.status == "VERIFIED"),
        None,
    )
    if fifth is None or fifth.child_node_id != proof.explanation_node_id:
        return None
    return wick, proof, fifth


def _short_fifth_line(node: StructureNode, title: str, detail: str) -> str | None:
    if (witness := _short_fifth_witness(node)) is None:
        return None
    wick, proof, fifth_leg = witness
    if node.pattern_type == "DIAGONAL" and fifth_leg.allowed_templates != ("ZIGZAG_ABC",):
        return None
    third, fifth = (price_text(node.points[i].pivot.price) for i in (3, 5))
    extreme = "最高" if node.direction == "UP" else "最低"
    return (
        f"{title} · 浪5终点 {fifth} 未越过浪3终点 {third}"
        f" · {detail} · 区间{extreme} {price_text(wick.observed)}"
        f" · 原始栏 {wick.evidence_bar_ids[0]}"
        f" · 末腿证据可见 {max(wick.known_at, proof.known_at).isoformat()}"
    )


def diagonal_fifth_ending_line(node: StructureNode) -> str | None:
    """Explain an issued fifth-wave conclusion using its own proof and prices."""
    if (
        node.pattern_type != "DIAGONAL"
        or node.stage != "COMPLETE"
        or node.status != "VERIFIED"
        or not node.diagonal_role
        or len(node.points) != 6
        or node.fifth_ending is None
    ):
        return None
    passed = {rule.rule_id: rule for rule in node.rules if rule.status == "PASS"}
    if "W5_PROGRESS" not in passed:
        return None
    third, fifth = (price_text(node.points[i].pivot.price) for i in (3, 5))
    if node.fifth_ending == "PROGRESS":
        if any(rule.rule_id == SHORT_FIFTH_PROOF for rule in node.rules):
            return None
        return f"楔形第五浪正常推进 · 浪5终点 {fifth} 越过浪3终点 {third}"
    if not node.is_proved_ending_diagonal or node.diagonal_geometry != "CONTRACTING":
        return None
    return _short_fifth_line(node, "收缩终结楔形第五浪截短", "末腿锯齿已验证")


def fifth_ending_line(node: StructureNode) -> str | None:
    if node.pattern_type == "DIAGONAL":
        return diagonal_fifth_ending_line(node)
    # A completed motive with mandatory fifth-leg proof can still have other
    # optional branches pending. Report the local proof, not the whole tree.
    if (
        node.pattern_type == "IMPULSE"
        and node.variant == "TRUNCATED_FIFTH"
        and node.stage == "COMPLETE"
        and node.status != "REJECTED"
        and node.fifth_ending == "TRUNCATED"
        and len(node.points) == 6
        and all(rule.status == "PASS" for rule in node.rules)
    ):
        return _short_fifth_line(node, "普通推动第五浪截短", "末腿驱动细分已验证")
    return None


def compound_endpoint_lines(node: StructureNode) -> tuple[str, ...]:
    lines = []
    relations = {
        "INSIDE": "未触前一作用段起点",
        "TOUCH": "恰触前一作用段起点",
        "PAST": "越过前一作用段起点",
    }
    for row in node.compound_endpoints:
        if row.origin_relation is not None:
            text = f"{row.label} 回撤 {row.value:.2%} · {relations[row.origin_relation]}"
        elif row.value > 0:
            text = f"{row.label} 较前一作用段终点同向推进 {price_text(row.value)} 点"
        elif row.value < 0:
            text = f"{row.label} 未越前一作用段终点 · 相差 {price_text(-row.value)} 点"
        else:
            text = f"{row.label} 恰到前一作用段终点"
        lines.append(f"{text} · 仅为端点对照，不作淘汰 · 已可见 {row.known_at.isoformat()}")
    return tuple(lines)


def compound_stage_lines(result: AnalysisResult | None) -> tuple[str, ...]:
    if result is None or not result.compound_stages_eligible:
        return ()
    rows = result.compound_stage_details
    closures = {
        compound_prefix_key(row.root.points) for row in rows if row.root.pattern_type == "WXY"
    }
    lines = [
        f"保留 {len(rows)}/{result.compound_stages_eligible} 套阶段证据"
        " · 仅供核对，不改变主备、权重或交易条件"
    ]
    for row in rows:
        root = row.root
        stage = stage_text(root.stage)
        if root.stage == "COMPLETE" and not _compound_proven(root):
            stage = "轮廓已闭合"
        points = root.points if root.stage == "COMPLETE" else root.points[:-1]
        path = " → ".join(price_text(p.pivot.price) for p in points)
        pairing = (
            " · 同一正统前缀另有闭合 WXY"
            if root.stage == "X2_DEVELOPING" and compound_prefix_key(points) in closures
            else ""
        )
        lines.append(
            f"{structure_pattern_text(root, classical=True)} · {stage}"
            f" · 正统点 {path}{pairing} · {status_text(row.structure.status)}"
        )
        lines.extend(compound_endpoint_lines(root))
    return tuple(lines)


def flat_endpoint_line(node: StructureNode) -> str | None:
    if (flat := node.flat_endpoints) is None:
        return None
    band = "在" if flat.c_distance_ratio <= 0.25 else "超出"
    grammar = ""
    if node.variant == "RUNNING_FLAT" and any(
        r.rule_id == RUNNING_FLAT_PROOF and r.status == "PASS" for r in node.rules
    ):
        overshoot = (flat.b_retracement - 1) * 100
        grammar = f" · B 超出 A 起点 {overshoot:.6g}% · 顺势 3-3-5 已验证"
    return (
        f"平台端点量度 · B 回撤 A {flat.b_retracement * 100:.6g}%"
        f" · C 与 A 的终点偏离占 A 浪 {flat.c_distance_ratio * 100:.6g}%"
        f"（{band} 25% 普通平台参考带，不作淘汰）{grammar}"
        f" · 端点证据可见 {flat.known_at.isoformat()}"
    )


def zigzag_c_evidence_line(node: StructureNode) -> str | None:
    """Report the outer C/A comparison, independent of an impulse inside C."""
    if node.pattern_type != "ZIGZAG_ABC" or node.stage != "COMPLETE" or len(node.points) != 4:
        return None
    legs = {leg.wave_label: leg for leg in node.child_links if leg.status == "VERIFIED"}
    a, c = node.points[1], node.points[3]
    relation = f"C 终点 {price_text(c.pivot.price)}"
    comparison = f"A 终点 {price_text(a.pivot.price)}"
    if node.variant == "SHORT_C_ZIGZAG":
        proof = next(
            (
                rule
                for rule in node.rules
                if rule.rule_id == SHORT_C_PROOF and rule.status == "PASS"
            ),
            None,
        )
        if (
            not proof
            or proof.known_at is None
            or not proof.explanation_node_id
            or node.status != "VERIFIED"
            or set(legs) != {"A", "B", "C"}
            or legs["C"].child_node_id != proof.explanation_node_id
        ):
            return None
        return (
            f"锯齿短 C · {relation} 未越过 {comparison} · 5-3-5 已验证"
            f" · 原始栏 {a.bar_id} / {c.bar_id} · 证据可见 {proof.known_at.isoformat()}"
        )
    if "C" in legs and any(
        rule.rule_id == "C_PROGRESS" and rule.status == "PASS" for rule in node.rules
    ):
        # Progress is not a claim that any optional subdivision is complete.
        return f"锯齿 C 正常推进 · {relation} 越过 {comparison}"
    return None


def card_role(index: int) -> str:
    return "主选" if index == 0 else f"备选 {index}"


def condition_price_text(condition: LevelCondition) -> str:
    side = {"HIGH": "最高价", "LOW": "最低价", "CLOSE": "收盘价"}[condition.side]
    op = {"<": "低于", "<=": "不高于", ">": "高于", ">=": "不低于"}[condition.op]
    return f"{side}{op} {price_text(condition.price)}"


def condition_text(condition: LevelCondition, role: str | None = None) -> str:
    label = CONDITION.get(role or condition.kind, "触发条件")
    return f"{label} · {condition_price_text(condition)}（{condition.reason}）"


def mode_text(value: str) -> str:
    return {
        "LIVE": "实时运行",
        "FROZEN_DATA_REPLAY": "使用已保存行情回放",
        "POINT_IN_TIME_REPLAY": "按时点回放",
    }.get(value, "数据模式待查")


def feed_text(value: str) -> str:
    source, _, identity = value.rpartition("-")
    if source and len(identity) == 64 and all(ch in "0123456789abcdef" for ch in identity):
        label = {"coinbase": "Coinbase Exchange", "csv": "CSV"}.get(source, source)
        return f"{label} · {identity[:8]}"
    return {
        "sina": "新浪个股行情",
        "sina-index": "新浪指数行情",
        "eastmoney-index": "东方财富指数日线",
        "tencent-cn-index": "腾讯指数行情",
        "tushare-cn-index": "Tushare 指数行情",
        "yahoo-index": "Yahoo 指数行情",
        "massive-index": "Massive 指数行情",
        "sip": "Alpaca 合并行情（SIP）",
        "iex": "Alpaca IEX 行情",
        "synthetic": "合成演示行情",
    }.get(value, value or "未配置")


def brief_feed_text(brief: Brief) -> str:
    label = feed_text(brief.feed)
    if brief.us_equity_calendar:
        label += " · 美股 23 小时"
    if brief.us_native_index_calendar:
        label += " · 原生 VIX 发布时段"
    if brief.us_archive_profile:
        _, _, venue, regime = brief.us_archive_profile.split(":", 3)
        label += f" · {venue} 历史时段（{regime}）"
    if (audit := brief.daily_fallback) is not None:
        reason = (
            "新浪缺少当日日线" if audit.primary_status == "MISSING_SESSION" else "新浪取数暂时失败"
        )
        prefix = "备用源" if brief.mode == "LIVE" else "原快照采用备用源"
        label += f"（{prefix}，{reason}）"
    return label


_US_PHASE_NAMES = {
    "OVERNIGHT": "夜盘",
    "PRE_MARKET": "盘前",
    "REGULAR": "常规时段",
    "POST_MARKET": "盘后",
    "INDEX_GTH": "指数全球时段",
    "INDEX_RTH": "指数常规时段",
    "SESSION": "全时段日线",
    "WEEK": "全时段周线",
    "VENUE": "档案交易窗口",
}


def us_scoped_phase_text(brief: Brief) -> str | None:
    profile = brief.us_equity_calendar or brief.us_native_index_calendar
    if profile is None:
        return None
    from elliottwaver.data.calendar import load_calendar, session_date_at
    from elliottwaver.data.scoped_forecast_calendar import forecast_instrument, signal_phase
    from elliottwaver.errors import DataError

    clock = "阶段未核"
    try:
        instrument = forecast_instrument(brief.symbol, profile)
        day = session_date_at(instrument, brief.as_of)
        calendar = load_calendar(instrument, day, day)
        if day not in calendar.unverified_sessions and day <= calendar.verified_through:
            session = calendar.session_at(brief.as_of)
            clock = (
                _US_PHASE_NAMES.get(signal_phase(session, brief.as_of), "阶段未核")
                if session is not None
                else "非交易阶段"
            )
    except (DataError, ValueError):
        pass
    line = f"交易阶段 · 决策时点 {clock}"
    if brief.forecast_market is not None and brief.forecast_market.signal_phase:
        line += f" · 信号栏 {_US_PHASE_NAMES[brief.forecast_market.signal_phase]}"
    return line


def us_coverage_text(brief: Brief, *, details: bool = False) -> tuple[str, ...]:
    if not brief.us_coverage:
        return ()
    coverage = brief.us_coverage[0]
    priced = sum(p.priced for p in coverage.phases)
    empty = sum(p.no_eligible_price for p in coverage.phases)
    halted = sum(p.halted for p in coverage.phases)
    unknown = sum(p.unknown for p in coverage.phases)
    not_due = sum(p.not_due for p in coverage.phases)
    totals = (
        f"有价 {priced} · 无合格价 {empty} · 停牌 {halted} · 未知 {unknown} · 未到供应 {not_due}"
    )
    rows = [f"{timeframe_text(coverage.timeframe)}覆盖 · {totals}"]
    if not details:
        return tuple(rows)
    if coverage.last_price_end_at:
        rows.append(f"最后有价栏结束 · {market_time_text(coverage.last_price_end_at, brief)}")
    if coverage.latest_evidence_at:
        kind = "已收齐证据" if coverage.clock == "RECORDED_RECEIPTS" else "证据名义可用"
        rows.append(f"最新{kind} · {market_time_text(coverage.latest_evidence_at, brief)}")
    if coverage.contiguous_start_at and coverage.contiguous_end_at:
        rows.append(
            "最近连续可核片段 · "
            f"{market_time_text(coverage.contiguous_start_at, brief)} 至 "
            f"{market_time_text(coverage.contiguous_end_at, brief)}"
        )
    rows.extend(
        f"{_US_PHASE_NAMES.get(p.phase, p.phase)} · {p.slots} 格 · 有价 {p.priced} · "
        f"无合格价 {p.no_eligible_price} · 停牌 {p.halted} · 未知 {p.unknown} · 未到供应 {p.not_due}"
        for p in coverage.phases
    )
    return tuple(rows)


def us_index_desk_text(brief: Brief, *, details: bool = False) -> tuple[str, ...]:
    if (desk := brief.us_index_desk) is None:
        return ()
    quote = desk.native
    statuses = {
        "REGULAR_FEED_ONLY": "当前来源仅核对常规时段，不推断夜间原生发布",
        "WINDOW_UNVERIFIED": "当前日期或窗口的原生发布时间未证",
        "OUTSIDE_PUBLICATION_WINDOW": "当前在已核原生发布窗口外，暂不检查新点位",
        "OPEN_SLOT_NOT_DUE": "已进入原生发布窗口，当前周期尚未到可用时间",
        "EXPECTED_PRICE_MISSING": "原生窗口应有一栏但缺少可用证据",
        "PUBLISHED": "已核当前周期的原生行情",
    }
    quality = {
        "BAR_OHLC": "完整 OHLC",
        "CLOSE_ONLY": "仅收盘，不能核对影线",
        "BOUNDARY_POINT": "原生发布边界点，不代替栏内区间",
        "RANGE_UNVERIFIED": "高低区间未核",
    }
    lines = [
        f"{quote.symbol} 原生点位 · {price_text(quote.value)} 点 · "
        f"{market_time_text(quote.market_at, quote.symbol)} · {quote.feed} · {quality[quote.evidence]}",
        statuses[desk.native_publication],
    ]
    if desk.next_native_at is not None:
        lines.append(f"下一同系列栏预计可核 · {market_time_text(desk.next_native_at, brief)}")
    if desk.next_native_condition is not None:
        lines.append(f"原生下一条件 · {condition_price_text(desk.next_native_condition)}")
    else:
        lines.append("原生下一条件 · 暂无可核价位，不用工具价格补证")
    if desk.tool is not None:
        tool = desk.tool
        role = "波动率期货 ETF" if desk.tool_role == "VOLATILITY_FUTURES" else "ETF"
        lines.append(
            f"独立夜盘参考 · {tool.symbol}（{role}） · {price_text(tool.value)} 美元 · "
            f"{market_time_text(tool.market_at, tool.symbol)} · {tool.feed} · "
            + (
                direction_text(tool.direction)
                if tool.direction in {"UP", "DOWN"}
                else f"方向待证（{status_text(tool.wave_state)}）"
            )
            + f" · 不替代 {quote.symbol} 点位"
        )
    elif desk.tool_symbol:
        lines.append(
            f"独立夜盘参考 · {desk.tool_symbol} · 暂无本截止可见证据 · 不替代 {quote.symbol} 点位"
        )
    if details:
        for row in (desk.native, desk.tool):
            if row is not None:
                lines.append(
                    f"来源见证 · {row.symbol} · 系列 {row.series_id} · {row.scope} · "
                    f"观察 {row.observation_id} · 快照 {row.snapshot_id}"
                    + (f" · 独立历史简报 {row.archived_brief}" if row.archived_brief else "")
                )
    return tuple(lines)


def us_equity_desk_text(brief: Brief, *, details: bool = False) -> tuple[str, ...]:
    if (desk := brief.us_equity_desk) is None:
        return ()
    labels = {
        "NATIVE_DAILY": "供应商原生日收盘",
        "NATIVE_WEEKLY": "常规周末价",
        "REGULAR_INTERVAL": "常规栏收盘",
        "EXCHANGE_LAST_TRADE": "全时段最后合格成交价",
    }
    reasons = {
        "NO_INDEPENDENT_SNAPSHOT": "没有独立的同标的行情档",
        "FEWER_THAN_60_CLOSED_BARS": "不足 60 根已闭合栏",
        "NO_COMPLETE_BACKGROUND_BARS": "没有可核的完整背景栏",
        "PRICE_NOT_VISIBLE_AT_CUTOFF": "截止时点尚不可见",
        "REFERENCE_SECURITY_OR_SESSION_MISMATCH": "参考档的证券或时段不匹配",
        "ARCHIVE_SIGNAL_WITNESS_MISMATCH": "报告信号原栏未能在原件复核",
    }
    rows = ["常规盘与全时段分别数浪。方向可并列，不能互作父子浪或触发依据。"]
    for period in desk.periods:
        scope = "常规" if period.scope == "REGULAR" else "全时段"
        line = f"{scope}{timeframe_text(period.timeframe)} · {period.count} 根 · "
        state = {"UNAVAILABLE": "不可用", "NOT_REQUESTED": "未选择"}.get(period.state)
        line += state if state else status_text(period.state)
        if period.direction:
            line += f" · {direction_text(period.direction)}"
        if period.price is not None:
            line += (
                f" · {labels[period.price_definition]} {price_text(period.price)} · "
                f"截至 {market_time_text(period.last_bar_end_at, brief)} · {feed_text(period.feed)}"
            )
        if period.reason == "VERIFIED_ARCHIVE":
            line += " · 引用原报告"
        elif period.reason and period.reason != "SEPARATE_SERIES_ANALYSIS":
            line += f" · {reasons.get(period.reason, period.reason)}"
        rows.append(line)
        if details and period.last_raw_bar_id:
            evidence = (
                f"{scope}{timeframe_text(period.timeframe)}依据 · 原栏 {period.last_raw_bar_id} · "
                f"可用 {market_time_text(period.last_bar_available_at, brief)} · "
                f"{adjustment_text(period.adjustment)} · 原快照 {period.source_snapshot_id}"
            )
            if period.analysis_start_at:
                evidence += f" · 分析窗自 {market_time_text(period.analysis_start_at, brief)}"
            if period.report_digest:
                evidence += f" · 报告 {period.report_digest}"
            rows.append(evidence)
    overnight = desk.overnight
    if overnight.state != "NOT_APPLICABLE":
        change = {
            "SAME_PRIMARY": "主选未换",
            "PRIMARY_ALTERNATE_SWAP": "主备互换",
            "CHANGED_PRIMARY": "主选已换",
            "UNRESOLVED": "尚不能判断主备变化",
        }[overnight.count_change]
        why = {
            "NO_PREFROZEN_SAME_SERIES_DECISION": "没有夜盘开场前可核的同口径判断",
            "PRIOR_CLOCK_OR_POLICY_MISMATCH": "前次判断的时钟、周期或搜索政策不相同",
            "PRIOR_SOURCE_UNVERIFIABLE": "不能读回前次原档",
            "PRICE_BASIS_OR_PAST_RANGES_CHANGED": "旧栏或价格基准未通过复核",
            "PREEXISTING_BAR_REVISED": "夜盘前行情有修订",
            "OTHER_PHASE_BARS": "其间还有非夜盘新增栏，不能只归因于夜盘",
            "WINDOW_OR_ANCHOR_CHANGED": "分析窗或锚点已变，不能只归因于夜盘",
            "OVERNIGHT_EVIDENCE_GAP": "夜盘栏有缺证，不能确定首次先后",
            "CURRENT_COUNT_UNRESOLVED": "当前数浪或搜索尚不能定案",
            "NEW_BARS_IN_OVERNIGHT_ONLY": "新增证据只在夜盘",
        }.get(overnight.reason, overnight.reason)
        rows.append(f"夜盘改变 · {change} · {why}")
        for hit in overnight.witnesses:
            kind = {"INVALIDATION": "失效", "CONFIRMATION": "推进", "STAGE_EXIT": "阶段退出"}[
                hit.condition
            ]
            side = {"HIGH": "高点", "LOW": "低点", "CLOSE": "收盘"}[hit.side]
            rows.append(
                f"夜盘见证 · {kind} {side} {hit.operator} {price_text(hit.level)} · "
                f"见 {price_text(hit.value)} · {market_time_text(hit.available_at, brief)}"
                + (" · 缺证后首次见到，先后未定" if hit.after_gap else "")
                + (f" · 原栏 {hit.raw_bar_id}" if details else "")
            )
    return tuple(rows)


def equity_intraday_watch_text(brief: Brief, *, details: bool = False) -> tuple[str, ...]:
    watch = brief.equity_intraday_watch
    if watch is None:
        return ()
    tracking = tuple(
        f"独立预案跟踪 · {'下行' if read.direction == 'DOWN' else '上行'} · "
        f"{'短线' if read.horizon == 'SHORT' else '波段'} · "
        f"{EQUITY_PLAN_STATE_TEXT.get(read.status, CONTEXT_STATUS_TEXT.get(read.status, read.status))}"
        + (f" · 原发行 {read.origin_brief_digest}" if details else "")
        for read in brief.equity_independent_tracks
    )
    parent = "已有日线父预案，另列本周期观察" if watch.daily_parent_present else "不依赖日线父预案"
    if watch.terms is None:
        why = {
            "NO_USABLE_INTRADAY_COUNT": "没有证据齐备的盘中数法",
            "NO_VERIFIED_INTRADAY_PIVOT": "没有可核的已确认拐点",
            "INTRADAY_WINDOW_UNVERIFIED": "无法冻结后续五个已核交易槽",
        }.get(watch.reason, watch.reason)
        return (f"盘中独立观察 · {parent} · {why}", *tracking)
    terms = watch.terms
    frame = timeframe_text(terms.background_timeframe)
    background = (
        f"{frame}背景已读" if watch.background_status == "AVAILABLE" else f"{frame}背景不足"
    )
    rows = [
        f"盘中独立观察 · {parent} · {direction_text(terms.direction)} · {background} · "
        f"仅观察，不代表已触发或成交 · 5 栏至 {market_time_text(terms.periods[-1].end_at, brief)}"
    ]
    kinds = {"INVALIDATION": "失效", "CONFIRMATION": "推进", "STAGE_EXIT": "阶段退出"}
    rows.extend(
        f"{kinds[condition.kind]} · {condition_price_text(condition)}"
        for condition in terms.conditions
    )
    if terms.targets:
        target = terms.targets[0]
        rows.append(f"条件目标 · {price_text(target.low)}–{price_text(target.high)}")
    if details:
        rows.append(
            f"观察 {terms.watch_id} · 确认原栏 {terms.confirmation.confirmation_bar_id} · 信号原栏 {terms.source_raw_bar_id}"
        )
    if watch.plans:
        for plan in watch.plans:
            below = plan.direction == "DOWN"
            chase = plan.min_entry_index_price if below else plan.max_entry_index_price
            rows.append(
                f"正式独立{'下行' if below else '上行'}预案 · 持有 {plan.holding_sessions} 日 · "
                f"{condition_price_text(plan.trigger)} · {'追价下限' if below else '追价上限'} "
                f"{price_text(chase)} · 只核销价格路径，不推定委托或成交"
            )
    elif watch.formal_reason:
        formal = {
            "UNVERIFIED_INTRADAY_STRUCTURE": "盘中结构未完成验证",
            "DIRECTION_NOT_ENABLED": "未启用当前方向的正式预案",
            "ADVANCE_BOUNDARY_MISSING": "没有可冻结的推进条件",
            "INVALIDATION_BOUNDARY_MISSING": "没有可冻结的失效条件",
            "PREVIOUS_FORMAL_TERMS_PRESERVED": "保留原已发行条件，不重置时钟",
        }.get(
            watch.formal_reason, CONTEXT_STATUS_TEXT.get(watch.formal_reason, watch.formal_reason)
        )
        rows.append(f"独立正式预案 · {formal}")
    return (*rows, *tracking)


def adjustment_text(value: str) -> str:
    return {
        "basis_date_qfq": "以前复权价格分析",
        "provider_all": "按供应商口径复权",
        "provider_raw": "未复权",
        "unadjusted": "未复权",
        "none": "未复权",
        "synthetic_no_actions": "演示数据无复权调整",
    }.get(value, value)


def _market_zone(symbol: str | Brief | Instrument) -> ZoneInfo:
    if isinstance(symbol, Instrument):
        return ZoneInfo(symbol.timezone)
    if isinstance(symbol, Brief):
        if symbol.continuous_instrument_id is not None:
            return ZoneInfo("UTC")
        symbol = symbol.symbol
    if symbol.endswith((".SH", ".SZ", ".BJ")):
        return ZoneInfo("Asia/Shanghai")
    return ZoneInfo("America/New_York")


def market_time_text(value: datetime, symbol: str | Brief | Instrument) -> str:
    return value.astimezone(_market_zone(symbol)).strftime("%Y-%m-%d %H:%M %Z")


def retracement_lines(evidence: ClassicalGuidance | None) -> tuple[str, ...]:
    if evidence is None:
        return ()
    lines = []
    for row in evidence.retracements:
        if row.role == "EXTENDED_FIFTH_WAVE2":
            lines.append(
                f"延长第五浪内部浪 2 低位 {price_text(row.low.price)}"
                " · 后续若仅结束 A，不能认定整段调整结束"
            )
            continue
        owner = "浪 3 内的较小浪 4" if row.role == "WAVE4_OF_WAVE3" else "已完成推动内的较小浪 4"
        lines.append(
            f"{owner} · 参考区 {price_text(row.low.price)}–{price_text(row.high.price)}"
            f" · 正统终点 {price_text(row.right.price)} · 越出不自动失效"
        )
    return tuple(lines)


def alternation_lines(evidence: ClassicalGuidance | None) -> tuple[str, ...]:
    if evidence is None:
        return ()
    lines = []
    for row in evidence.observations:
        if row.method in {"shape_alternation", "correction_ab_shape", "correction_c_role"}:
            lines.append(row.detail)
        elif row.method in {"reaction_depth_2", "reaction_depth_4"} and row.value is not None:
            lines.append(f"{row.detail} {row.value:.2%}")
        elif row.method == "reaction_duration" and row.numerator is not None and row.denominator:
            lines.append(f"{row.detail} {row.numerator:g}/{row.denominator:g}")
        elif (
            row.method in {"reaction_new_extreme_2", "reaction_new_extreme_4"}
            and row.value is not None
        ):
            lines.append(f"{row.detail}（有向差 {price_text(row.value)} 点）")
    return tuple(lines)


def correction_ratio_lines(evidence: ClassicalGuidance | None) -> tuple[str, ...]:
    if evidence is None:
        return ()
    lines = []
    for row in evidence.observations:
        if (
            row.clause != "G16"
            or row.value is None
            or row.method
            not in {
                "b_retraces_a",
                "leading_wave2_zigzag",
                "diagonal_retracement_2",
                "diagonal_retracement_4",
            }
        ):
            continue
        line = f"{row.detail} · 实际回撤 {row.value:.2%}"
        if row.expected_band is not None:
            low, high = row.expected_band
            if low == high:
                line += f" · 参考 {low:.1%}"
            else:
                line += f" · 常见带 {low:.0%}–{high:.0%}"
            line += " · 不作为硬规则"
        lines.append(line)
    return tuple(lines)


def appearance_lines(evidence: ClassicalGuidance | None, bonus: float = 0) -> tuple[str, ...]:
    if evidence is None:
        return ()
    rows = {r.method: r for r in evidence.observations if r.clause == "G14"}
    lines = []
    for method, row in rows.items():
        if not method.endswith("_price") or row.numerator is None or row.denominator is None:
            continue
        timing = rows.get(method.removesuffix("_price") + "_time")
        span = (
            f"交易栏 {timing.denominator:g} / {timing.numerator:g}"
            if timing and timing.denominator is not None and timing.numerator is not None
            else "有缺栏或证据不足，耗时不可比"
        )
        lines.append(f"{row.detail} · 价幅 {row.denominator:g} / {row.numerator:g} 点 · {span}")
    if (manual := rows.get("degree_appearance")) is not None:
        lines.append(manual.detail)
    if bonus:
        lines.append(f"外观排序加分 +{bonus:.2f}，不改变质量分或硬规则")
    return tuple(lines)


def wave_multiple_lines(rows: tuple[WaveMultiple, ...]) -> tuple[str, ...]:
    names = {
        "wave3_vs_wave1": "推动浪 3 / 1",
        "wave5_vs_wave1": "推动浪 5 / 1",
        "wave5_vs_wave3": "推动浪 5 / 3",
        "wave4_vs_wave2_net": "推动浪 4 / 2 净幅度",
        "net_3_to_5_vs_extended_1": "浪 3–5 净程 / 延长浪 1",
        "extended_5_vs_net_0_to_3": "延长浪 5 / 浪 0–3 净程",
        "ordinary_5_vs_net_0_to_3": "非延长浪 5 假设 / 浪 0–3 净程",
        "zigzag_c_vs_a": "锯齿 C / A",
        "flat_b_vs_a": "平台 B / A",
        "expanded_flat_c_vs_a": "扩散平台 C / A",
        "regular_flat_c_vs_a": "普通平台 C / A",
        "running_flat_c_vs_a": "顺势平台 C / A",
        "unclassified_flat_c_vs_a": "平台未分亚型 C / A",
        "triangle_c_vs_a": "三角形 C / A",
        "triangle_d_vs_b": "三角形 D / B",
        "triangle_e_vs_c": "三角形 E / C",
        "zigzag_y_vs_w": "多重锯齿 Y / W",
        "zigzag_z_vs_y": "多重锯齿 Z / Y",
        "three_y_vs_w": "横向组合 Y / W",
        "three_z_vs_y": "横向组合 Z / Y",
    }
    groups = {key: i for i, key in enumerate(dict.fromkeys(r.source_group for r in rows), 1)}
    result = []
    for row in rows:
        refs = " / ".join(f"{r:g}" for r in row.references) if row.references else "不套用等长"
        axis = "点数" if row.axis == "POINTS" else "各段起价百分比"
        a, b, c, d = (price_text(p.price) for p in (*row.base, *row.compared))
        result.append(
            f"{names.get(row.method, row.method)} · {axis}实测 {row.ratio:.3f}"
            f" · 基准 {a}→{b}，对照 {c}→{d} · 参考 {refs} · 丈量组 {groups[row.source_group]}"
        )
    return tuple(result)


def guideline_target_lines(
    evidence: ClassicalGuidance | None,
    *,
    limit: int | None = None,
    golden_only: bool = False,
) -> tuple[str, ...]:
    if evidence is None:
        return ()
    targets = tuple(row for row in evidence.targets if row.clause != "G10")
    groups = {key: i for i, key in enumerate(dict.fromkeys(r.group for r in targets), 1)}
    lines = []
    shown = targets
    if golden_only:
        shown = tuple(row for row in targets if row.golden_section is not None)
    elif limit is not None:
        shown = tuple(row for row in targets if row.golden_section is None)
    for row in shown[:limit]:
        axis = "点数" if row.axis == "POINTS" else "百分比"
        if (golden := row.golden_section) is not None:
            basis = {
                "ORDINARY_FIFTH": "假设浪 1、5 未延长",
                "EXTENDED_FIRST": "浪 1 延长备选",
                "EXTENDED_FIFTH": "浪 5 延长备选",
            }[golden.basis]
            divider = {
                "WAVE2_END": "浪 2 终点",
                "WAVE4_START": "浪 4 起点",
                "WAVE4_END": "浪 4 终点",
                "WAVE4_EXTREME": "浪 4 逆向极值",
            }[golden.divider_role]
            phase = (
                f"完成后对照，已确认端点 {price_text(golden.observed_end.price)}"
                if golden.observed_end
                else "形成中条件参考"
            )
            lines.append(
                f"黄金分段 · {basis} · {divider} {price_text(row.anchor.price)} · 后段 {row.ratio:.1%}"
                f" · 点数口径 {price_text(row.price)} · 来源组 {groups[row.group]} · {phase}"
            )
            continue
        base = f"条件参考 · {row.clause} · {axis}口径 {price_text(row.price)}"
        if row.reference_anchors:
            refs = " → ".join(price_text(ref.price) for ref in row.reference_anchors)
            base += (
                f" · 起算 {price_text(row.anchor.price)} · 参考 {refs} · 比率 {row.ratio:g}"
                f" · 来源组 {groups[row.group]}"
            )
        lines.append(f"{base}（{row.condition}）")
    if limit is None and not golden_only:
        if any(
            row.clause == "G04" and row.method == "independent_target_groups"
            for row in evidence.observations
        ):
            lines.append(f"本数法 {len(groups)} 组丈量来源，同组不重复计数，不代表概率")
        measured = {r.method: r for r in evidence.observations if r.clause == "G03"}
        for a, b in ((1, 3), (1, 5), (3, 5)):
            key = f"wave{b}_vs_wave{a}"
            length = measured.get(key)
            if length is None or None in (length.value, length.numerator, length.denominator):
                continue
            text = (
                f"浪{b} / 浪{a} · 价幅 {price_text(length.numerator)}/{price_text(length.denominator)}"
                f"（{length.value:.3g}）"
            )
            if (duration := measured.get(f"{key}_duration")) and None not in (
                duration.value,
                duration.numerator,
                duration.denominator,
            ):
                text += (
                    f" · 耗时 {duration.numerator:g}/{duration.denominator:g} 交易栏"
                    f"（{duration.value:.3g}）"
                )
            lines.append(text)
    return tuple(lines)


def wave_timing_lines(
    evidence: ClassicalGuidance | None, symbol: str | Brief | Instrument
) -> tuple[str, ...]:
    if evidence is None:
        return ()
    zone = _market_zone(symbol)
    lines = []
    if evidence.time_windows:
        offsets = "、".join(str(item.remaining_bars) for item in evidence.time_windows)
        lines.append(f"时间观察 · 从最新已完成栏起还剩 {offsets} 栏")
    if evidence.session_windows:
        dates = "、".join(
            f"{item.target_session}（+{item.elapsed_sessions}）"
            for item in evidence.session_windows
        )
        lines.append(f"时间观察 · 交易会话 {dates}")
    if evidence.calendar_windows:
        dates = "、".join(
            f"{item.target_day}（+{item.elapsed_days}）" for item in evidence.calendar_windows
        )
        lines.append(f"时间观察 · 日历天 {dates}，不等同交易会话")
    controls = {"TRADING_BARS": "交易栏", "TRADING_SESSIONS": "会话", "CALENDAR_DAYS": "日历天"}
    for row in evidence.duration_ratios:
        left, right = row.reference, row.compared
        known = row.known_at.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")
        lines.append(
            f"耗时对照 · {'–'.join(right.labels)} / {'–'.join(left.labels)}"
            f" · {right.count}/{left.count} {controls[row.axis]}（{row.ratio:.3g}）"
            f" · 价幅 {price_text(right.price_span)} / {price_text(left.price_span)}"
            f" · 可核 {known}"
        )
    for apex in evidence.triangle_apices:
        axis = "线性" if apex.price_axis == "LINEAR" else "半对数"
        known = apex.known_at.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")
        lines.append(
            f"三角形轨交点 · {axis} · 约 {apex.bar_index - apex.observed_through_bar:.2f} 栏后"
            f" · 几何参考价 {price_text(apex.price)} · 可核 {known}"
            " · 仅在双轨延续且有价格证据时观察，不判反转"
        )
    return tuple(lines)


_LEG_READING = {
    "IMPULSE": {"1": "启动", "2": "回撤", "3": "主推进", "4": "调整", "5": "末推进"},
    "DIAGONAL": {
        "1": "楔形起段",
        "2": "楔形回摆",
        "3": "楔形推进",
        "4": "楔形回摆",
        "5": "楔形末段",
    },
    "ZIGZAG_ABC": {"A": "锯齿起段", "B": "逆向回抽", "C": "锯齿末段"},
    "FLAT": {"A": "平台起段", "B": "回探起点区域", "C": "平台末段"},
    "TRIANGLE": {"A": "初摆", "B": "反摆", "C": "同向摆动", "D": "反摆", "E": "末摆"},
    "WXY": {"W": "首组件", "X": "连接", "Y": "末组件"},
    "WXYXZ": {"W": "首组件", "X1": "第一连接", "Y": "中间组件", "X2": "第二连接", "Z": "末组件"},
}
_CHARACTER_UNAVAILABLE = {
    "SHORT_WINDOW": "不足三根完整栏",
    "GAP": "区间缺栏",
    "NONCOMPARABLE": "来源、量单位或实际交易时长不可比",
    "NO_VOLUME": "没有可核对的同源有效成交量",
}


def wave_character_lines(
    evidence: ClassicalGuidance | None, symbol: str | Brief | Instrument
) -> tuple[str, ...]:
    if evidence is None:
        return ()
    lines = []
    if evidence.leg_character:
        pieces = [
            f"{leg.label} 浪"
            + (f"（{_LEG_READING[leg.pattern][leg.label]}）" if leg.pattern else "")
            + f" {leg.return_pct:+.2f}%/{leg.bars} 栏"
            + ("，DIF 暂不可比" if leg.dif_pct is None else f"，DIF/收盘 {leg.dif_pct:+.2f}%")
            for leg in evidence.leg_character
        ]
        lines.append("浪位观察 · " + "；".join(pieces))
        for leg in evidence.leg_character:
            if (volume := leg.native_volume) is None:
                continue
            sample = volume.sample
            if sample is None:
                lines.append(
                    f"{leg.label} 浪中段原生量不可用 · {_CHARACTER_UNAVAILABLE[volume.status]}"
                )
            else:
                lines.append(
                    f"{leg.label} 浪中段原生量 · 三栏中位数 {sample.value:,.3g}"
                    f" · {volume.feed}/{volume.unit} · {sample.trading_minutes} 分钟"
                    f" · 可核 {market_time_text(volume.known_at, symbol)}"
                )
    for row in evidence.character_comparisons:
        if row.clause == "G15":
            title = "浪 3 中段与浪 1 启动"
        else:
            title = "浪 3/1 中段量能" if row.method == "NATIVE_VOLUME_3_VS_1" else "浪 5/3 末段量能"
        if row.status != "OBSERVED":
            reason = _CHARACTER_UNAVAILABLE[row.status]
            lines.append(f"{title}不可用 · {reason}")
            continue
        a, b = row.reference, row.compared
        known = market_time_text(row.known_at, symbol)
        if row.clause == "G15":
            comparison = (
                "浪 3 中段更快"
                if row.difference > 0
                else "浪 1 启动更快"
                if row.difference < 0
                else "两窗同速"
            )
            lines.append(
                f"{title} · {comparison} · {b.value:+.2f}%/栏对 {a.value:+.2f}%/栏 · 可核 {known}"
            )
        else:
            degree = {
                "UNKNOWN": "绝对浪级未证",
                "BELOW_PRIMARY": "低于 Primary",
                "PRIMARY_OR_HIGHER": "Primary 或以上",
            }[row.degree_band]
            lines.append(
                f"{title} · {row.ratio:.3g} 倍 · {row.feed}/{row.unit}"
                f" · 每窗 {a.trading_minutes} 分钟 · {degree} · 可核 {known}"
            )
    if (divergence := evidence.momentum_divergence) is not None:
        reading = (
            "价格续创、同向动量减弱"
            if divergence.price_progress and divergence.momentum_weakened
            else "未见价格续创而动量减弱的组合"
        )
        lines.append(f"浪 5 对浪 3 动量 · {reading} · 不作反转确认")
    if any(item.clause == "G12" and item.status == "MANUAL" for item in evidence.observations):
        lines.append("广度与情绪 · 不从指数价格代填，需另有可核来源")
    return tuple(lines)


def classical_channel_lines(
    evidence: ClassicalGuidance | None, symbol: str | Brief | Instrument
) -> tuple[str, ...]:
    if evidence is None or evidence.version != "classical_guidance_v2":
        return ()
    roles = {"REDRAW_UPPER": "推动浪平行轨", "ENDING_DIAGONAL": "终结楔形 1–3 轨"}
    statuses = {
        "APPROACH": "接近",
        "INTRABAR_AMBIGUOUS": "影线越轨，栏内先后不明",
        "CLOSE_OUTSIDE": "收盘越轨",
        "REENTRY_CLOSE": "收盘收回，待确认",
        "REENTRY_CONFIRMED": "后续收盘确认回归",
    }
    channels = {channel.channel_id: channel for channel in evidence.channels}
    zone = _market_zone(symbol)
    lines = []
    for item in evidence.channel_events:
        channel = channels[item.channel_id]
        axis = "半对数" if channel.axis == "LOG" else "线性"
        known = item.known_at.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")
        end = (
            f" · K 线结束 {market_time_text(item.bar_end_at, symbol)}"
            if item.bar_end_at is not None and item.bar_end_at != item.known_at
            else ""
        )
        lines.append(
            f"越轨观察 · {roles[channel.role]} · {axis} · {statuses[item.kind]}"
            f" · 收盘 {price_text(item.bar_close)} / 轨 {price_text(item.rail_price)}"
            f" · 可核 {known}{end}"
        )
    return tuple(lines)


def triangle_thrust_lines(
    evidence: ClassicalGuidance | None, symbol: str | Brief | Instrument
) -> tuple[str, ...]:
    thrust = evidence.triangle_thrust if evidence is not None else None
    if thrust is None:
        return ()
    status = {
        "WAITING_BREAKOUT": "等待收盘突破 B–D 轨",
        "RAIL_UNAVAILABLE": "当前 B–D 轨不能提供有效推进门槛",
        "ACTIVE": "已突破，短推参考尚未触及",
        "REFERENCE_TOUCHED": "短推参考已触及，不据此判断反转",
        "EXTENSION_POSSIBLE": "收盘越过短推参考，仍可能延长",
        "STAGE_EXIT": "越过 E 端点，短推观察结束",
        "AMBIGUOUS": "同一 K 线触及短推参考与阶段退出，先后不明",
        "INCOMPLETE": "行情缺口或迟收，无法继续核对",
        "EXPIRED": "短推观察期已结束",
    }[thrust.state]
    lines = [
        f"浪4三角形短推 · {status} · 参考 {price_text(thrust.reference_price)}"
        f" · E 端点 {price_text(thrust.anchor.price)}"
    ]
    if thrust.missing_from is not None:
        lines.append(f"短推缺证起点 · {market_time_text(thrust.missing_from, symbol)}")
    roles = {
        "BREAKOUT": "收盘突破 B–D 轨",
        "REFERENCE_TOUCH": "触及短推参考",
        "EXTENSION_CLOSE": "收盘越过短推参考",
        "E_EXIT": "越过 E 端点",
    }
    zone = _market_zone(symbol)
    for event in thrust.events:
        known = event.known_at.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S %Z")
        traded = (
            f" · K 线结束 {market_time_text(event.bar_end_at, symbol)}"
            if event.bar_end_at != event.known_at
            else ""
        )
        lines.append(
            f"{roles[event.kind]} · {price_text(event.observed_price)}"
            f" / {price_text(event.threshold)} · 可核 {known}{traded}"
        )
    return tuple(lines)


def zigzag_ambiguity_lines(result: AnalysisResult | None) -> tuple[str, ...]:
    if result is None or not (rows := result.diagnostics.zigzag_ambiguities):
        return ()
    lines = ["仅凭这些 K 线不能判定先后或起始方向，未据此确认转折。"]
    for row in rows[-6:]:
        session = market_time_text(row.bar_end_at, result.instrument)
        lines.append(f"{session} · 原始栏 {row.bar_id} · 可见 {row.known_at.isoformat()}")
        for conflict in row.conflicts:
            description = (
                "收盘同时满足两个起始方向"
                if conflict.kind == "INITIAL_BOTH_DIRECTIONS"
                else "延伸与反转均触线，开盘未确定先后"
            )
            lines.append(
                f"尺度 {conflict.scale:g} · {description} · "
                f"向上门槛 {price_text(conflict.up_gate)} · 向下门槛 {price_text(conflict.down_gate)}"
            )
    if len(rows) > 6:
        lines.append(f"另有 {len(rows) - 6} 根，完整记录见分析 JSON。")
    return tuple(lines)


def anchor_text(anchor: BriefAnchor) -> str:
    background = (
        timeframe_text(anchor.background_timeframe) if anchor.background_timeframe else "背景行情"
    )
    origin = {
        "EXPLICIT": "手动指定的起点",
        "FALLBACK": "从可用历史中选取起点",
        "MACRO_HIGH": f"从{background}高点选取",
        "MACRO_LOW": f"从{background}低点选取",
    }[anchor.origin]
    when = anchor.at.isoformat() if anchor.at else str(anchor.date)
    confirmed = f" · {anchor.confirmed_at.isoformat()} 确认" if anchor.confirmed_at else ""
    return f"{when} · {origin}{confirmed}"


def horizon_text(horizon: int, unit: str) -> str:
    if unit == "BARS":
        return f"{horizon} 根主周期 K 线"
    return f"{horizon} 个{'完整交易周' if unit == 'WEEKS' else '交易日'}"


def outlook_heading(brief: Brief) -> str | None:
    outlook = brief.outlook
    if outlook is None:
        return None
    if outlook.status == "AVAILABLE" and outlook.periods:
        if outlook.horizon_unit == "BARS":
            first = market_time_text(outlook.periods[0].start_at, brief)
            last = market_time_text(outlook.periods[-1].end_at, brief)
            return (
                f"短期观察 · 后续 {horizon_text(outlook.horizon, outlook.horizon_unit)}"
                f" · {first} 至 {last}"
            )
        return (
            f"短期观察 · 后续 {horizon_text(outlook.horizon, outlook.horizon_unit)}"
            f" · 到期 {outlook.periods[-1].end_session}"
        )
    code = (outlook.reason or "").partition(":")[0]
    reason = {
        "CALENDAR_UNAVAILABLE": "交易日历不可用",
        "INSUFFICIENT_CALENDAR": "缺少未来完整交易日安排",
        "OUTLOOK_UNAVAILABLE": "暂无符合条件的候选",
    }.get(code)
    if reason is None:
        reason = status_text(brief.status) if brief.status not in {"OK", "UNCLEAR"} else "证据不足"
    return f"短期观察暂不可用 · {reason}"


def _case_lines(case: OutlookCase) -> tuple[str, ...]:
    reasons = {event.reason for event in case.events if event.state == "UNDEFINED" and event.reason}
    if "STOP_ALREADY_HIT" in reasons:
        return (STOP_REASONS["STOP_ALREADY_HIT"],)
    target_note = next(
        (
            STOP_REASONS[event.reason]
            for event in case.events
            if event.event_id.startswith("OUTLOOK_TARGET_FIRST")
            and event.state == "UNDEFINED"
            and event.reason in {"NO_ADVANCE_GATE", "NO_STOP", "THRUST_WINDOW_SHORTER_THAN_HORIZON"}
        ),
        None,
    )
    if case.target is None:
        target = "暂无目标（未找到满足条件的区间）"
    else:
        timing = "目标等待推进后观察" if case.target_mode == "AFTER_ADVANCE" else "目标立即观察"
        if target_note:
            timing = f"目标区仅供参考（{target_note}）"
        direction = (
            f"（{direction_text(case.target_direction)}）"
            if not case.active_wave or case.current_leg_direction != case.target_direction
            else ""
        )
        target = f"{timing} · {target_range_text(case.target)}{direction}"
    title = f"当前浪{direction_text(case.current_leg_direction)} · " if case.active_wave else ""
    return (
        f"{title}{target}",
        *(
            condition_text(item.condition, item.role)
            for role in ("ADVANCE", "INVALIDATION", "STAGE_EXIT", "CURRENT_EVIDENCE")
            for item in case.conditions
            if item.role == role
        ),
    )


def grouping_followup_text(item: GroupingFollowup) -> str:
    status = {
        "NO_HIT": "本观察窗未触及本支条件",
        "OBSERVED": "已触及本支的非失效条件",
        "INVALIDATED": "已触及本支失效条件",
        "AMBIGUOUS": "本支同根触及多类条件，先后不明",
        "INCOMPLETE": "本支观察有缺证",
        "NOT_COMPARABLE": "本支不能核对",
    }
    return f"{PATTERN[item.pattern_type]} · {stage_text(item.stage)} · {status[item.status]}"


def summary_cards(brief: Brief) -> tuple[tuple[str, tuple[str, ...]], ...]:
    outlook = brief.outlook
    cases = {
        case.scenario_id: case
        for case in (
            outlook.cases if outlook and outlook.status == "AVAILABLE" and outlook.periods else ()
        )
    }
    cards = []
    for index, card in enumerate(brief.cards):
        title = f"{card_role(index)} · {candidate_title(card)}"
        if case := cases.get(card.scenario_id):
            lines = _case_lines(case)
        elif outlook is None or outlook.status != "AVAILABLE" or not outlook.periods:
            lines = (
                *(condition_text(condition) for condition in card.conditions),
                *(
                    f"{zone.label} · {price_text(zone.low)}–{price_text(zone.high)}"
                    for zone in card.target_zones[:1]
                ),
            )
        else:
            lines = ()
        if evidence := card.classical_guidance:
            lines += guideline_target_lines(evidence, limit=2)
            lines += correction_ratio_lines(evidence)
            lines += wave_timing_lines(evidence, brief)
            lines += wave_character_lines(evidence, brief)
            lines += classical_channel_lines(evidence, brief)
            lines += triangle_thrust_lines(evidence, brief)
            if card.pattern_type == "TRIANGLE" and card.stage == "COMPLETE":
                if any(
                    item.clause == "G10" and item.status == "PROVISIONAL"
                    for item in evidence.observations
                ):
                    lines += ("三角形方向未证，暂不给单向短推目标",)
        cards.append((title, lines))
    for pair in brief.grouping_alternatives:
        cards.append(
            (
                f"同一极值的两种数法 · {price_text(pair.extension.shared_point.price)}",
                tuple(
                    f"{label} · {status_text(reading.proof_status)} · "
                    + " → ".join(price_text(wave.pivot.price) for wave in reading.fixed_waves)
                    + " · "
                    + "；".join(condition_text(condition) for condition in reading.conditions)
                    for label, reading in (
                        (
                            f"推动浪可能继续延长（{stage_text(pair.extension.stage)}）",
                            pair.extension,
                        ),
                        ("平台形 B 已确认，C 仍形成", pair.flat),
                    )
                ),
            )
        )
    if brief.previous and brief.previous.grouping_followups:
        cards.append(
            (
                "上次并列数法分别核对",
                tuple(
                    grouping_followup_text(item)
                    + "".join(
                        f" · {hit.session.isoformat()} {condition_text(hit.condition)}"
                        + ("（缺口后）" if hit.after_gap else "")
                        for hit in item.hits
                    )
                    for item in brief.previous.grouping_followups
                ),
            )
        )
    return tuple(cards)


_MARKET_READING = {
    "CHECKED": "与应见时段核对一致",
    "LATE": "应见栏未在证据截止前收到",
    "STALE": "未覆盖应见行情",
    "GAPS": "分析窗口有缺栏",
    "RANGE_UNVERIFIED": "影线口径待核，仅收盘可见",
    "UNKNOWN": "覆盖待核",
}
_SEARCH_LIMITS = {
    "CANDIDATE_RETENTION_LIMIT": "候选保留",
    "EXPANSION_LIMIT": "搜索扩展",
    "BEAM_LIMIT": "几何束宽",
    "STRUCTURE_LIMIT": "子浪证明",
    "PARENT_EVIDENCE_LIMIT": "父位证据",
    "ROOT_PROOF_RESERVE": "证据预算预留",
}
_ROOT_PHASES = {"BACKBONE": "根路径", "ORTHODOX": "正统点", "RETAIN": "候选保留"}
_STATIC_LEVELS = {"INVALIDATION": "失效位", "STAGE_EXIT": "重数位", "CONFIRMATION": "观察位"}
_PROOF_GAPS = {
    "BUDGET_EXHAUSTED": "子浪核验预算触限",
    "INCOMPLETE_DATA": "所需子栏不完整",
    "UNAVAILABLE_BAR_IN_INTERVAL": "区间内有尚不可用的栏",
    "UNVERIFIED_OHLC_RANGE": "区间影线未核实",
    "UNCONFIRMED_BOUNDARY": "边界拐点尚未确认",
    "INSUFFICIENT_FINER_PIVOTS": "更细一级拐点不足",
    "ORTHODOX_ENDPOINT_UNEXPLAINED": "正统端点的内部解释未证",
    "DIAGONAL_PARENT_ROLE": "楔形父位未证",
    "DIAGONAL_PARENT_UNVERIFIED": "楔形父位未证",
    "TRIANGLE_PARENT_POSITION": "三角形父位未证",
    "TRIANGLE_PARENT_UNVERIFIED": "三角形父位未证",
    "DEVELOPING_LEG": "尚在形成",
    "MANDATORY_SUBDIVISION_EVIDENCE_NOT_READY": "所需细分未证实",
}
_RULE_PROOF_GAPS = {
    SHORT_C_PROOF: "短 C 锯齿的 5–3–5 细分待证",
    RUNNING_FLAT_PROOF: "顺势平台的 3–3–5 细分待证",
    SHORT_FIFTH_PROOF: "截短第 5 浪的内部推动结构待证",
    COMPOUND_PROOF: "复合调整的组件或连接浪未证",
}


def _proof_reading(card: BriefCard) -> str:
    structure = card.structure
    if structure is None:
        return "必要结构证据未记录"
    if structure.status == "VERIFIED":
        return "必要结构已证"
    root = next((node for node in structure.nodes if node.node_id == structure.root_id), None)
    if root is not None and any(rule.status == "FAIL" for rule in root.rules):
        return "规则未通过"
    if root is not None:
        if _only_deeper_proof_pending(structure, root):
            return _PARTIAL_DEPTH_TEXT
        pending = tuple(
            dict.fromkeys(
                item.wave_label
                for item in root.child_links
                if item.status != "VERIFIED" and item.reason_code != "OPTIONAL_DEPTH_DISABLED"
            )
        )
        if pending:
            return f"必要结构待证（{'、'.join(pending)} 浪）"
        if any(
            rule.rule_id.startswith("SEGMENT_EXTREMA_") and rule.status == "PENDING"
            for rule in root.rules
        ):
            return "必要结构待证（正统端点）"
    return "必要结构待证"


def _proof_gap_reading(card: BriefCard) -> str:
    structure = card.structure
    if structure is None or structure.status == "VERIFIED":
        return ""
    root = next((node for node in structure.nodes if node.node_id == structure.root_id), None)
    if root is None or any(rule.status == "FAIL" for rule in root.rules):
        return ""
    reasons = list(
        dict.fromkeys(
            _RULE_PROOF_GAPS[rule.rule_id]
            for rule in root.rules
            if rule.status == "PENDING" and rule.rule_id in _RULE_PROOF_GAPS
        )
    )
    if "TRIANGLE_PARENT_UNVERIFIED" in (*root.reasons, *structure.reasons):
        reasons.insert(0, _PROOF_GAPS["TRIANGLE_PARENT_UNVERIFIED"])
    waves_by_reason: dict[str, list[str]] = {}
    for link in root.child_links:
        if link.status != "VERIFIED" and (label := _PROOF_GAPS.get(link.reason_code or "")):
            waves = waves_by_reason.setdefault(label, [])
            if link.wave_label not in waves:
                waves.append(link.wave_label)
    reasons.extend(f"{'、'.join(waves)} 浪{label}" for label, waves in waves_by_reason.items())
    if not reasons:
        reasons = list(
            dict.fromkeys(_PROOF_GAPS[code] for code in structure.reasons if code in _PROOF_GAPS)
        )
    if reasons:
        return "、".join(reasons[:2]) + ("等，详见依据" if len(reasons) > 2 else "")
    return ""


def _market_line(view: Brief | BriefPeriod, symbol: str | Brief | Instrument) -> str:
    label = timeframe_text(view.timeframe)
    if view.reading is None:
        return f"{label}截至 {view.market_asof}，覆盖未记录"
    m = view.reading.market
    last = (
        market_time_text(m.last_end_at, symbol)
        if view.timeframe.endswith("m")
        else str(view.market_asof)
    )
    expected = (
        (
            market_time_text(m.expected_end_at, symbol)
            if view.timeframe.endswith("m")
            else str(m.expected_session)
        )
        if m.expected_end_at is not None
        else "未核定"
    )
    extras = "，另有缺栏" if m.state != "GAPS" and "UNKNOWN_GAPS" in m.limitations else ""
    status = _MARKET_READING[m.state]
    if "INCOMPLETE_INTERVAL" in m.limitations:
        status = (
            "行情栏未覆盖完整时段" if m.state == "UNKNOWN" else f"{status}，行情栏未覆盖完整时段"
        )
    return f"{label}最新可见 {last}，应见 {expected}，{status}{extras}"


def _search_line(view: Brief | BriefPeriod) -> str:
    if view.reading is None:
        return "搜索截断原因未记录" if view.status == "SEARCH_LIMITED" else "搜索状态未记录"
    search = view.reading.search
    if search.state == "TRUNCATED":
        reasons = [_SEARCH_LIMITS.get(reason, reason) for reason in search.reasons]
        if search.root_phase is not None:
            phase = _ROOT_PHASES.get(search.root_phase, search.root_phase)
            if phase not in reasons:
                reasons.append(phase)
        return "搜索受限" + (f"（{'、'.join(reasons)}）" if reasons else "")
    if search.state == "NOT_RUN":
        return "未执行搜索"
    return "本次未报截断"


class _ReadingGroup(NamedTuple):
    indices: tuple[int, ...]
    levels: tuple[LevelCondition, ...]


def _display_proof_key(tree: WaveStructure) -> tuple:
    # Preserve proof results, causes, and verified child witnesses, but not local
    # node IDs or unproved internal geometry. Original counts remain separate.
    return (
        tree.version,
        tree.status,
        tree.requested_depth,
        tree.verified_depth,
        tree.reasons,
        tree.leading_wave2_evidence,
        tuple(
            (
                node.node_id == tree.root_id,
                node.model_dump(mode="json", exclude={"node_id", "points", "child_links"}),
                node.points
                if node.status == "VERIFIED"
                else tuple(
                    point.model_dump(mode="json", exclude={"point_id"})
                    if point.pivot.state in {"CONFIRMED", "SEED"}
                    else point.pivot.state
                    for point in node.points
                ),
                tuple(
                    leg.model_dump(
                        mode="json",
                        exclude={"left_id", "right_id", "child_node_id"}
                        if leg.status != "VERIFIED"
                        else None,
                    )
                    for leg in node.child_links
                ),
            )
            for node in tree.nodes
        ),
    )


def _reading_groups(brief: Brief) -> tuple[_ReadingGroup, ...]:
    """Fold equivalent headline readings without merging the underlying counts."""
    refs = brief.reading.observation_references if brief.reading is not None else ()
    outlook = {case.scenario_id: case for case in (brief.outlook.cases if brief.outlook else ())}
    groups: dict[str | int, tuple[list[int], tuple[LevelCondition, ...]]] = {}
    for index, card in enumerate(brief.cards):
        references = tuple(ref for ref in refs if ref.scenario_id == card.scenario_id)
        levels = tuple(ref.condition for ref in references)
        key: str | int = index
        if brief.reading is not None and card.structure is not None and card.structure.nodes:
            case = outlook.get(card.scenario_id)
            # Ranking, card labels and outlook identifiers are not evidence. Exact
            # conditions, witnesses, proof trees, parent roles and targets still are.
            key = digest(
                (
                    brief.timeframe,
                    brief.price_coordinate_id,
                    card.model_dump(
                        mode="json",
                        exclude={
                            "scenario_id",
                            "original_rank",
                            "role",
                            "difference",
                            "quality_score",
                            "appearance_rank_bonus",
                            "relative_weight",
                            "structure_key",
                            "count_key",
                            "structure",
                        },
                    ),
                    _display_proof_key(card.structure),
                    tuple(
                        ref.model_dump(mode="json", exclude={"scenario_id"}) for ref in references
                    ),
                    case.model_dump(
                        mode="json", exclude={"scenario_id", "slot", "events", "structure_key"}
                    )
                    if case is not None
                    else None,
                    tuple((event.state, event.reason) for event in case.events)
                    if case is not None
                    else (),
                )
            )
        members, _ = groups.setdefault(key, ([], levels))
        members.append(index)
    return tuple(_ReadingGroup(tuple(members), levels) for members, levels in groups.values())


def _scenario_groups(
    brief: Brief, groups: tuple[_ReadingGroup, ...]
) -> tuple[tuple[_ReadingGroup, ...], ...]:
    """Group displayed counts by the same observable hypothesis, not by score."""
    scenarios: dict[str | int, list[_ReadingGroup]] = {}
    refs = brief.reading.observation_references if brief.reading else ()
    for group in groups:
        index = group.indices[0]
        card = brief.cards[index]
        tree = card.structure
        root = (
            next((node for node in tree.nodes if node.node_id == tree.root_id), None)
            if tree
            else None
        )
        key: str | int = index
        if group.levels and root is not None and card.next_leg_bias != "UNKNOWN":
            key = digest(
                (
                    card.next_leg_bias,
                    card.pattern_direction,
                    card.stage,
                    card.degree,
                    card.parent_context,
                    card.parent_pattern,
                    card.parent_degree,
                    card.parent_wave_label,
                    card.parent_options,
                    card.conditions,
                    card.target_zones,
                    tuple(
                        ref.model_dump(mode="json", exclude={"scenario_id"})
                        for ref in refs
                        if ref.scenario_id == card.scenario_id
                    ),
                    tree.status,
                    _proof_reading(card),
                    _proof_gap_reading(card),
                    tuple(
                        tuple(
                            point.model_dump(mode="json", exclude={"point_id"})
                            for point in node.points
                            if point.pivot.state in {"CONFIRMED", "SEED"}
                        )
                        for node in tree.nodes
                    ),
                )
            )
        scenarios.setdefault(key, []).append(group)
    return tuple(tuple(members) for members in scenarios.values())


def _linked_weekly_reading(brief: Brief, daily: BriefCard, weekly: BriefCard) -> str | None:
    """Describe a witnessed leg without promoting it to a forecast for either period."""
    period = brief.weekly
    if (
        brief.timeframe != "1d"
        or period is None
        or period.timeframe != "1w"
        or not brief.reading
        or not period.reading
        or brief.reading.market.state != "CHECKED"
        or period.reading.market.state != "CHECKED"
        or not daily.structure
        or daily.structure.status != "VERIFIED"
        or not weekly.structure
        or weekly.structure.status == "REJECTED"
    ):
        return None
    cutoff = brief.evidence_as_of or brief.as_of
    daily_root = next(
        (n for n in daily.structure.nodes if n.node_id == daily.structure.root_id), None
    )
    weekly_root = next(
        (n for n in weekly.structure.nodes if n.node_id == weekly.structure.root_id), None
    )
    if (
        not daily_root
        or not weekly_root
        or daily_root.timeframe != "1d"
        or weekly_root.timeframe != "1w"
    ):
        return None
    live = brief.mode == "LIVE"
    daily_points = tuple(p.pivot.extreme_bar_id for p in daily_root.points)
    if not all(p.within(brief.as_of, cutoff, live=live) for p in daily_root.points):
        return None
    weekly_legs = {
        (leg.wave_label, (a.pivot.extreme_bar_id, b.pivot.extreme_bar_id))
        for a, b in pairwise(weekly_root.points)
        for leg in weekly_root.child_links
        if (leg.left_id, leg.right_id) == (a.point_id, b.point_id)
        and a.pivot.state == b.pivot.state == "CONFIRMED"
        and a.within(brief.as_of, cutoff, live=live)
        and b.within(brief.as_of, cutoff, live=live)
    }
    links = {
        relation.parent_wave_label
        for relation in brief.wave_relations
        if relation.daily_scenario_id == daily.scenario_id
        and relation.weekly_scenario_id == weekly.scenario_id
        and relation.status == "VERIFIED"
        and relation.relation == "EXACT_LEG"
        and relation.relative_degree is not None
        and relation.relative_degree.known_at <= cutoff
        and len(daily_points) >= 2
        and relation.daily_point_ids == daily_points
        and (relation.parent_wave_label, relation.weekly_point_ids) in weekly_legs
    }
    if len(links) != 1:
        return None
    leg = next(iter(links))
    role = ""
    if (
        weekly.pattern_type == "IMPULSE"
        and leg in {"2", "4", "W2", "W4"}
        and daily.pattern_direction != weekly.pattern_direction
    ):
        role = "（已证反弹段）" if daily.pattern_direction == "UP" else "（已证回落段）"
    return f"已证日线结构对应周线浪 {leg}{role}，后续倾向仍分别观察"


def us_core_close_text(brief: Brief) -> str:
    close = brief.us_core_close
    if close is None:
        return ""
    if close.evidence is not None:
        evidence = close.evidence
        revision = " · 已更正" if evidence.condition == "9" else ""
        return (
            f"常规时段正式收盘（原始价） {price_text(evidence.price)} · {evidence.listing_exchange}"
            f" · 实收 {market_time_text(evidence.observed_at, brief)}{revision}"
        )
    return (
        "常规时段正式收盘 · 来源记录冲突"
        if close.state == "CONFLICT"
        else "常规时段正式收盘 · 截止时未核实"
    )


def opening_reading(brief: Brief) -> tuple[str, ...]:
    if brief.reading is None:
        market = "CN" if brief.symbol.endswith((".SH", ".SZ", ".BJ")) else "US"
        if (
            not brief.engine_version.endswith("/classical_v1")
            or asset_type_for(market, brief.symbol) != "INDEX"
        ):
            return ()
    other = brief.weekly or brief.background
    market = f"行情 · {_market_line(brief, brief)} · {brief_feed_text(brief)}"
    if other is not None:
        market += " · " + _market_line(other, brief)

    groups = _reading_groups(brief)
    scenarios = _scenario_groups(brief, groups)
    representatives = tuple(members[0] for members in scenarios)
    scenario_members = {members[0].indices[0]: members[1:] for members in scenarios}

    def describe(label: str, group: _ReadingGroup) -> str:
        item = brief.cards[group.indices[0]]
        title = candidate_title(item)
        proof = _proof_reading(item)
        if proof.startswith("必要结构待证"):
            title = title.removesuffix(" · 必要结构待证")
        next_leg = f"下一段{direction_text(item.next_leg_bias)}"
        evidence = f"，{proof}" if not title.endswith(proof) else ""
        if (gap := _proof_gap_reading(item)) and gap not in title:
            evidence += f"；{gap}"
        folded = (
            f"（与{'、'.join(card_role(i) for i in group.indices[1:])}同条件同核验状态）"
            if len(group.indices) > 1
            else ""
        )
        siblings = scenario_members[group.indices[0]]
        if siblings:
            names = "、".join(card_role(i) for row in siblings for i in row.indices)
            folded += f"（同一观察情景另含 {names}，数法分别保留）"
        return f"{label} {title}，{next_leg}{evidence}{folded}"

    card = brief.cards[0] if brief.cards else None
    selected = representatives[:1]
    if card is not None and selected:
        alternatives = representatives[1:]
        opposite = {"UP": "DOWN", "DOWN": "UP"}.get(card.next_leg_bias)
        alternate = next(
            (row for row in alternatives if brief.cards[row.indices[0]].next_leg_bias == opposite),
            None,
        )
        if alternate is None:
            alternate = next(
                (
                    row
                    for row in alternatives
                    if brief.cards[row.indices[0]].conditions != card.conditions
                    or brief.cards[row.indices[0]].target_zones != card.target_zones
                ),
                alternatives[0] if alternatives else None,
            )
        if alternate is not None:
            selected += (alternate,)
        # The grouping key already separates conflicting witnesses and parent
        # roles. Equal prices alone cannot hide one of those observations.
        selected += tuple(row for row in alternatives if row != alternate and row.levels)[:1]
    main = describe("主选", selected[0]) if selected else "没有合格候选"
    judgment = f"判断 · {main} · {_search_line(brief)}"
    for group in selected[1:]:
        judgment += f" · {describe(card_role(group.indices[0]), group)}"
    if other is not None and other.cards:
        context = other.cards[0]
        judgment += (
            f" · {timeframe_text(other.timeframe)}候选下一段"
            f"{direction_text(context.next_leg_bias)}，{_proof_reading(context)}"
        )
        if other.reading is not None and other.reading.search.state == "TRUNCATED":
            judgment += f"，{_search_line(other)}"
        if (
            other.timeframe == "1w"
            and other.market_asof < brief.market_asof
            and other.reading
            and other.reading.market.state == "CHECKED"
        ):
            judgment += f" · 周线仅采用截至 {other.market_asof} 的完整周"
        if card is not None and (linked := _linked_weekly_reading(brief, card, context)):
            judgment += f" · {linked}"
        elif brief.timeframe == "1d" and other.timeframe == "1w":
            judgment += " · " + (
                "日周倾向不同，关系待核"
                if card and {card.next_leg_bias, context.next_leg_bias} == {"UP", "DOWN"}
                else "跨周期关系待核"
            )
        elif brief.cross_timeframe is not None:
            if (
                brief.cross_timeframe.state in {"ALIGNED", "CONFLICT"}
                and card
                and (_proof_reading(card) == _proof_reading(context) == "必要结构已证")
            ):
                judgment += " · " + (
                    "下一段倾向一致"
                    if brief.cross_timeframe.state == "ALIGNED"
                    else "下一段倾向有分歧"
                )
            else:
                judgment += " · 跨周期关系待核"
    tracks = brief.index_guidance.tracks if brief.index_guidance is not None else ()
    plans = tuple(track for track in tracks if track.plan is not None)
    active = tuple(
        track for track in plans if track.observation.state in {"WAITING", "NEAR", "TRIGGERED"}
    )
    usage = "观察 · "
    if active:
        held_over = card is None or any(
            track.plan.structure_key != card.structure_key for track in active
        )
        usage += (
            "旧冻结预案沿用原条款，非本次数法确认" if held_over else "正式预案仍按原冻结条款观察"
        )
        usage += (
            "（"
            + "，".join(
                ("短线" if t.horizon == "SHORT" else "波段")
                + f" {plan_status_reading(brief, t)[0]}"
                for t in active
            )
            + "）"
        )
    elif observed := tuple(group for group in selected if group.levels):
        parts = []
        advances = {
            (ref.scenario_id, ref.condition)
            for ref in brief.reading.observation_references
            if ref.advances_stage
        }
        for group in observed:
            owner = brief.cards[group.indices[0]].scenario_id
            parts.append(
                "/".join(card_role(i) for i in group.indices)
                + " "
                + "、".join(
                    f"{'推进条件' if (owner, level) in advances else _STATIC_LEVELS[level.kind]} "
                    f"{timeframe_text(brief.timeframe)}{condition_price_text(level)}"
                    for level in group.levels
                )
            )
        usage += "仅观察，非正式预案 · " + " · ".join(parts)
        if len(parts) > 1:
            usage += " · 一套数法失效不确认另一套"
    elif brief.reading is None:
        usage += "静态观察证据未记录"
    else:
        usage += "无可核观察位" + (
            "，本次行情未齐" if brief.reading.market.state != "CHECKED" else "，端点或条件证据不足"
        )
    if not active and plans:
        usage += " · 旧预案状态见详情"
    return market, judgment, usage


def observation_evidence_lines(brief: Brief) -> tuple[str, ...]:
    if brief.reading is None:
        return ()
    names = {card.scenario_id: card_role(i) for i, card in enumerate(brief.cards)}
    return tuple(
        f"{names[ref.scenario_id]} · {_STATIC_LEVELS[ref.condition.kind]} "
        f"{condition_price_text(ref.condition)} · {ref.condition.reason} · "
        f"可核时间 {market_time_text(ref.known_at, brief)} · "
        f"原始端点栏 {ref.extreme_raw_bar_id} ／ 确认栏 {ref.confirmation_raw_bar_id}"
        for ref in brief.reading.observation_references
    )


def history_reading(brief: Brief) -> str | None:
    if (previous := brief.previous) is None or previous.change == "FIRST_RECORD":
        return None
    if brief.reading is None and not brief.engine_version.endswith("/classical_v1"):
        return previous_change_text(previous.change)
    if previous.change == "NOT_COMPARABLE" or previous.input_change in {"SCOPE", "NOT_COMPARABLE"}:
        return "口径或原始快照无法核实，数法差异不可归因"
    changes = []
    config = previous.change == "CONFIG_CHANGED" or previous.input_change == "CONFIG_CHANGED"
    revised = previous.data_revision == "REVISED" or previous.change == "DATA_REVISED"
    if config:
        changes.append("配置或规则版本有变化")
    if revised:
        changes.append("历史行情有修订")
    if (
        previous.previous_last_bar_end_at is not None
        and brief.last_bar_end_at is not None
        and brief.last_bar_end_at > previous.previous_last_bar_end_at
    ):
        changes.append("最新可见 K 线推进")
    if config or revised:
        changes.append("目标或数法差异不能单独归因于新行情")
    else:
        if previous.change == "SEARCH_LIMITED":
            changes.append("本次搜索受限，尚不能判为换浪")
        else:
            changes.append(previous_change_text(previous.change))
    return " · ".join(changes)


def comparison_text(brief: Brief) -> tuple[str, ...]:
    lines = []
    if scope := brief.observation_scope:
        lines.append(observation_scope_text(scope, brief))
    for period in (brief.weekly, brief.background):
        if period is not None and (scope := period.observation_scope) is not None:
            lines.append("对照 · " + observation_scope_text(scope, brief))
    if cross := brief.cross_timeframe:
        background = brief.weekly or brief.background
        pending_proof = (
            brief.reading is not None
            and brief.cards
            and background is not None
            and background.cards
            and (
                _proof_reading(brief.cards[0]) != "必要结构已证"
                or _proof_reading(background.cards[0]) != "必要结构已证"
            )
        )
        labels = {
            "ALIGNED": "日线与周线的下一段方向一致",
            "CONFLICT": "日线与周线的下一段方向有分歧",
            "UNDETERMINED": "日线或周线的下一段方向未明确",
            "NOT_AVAILABLE": "缺少可对照的周线结果",
        }
        if cross.background_bias is not None:
            suffix = (
                f" · 主周期{direction_text(cross.primary_bias)}，"
                f"{timeframe_text(cross.background_timeframe)}"
                f"{direction_text(cross.background_bias)}"
                if cross.state in {"ALIGNED", "CONFLICT"}
                else ""
            )
        else:
            suffix = (
                f" · 日线{direction_text(cross.primary_bias)}，"
                f"周线{direction_text(cross.weekly_bias)}"
                if cross.state in {"ALIGNED", "CONFLICT"}
                else ""
            )
        if pending_proof:
            lines.append("跨周期关系待核 · 候选倾向分别列出，未作方向仲裁")
        elif cross.state == "NOT_AVAILABLE" and brief.timeframe.endswith("m"):
            lines.append(cross.reason)
        elif cross.state == "ALIGNED" and cross.background_bias is not None:
            lines.append(
                f"主周期与{timeframe_text(cross.background_timeframe)}下一段方向一致{suffix}"
            )
        elif cross.state == "CONFLICT" and cross.background_bias is not None:
            lines.append(
                f"主周期与{timeframe_text(cross.background_timeframe)}下一段方向有分歧{suffix}"
            )
        else:
            lines.append(f"{labels[cross.state]}{suffix}")
    if (window := brief.window_comparison) and window.state != "NOT_APPLICABLE":
        labels = {
            "SAME_COUNT": "首选数浪一致",
            "CHANGED_COUNT_SAME_BIAS": "首选数浪有变化，方向一致",
            "CHANGED_BIAS": "方向发生变化",
            "INCONCLUSIVE": "证据不足，暂无结论",
        }
        lines.append(f"换起点复核 · {labels[window.state]}")
    if summary := history_reading(brief):
        lines.append(f"相较上次 · {summary}")
    return tuple(lines)


def previous_change_text(value: str) -> str:
    return {
        "FIRST_RECORD": "首次记录",
        "SAME_COUNT": "维持原数浪",
        "ALTERNATE_PROMOTED": "原备选成为主选",
        "STAGE_ADVANCED": "浪段已推进",
        "COUNT_CHANGED": "数浪已改变",
        "TIP_MOVED": "进行中端点移动",
        "HARD_INVALIDATED": "原数浪已失效",
        "EVIDENCE_CHANGED": "支持证据有变化",
        "CONFIG_CHANGED": "配置或规则版本有变化",
        "DATA_REVISED": "历史行情有修订",
        "NOT_COMPARABLE": "两次结果不可直接比较",
    }.get(value, status_text(value))


def omission_text(period: Brief | BriefPeriod) -> str:
    lines = []
    if period.omitted_weight:
        lines.append(f"超出候选列表上限的权重为 {period.omitted_weight:.1%}。")
    if period.omitted_top_k_count and period.omitted_top_k_weight is not None:
        lines.append(
            f"列表中另有 {period.omitted_top_k_count} 个候选未列入简报"
            f"（权重 {period.omitted_top_k_weight:.1%}）。"
        )
    return "".join(lines)


def forecast_row(brief: Brief, item: BriefForecast) -> tuple[str, str, str, str, str]:
    events = {
        "CLOSE_BAND": "收盘方向与波动区间",
        "CONFIRM_FIRST": "确认条件先触发",
        "ADVANCE_FIRST": "推进条件先触发",
        "TARGET_FIRST": "目标先到达",
        "OUTLOOK_TARGET_FIRST": "短期目标先到达",
    }
    event = events.get(item.event_id.rsplit("_", 2)[0], "价格事件")
    candidate = next(
        (
            card_role(index)
            for index, card in enumerate(brief.cards)
            if card.scenario_id == item.scenario_id
        ),
        "其他候选" if item.scenario_id else "标的",
    )
    if item.signal_phase:
        candidate += f" · {_US_PHASE_NAMES[item.signal_phase]}信号"
    classes = {
        "UP": "上涨",
        "DOWN": "下跌",
        "RANGE": "区间内",
        "YES": "发生",
        "NO": "未发生",
    }
    probability = "，".join(
        f"{classes.get(name, '其他')} {value:.1%}"
        for name, value in (item.probabilities or {}).items()
    )
    return (
        event,
        candidate,
        horizon_text(item.horizon_sessions, item.horizon_unit),
        status_text(item.status),
        probability or "—",
    )


def diagnostic_text(code: str, message: str) -> str:
    labels = {
        "PARENT_CONTEXT_PROVISIONAL": "部分候选与更大浪形的对应关系仍待核实。",
        "MIXED_DEGREE_SCENARIOS": "候选来自不同浪级，宜在同一浪级内比较。",
        "EXCLUDED_STRUCTURE": "有候选因评分或可用证据未达要求而被省略。",
        "ANALYSIS_WINDOW_TRUNCATED": "起点搜索只使用最近一段行情。",
        "DATA_START_CLIPPED": "可用行情起点晚于请求日期。",
        "ALLOWED_GAPS": "行情有缺口，本次按请求继续分析。",
        "IDENTITY_UNVERIFIED": "标的身份来自离线输入，尚未经在线核实。",
        "MODEL_INVALID": "概率模型加载失败，见摘要 JSON 的诊断记录。",
        "ANCHOR_FALLBACK": "未确认背景拐点，已从可用历史中另选起点。",
        "SEARCH_LIMITED": "搜索达到上限，部分候选可能未被检查。",
    }
    if code == "ENGINE_WARNING" and "PIT" in message:
        suffix = "跨公司行动前后的成交量可比性尚待核实。" if "量比" in message else ""
        return f"历史回放使用本次取得的复权数据，当时可见的版本可能不同。{suffix}"
    if code in labels:
        return labels[code]
    if message and any("\u4e00" <= char <= "\u9fff" for char in message):
        return message
    return "另有诊断详情，见报告目录中的 JSON。"


PLAN_STATE_TEXT = {
    "WAITING": "等待",
    "NEAR": "接近触发",
    "TRIGGERED": "指数条件已触发",
    "TARGET_REACHED": "指数目标已达",
    "INVALIDATED": "已失效",
    "STAGE_EXIT": "阶段退出",
    "EXPIRED": "已到期",
    "CANCELLED": "已取消",
    "AMBIGUOUS": "同根先后待核",
}
EQUITY_PLAN_STATE_TEXT = {"TRIGGERED": "本标的预案已触发", "TARGET_REACHED": "本标的目标已达"}
EQUITY_PLAN_REASON_TEXT = {
    "CLOSE_TRIGGER": "全时段日收盘达到冻结条件",
    "INDEX_CHASE_LIMIT": "本标的价格超过追价上限",
}
PLAN_REASON_TEXT = {
    "WAIT_FOR_CLOSE": "等待下个有效收盘",
    "NO_QUALIFIED_CARD": "等待达到规则和证据要求的主选",
    "ORTHODOX_PROOF_PENDING": "等待子浪证据解释正统端点包络外的行情",
    "STRUCTURE_PROOF_PENDING": "等待形态所需的子浪证据",
    "DATA_PENDING": "等待完整且可比的日线行情",
    "CALENDAR_UNAVAILABLE": "等待可核验的完整交易日历",
    "DIRECTION_NOT_LONG": "等待向上推进情景",
    "NO_ADVANCE_GATE": "等待明确的上行推进门槛",
    "STOP_ALREADY_HIT": "当前结构的退出条件已触及",
    "NO_VALID_INVALIDATION": "等待确认位下方的结构失效条件",
    "NO_UPSIDE_TARGET": "等待有效的上方目标",
    "UNCONFIRMED_PIVOT": "等待用于预案的拐点确认",
    "NO_ENTRY_RANGE": "等待确认位与目标之间具备足够空间",
    "TARGET_ALREADY_REACHED": "首目标已进入或越过",
    "BACKGROUND_CONFLICT": "等待日周方向冲突解除",
    "BACKGROUND_MISSING": "等待完整周线背景",
    "WINDOW_CONFLICT": "等待换窗方向分歧解除",
    "SEARCH_LIMITED": "搜索受限，等待补足候选核查",
    "COMPETING_DIRECTION_UNRESOLVED": "近分候选方向待核",
    "NEAR_TIE": "等待主备质量分拉开或证据发生变化",
    "WAIT_FOR_STABLE_RECOUNT": "等待下一根完整日线仍支持新主选",
    "WAIT_FOR_INDEPENDENT_STRUCTURE": "等待出现新的结构证据",
    "CLOSE_TRIGGER": "指数收盘达到冻结条件",
    "INTRADAY_TOUCH_TRIGGER": "15 分钟触价达到冻结条件",
    "INTRADAY_CLOSE_TRIGGER": "15 分钟收盘达到冻结条件",
    "INTRADAY_RETEST_TRIGGER": "突破后的回踩收盘达到冻结条件",
    "FULL_SESSION_CLOSE_TRIGGER": "全时段日收盘达到冻结条件",
    "HARD_INVALIDATION": "触及冻结失效条件",
    "STAGE_EXIT": "触及冻结阶段退出条件",
    "INDEX_TARGET_REACHED": "激活后首次达到冻结目标",
    "INDEX_CHASE_LIMIT": "指数收盘超过追价上限",
    "ACTIVATION_DEADLINE": "到最迟触发时刻仍未激活",
    "HOLDING_DEADLINE": "已到冻结持有期限",
    "SAME_BAR_TARGET_AND_EXIT": "同根出现目标和退出",
    "SAME_BAR_TARGET_AND_STAGE_EXIT": "同根触及目标和阶段退出",
    "SAME_BAR_TRIGGER_AND_EXIT": "同根出现触发和退出",
    "SAME_BAR_TRIGGER_AND_TARGET": "同根出现触发和目标",
    "MISSING_SESSION_BAR": "交易会话行情尚未齐备",
    "UNVERIFIED_OHLC_RANGE": "行情缺少可核验的区间高低价",
    "CALENDAR_NOT_COVERED": "输入行情未覆盖冻结交易会话",
    "DATA_REVISED": "行情已修订，历史观测保留",
    "NOT_COMPARABLE": "与原发行行情口径未能对齐",
    "PRICE_COORDINATE_CHANGED": "行情的指数点位口径与发行时不一致",
    "POLICY_CHANGED": "预案政策变化",
    "STRUCTURE_REPLACED": "新主选持续后替换旧预案",
    "PLAN_ISSUED": "已发行",
}


def plan_status_reading(brief: Brief, track: IndexTrack) -> tuple[str, str]:
    obs = track.observation
    if (
        track.plan is None
        and obs.reason in {"DATA_PENDING", "SEARCH_LIMITED"}
        and brief.reading is not None
        and brief.reading.market.state == "CHECKED"
        and brief.reading.search.state == "TRUNCATED"
    ):
        return "搜索受限", "行情已核对，当前搜索未完成，未发行新预案"
    state = PLAN_STATE_TEXT[obs.state]
    reason = PLAN_REASON_TEXT.get(obs.reason, obs.reason)
    if brief.us_equity_calendar is not None:
        state = EQUITY_PLAN_STATE_TEXT.get(obs.state, state)
        reason = EQUITY_PLAN_REASON_TEXT.get(obs.reason, reason)
    return (state if obs.quality == "OK" else "数据待核", reason)


PLAN_PRIORITY = {"INVALIDATED": 0, "STAGE_EXIT": 0, "TRIGGERED": 1, "NEAR": 2}


def guidance_sections(brief: Brief) -> tuple[tuple[str, tuple[str, ...]], ...]:
    guidance = brief.index_guidance
    if guidance is None:
        return ()
    results = []

    def priority(track):
        return min(
            (PLAN_PRIORITY.get(item.to_state, 3) for item in track.transitions),
            default=3,
        )

    for track in sorted(guidance.tracks, key=priority):
        plan, obs = track.plan, track.observation
        term = "短线" if track.horizon == "SHORT" else "波段"
        state, reasons = plan_status_reading(brief, track)
        title = f"{term} · {track.holding_sessions} 会话 · {state}"
        quote = (
            f"分析价 {price_text(guidance.last_price)} 美元"
            if brief.us_equity_calendar
            else f"指数 {price_text(guidance.last_price)} 点"
        )
        lines = [f"{reasons} · {quote} · 行情年龄 {guidance.last_price_age_seconds / 60:g} 分钟"]
        if track.intraday_witness is not None:
            lines.append("持有状态来源于已发行的 15 分钟证据，日栏不替代该证据。")
        if track.candidate_wait_reason and track.candidate_wait_reason != obs.reason:
            lines.append(
                "下一步 "
                + PLAN_REASON_TEXT.get(track.candidate_wait_reason, track.candidate_wait_reason)
            )
        if plan:
            close_label = "全时段日收盘" if plan.equity else "收盘"
            chase = "追价上限" if plan.equity else "指数追价上限"
            price_unit = "美元" if plan.equity else "点"
            lines.append(
                f"{close_label} {plan.trigger.op} {price_text(plan.trigger.price)} · "
                f"距触发 {track.trigger_distance_points:+.3f} {price_unit} / "
                f"{track.trigger_distance_atr:+.2f} ATR · "
                f"{chase} {price_text(plan.max_entry_index_price)}"
            )
            lines.append(
                f"最迟触发 {market_time_text(plan.activation_deadline, brief)} · "
                + (f"持有到期 {obs.due_session}" if obs.due_session else "触发会话计为持有第 1 日")
            )
            if plan.activation_receipt_deadline is not None:
                nominal = market_time_text(plan.activation_nominal_available_at, brief)
                receipt = market_time_text(plan.activation_receipt_deadline, brief)
                lines.append(f"最后一场日栏名义可用 {nominal} · 收件截止 {receipt}")
            lines.append(
                "失效 "
                + "、".join(
                    f"{ {'LOW': '最低', 'HIGH': '最高', 'CLOSE': '收盘'}[c.side] } {c.op} {price_text(c.price)}"
                    for c in plan.invalidations
                )
            )
            if plan.stage_exits:
                lines.append(
                    "阶段退出 "
                    + "、".join(
                        f"{ {'LOW': '最低', 'HIGH': '最高', 'CLOSE': '收盘'}[c.side] } {c.op} {price_text(c.price)}"
                        for c in plan.stage_exits
                    )
                )
            zones = plan.targets
        else:
            zones = tuple(item.zone for item in guidance.target_distances)
        if zones:
            distances = track.current_targets if plan else guidance.target_distances
            distance = next((item for item in distances if item.zone == zones[0]), None)
            text = ("冻结目标 " if plan else "结构参考目标 ") + "、".join(
                f"{price_text(z.low)}–{price_text(z.high)}" for z in zones[:3]
            )
            if distance is not None:
                loc = {"AHEAD": "未达", "IN_ZONE": "已进入", "PASSED": "已越过"}[distance.location]
                text += f" · {loc} · {distance.points:+.3f} 点"
                if distance.atr is not None:
                    text += f" / {distance.atr:+.2f} ATR"
            lines.append(text)
        evidence = plan.confirmation if plan else guidance.confirmation
        if evidence:
            lines.append(
                f"极值至确认 {evidence.extreme_to_confirmation_seconds / 3600:g} 小时 · "
                f"确认指数 {price_text(evidence.confirmation_price)} 点"
            )
        if obs.next_index_price:
            quote = obs.next_index_price
            delay = f"确认后 {(quote.confirmation_to_price_seconds / 3600):g} 小时"
            move = f"{quote.moved_points:+.3f} 点"
            if quote.moved_atr is not None:
                move += f" / {quote.moved_atr:+.2f} ATR"
            lines.append(f"下一可观察指数价 {price_text(quote.price)} 点 · {delay}已走 {move}")
        if track.transitions:
            ordered = sorted(
                track.transitions, key=lambda item: PLAN_PRIORITY.get(item.to_state, 3)
            )
            changes = "、".join(
                f"{item.session} {PLAN_REASON_TEXT.get(item.reason, item.reason)}"
                for item in ordered
            )
            lines.append(f"本次变化 {changes}")
        if guidance.sizing:
            sizing = guidance.sizing
            lines.append(
                f"手工输入 {sizing.inputs.instrument} · 估算最多买 {sizing.buy_limit} 份 · "
                f"输入可卖 {sizing.sell_limit} 份"
            )
        elif guidance.tool_status == "SIZING_INPUT_OUTSIDE_WINDOW":
            lines.append("手工工具输入未生效或已过期")
        else:
            lines.append("执行工具未配置")
        results.append((title, tuple(lines)))
    return tuple(results)


CONTEXT_STATUS_TEXT = {
    "NOT_APPLICABLE": "不适用",
    "MISSING_OPEN": "首栏价格待核",
    "MISSING_BASELINE": "上一收盘证据待核",
    "NOT_DUE": "首栏未到期",
    "DATASET_SCOPE_MISMATCH": "背景文件口径不匹配",
    "AVAILABLE": "可用",
    "NOT_CONFIGURED": "未配置",
    "INPUT_MISSING": "等待数据",
    "PERCENTILE_HISTORY_INSUFFICIENT": "分位样本不足",
    "INSUFFICIENT_HISTORY": "历史不足",
    "INCOMPLETE_HISTORY": "存在行情缺口",
    "REFERENCE_SNAPSHOT_REQUIRED": "等待固定参照快照",
    "REFERENCE_INPUT_UNAVAILABLE": "参照行情不可用",
    "STALE_REFERENCE": "参照行情晚到或过期",
    "SAME_INDEX": "参照与主指数相同",
    "NOT_COMPARABLE": "标的、币种或价格口径不可比",
    "INCOMPLETE_COMMON_SESSIONS": "共同交易日有缺口",
    "CALENDAR_MISMATCH": "交易日历不一致",
    "COVERAGE_UNAVAILABLE": "日历覆盖未提供",
    "INSUFFICIENT_COVERAGE": "覆盖不足",
    "MEMBERSHIP_UNAVAILABLE": "成分名单或行情不足",
    "NO_DAILY_PLAN": "暂无已发行日线预案",
    "PARENT_INACTIVE": "日线预案不可激活",
    "PARENT_RECEIPT_UNAVAILABLE": "日线发行回执待核",
    "PARENT_NOT_VISIBLE": "日线预案当时尚未发行",
    "POLICY_NOT_FROZEN": "旧预案缺少冻结的盘中规则",
    "TRACKING_TIMEFRAME_MISMATCH": "本图周期与预案确认周期不同，不登记触发",
    "RECEIPT_NOT_VISIBLE": "盘中行情尚未收到",
    "BACKGROUND_60M_NOT_READY": "等待可用的 60 分钟背景",
    "PRICE_BASIS_UNVERIFIED": "待核对日线与盘中指数点位",
    "MISSING_15M_SLOT": "15 分钟行情有缺口",
    "EQUITY_PLAN_INTRADAY_OBSERVATION_UNCOVERED": "本次行情未覆盖已发行的盘中见证",
    "EQUITY_PLAN_INTRADAY_PREFIX_REVISED": "本次行情与已发行的盘中见证不符",
    "UNVERIFIED_OHLC_RANGE": "盘中行情缺少可核验的区间高低价",
    "STALE_15M": "15 分钟行情过期",
    "STALE_CROSSING": "触及时的证据晚到",
    "PARENT_INVALIDATED": "日线预案盘中已失效",
    "PARENT_EXPIRED": "已超过日线预案激活期限",
    "TRIGGERED": "指数点位已触发",
    "WAITING": "等待盘中确认",
    "AMBIGUOUS": "同根先后待核",
    "CHASE_LIMIT": "超过指数追价上限",
    "VOLUME_NOT_COMPARABLE": "量能口径不可比",
}


def intraday_track_text(track: IntradayTrack) -> str:
    methods = {"TOUCH": "触价", "CLOSE": "收盘确认", "RETEST": "突破回踩"}
    horizon = "短线" if track.horizon == "SHORT" else "波段"
    threshold = f" · 门槛 {price_text(track.threshold)}" if track.threshold is not None else ""
    period = timeframe_text(track.confirmation_timeframe).removesuffix("线")
    mode = f"{period}{methods[track.selected_method]} · " if track.selected_method else ""
    status = CONTEXT_STATUS_TEXT.get(track.status, PLAN_STATE_TEXT.get(track.status, track.status))
    if track.status.startswith("MISSING_") and track.status.endswith("_SLOT"):
        status = f"{period}行情有缺口"
    if track.status == f"STALE_{track.confirmation_timeframe.upper()}":
        status = f"{period}行情过期"
    if track.status.startswith("BACKGROUND_") and track.status.endswith("_NOT_READY"):
        from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES

        background = timeframe_text(
            BACKGROUND_TIMEFRAMES[track.confirmation_timeframe]
        ).removesuffix("线")
        status = f"等待可用的{background}背景"
    equity = track.lifecycle is not None or track.prior_lifecycle is not None
    if equity:
        status = EQUITY_PLAN_STATE_TEXT.get(track.status, status)
    reading = f"{horizon} · {mode}{status}{threshold}"
    if track.lifecycle is not None:
        observation = track.lifecycle.observation
        if observation.due_session is not None:
            reading += f" · 到期交易日 {observation.due_session}"
        if observation.exit_session is not None:
            reason = PLAN_REASON_TEXT.get(observation.reason, observation.reason)
            reading += f" · {EQUITY_PLAN_REASON_TEXT.get(observation.reason, reason)}"
        elif observation.activation_at is not None and observation.quality != "OK":
            reading += f" · 已触发，后续{CONTEXT_STATUS_TEXT.get(observation.reason, '证据待核')}"
    elif track.prior_lifecycle is not None:
        prior_state = track.prior_lifecycle.lifecycle.observation.state
        label = EQUITY_PLAN_STATE_TEXT.get(prior_state, PLAN_STATE_TEXT[prior_state])
        reading += f" · 最近已发行状态 {label}"
    return reading


def index_context_sections(brief: Brief) -> tuple[tuple[str, tuple[str, ...]], ...]:
    context = brief.index_context
    if context is None:
        return ()

    def label(status):
        return CONTEXT_STATUS_TEXT.get(status, status)

    sections = []
    trend = context.trend
    reference = context.reference
    breadth = context.breadth
    if trend:
        lines = []
        if trend.return_pct is None:
            subject = "标的" if brief.us_equity_calendar else "主指数"
            lines.append(f"{subject}背景 · {label(trend.status)}")
        else:
            lines.append(
                f"{trend.start} 至 {trend.end} · {trend.sessions} 会话收益 {trend.return_pct:+.2f}%"
            )
            if trend.volatility_percentile is not None:
                lines.append(
                    f"日波动历史分位 {trend.volatility_percentile:.1f}% · {trend.prior_windows} 个参考窗口"
                )
            if trend.latest_overnight_gap_pct is not None:
                lines.append(f"最近已观测隔夜跳空 {trend.latest_overnight_gap_pct:+.2f}%")
        if reference and reference.symbol:
            lines.append(
                f"较 {reference.symbol} 的收益差 {reference.spread_pp:+.2f} 个百分点"
                if reference.spread_pp is not None
                else f"参照 {reference.symbol} · {label(reference.status)}"
            )
        if breadth and breadth.members:
            lines.append(
                f"成分上涨 {breadth.rising}/{breadth.comparable} · 可比成分 {breadth.comparable}/{breadth.members} · {label(breadth.status)}"
            )
        elif breadth and (brief.us_equity_calendar or brief.us_native_index_calendar):
            lines.append(f"成分或持仓广度 · {label(breadth.status)}")
        sections.append(("市场背景", tuple(lines)))
    if context.session_gaps:
        names = {
            "NIGHT_FROM_FULL_CLOSE": "夜盘相对上一全时段收盘",
            "NIGHT_FROM_OFFICIAL_CLOSE": "夜盘相对上一常规正式收盘",
            "REGULAR_FROM_OFFICIAL_CLOSE": "常规开盘相对上一常规正式收盘",
        }
        lines = []
        for gap in context.session_gaps:
            text = (
                label(gap.status)
                if gap.gap_pct is None
                else (
                    f"{gap.gap_pct:+.2f}% · 价格证据可核于 {market_time_text(gap.known_at, brief)}"
                )
            )
            lines.append(f"{names[gap.kind]} · {text}")
        sections.append(("分时段跳空", tuple(lines)))
    if context.intraday:
        intraday = context.intraday
        lines = [
            f"60 分钟背景 · {direction_text(intraday.background_bias)}",
            *(intraday_track_text(track) for track in intraday.tracks),
        ]
        if intraday.volume.value is not None:
            lines.append(
                f"同源同槽相对量 {intraday.volume.value:.2f} 倍 · {intraday.volume.sample_days} 日"
            )
        if intraday.volume.phase:
            name = {
                "OVERNIGHT": "夜盘",
                "PRE_MARKET": "盘前",
                "REGULAR": "常规",
                "POST_MARKET": "盘后",
            }.get(intraday.volume.phase, intraday.volume.phase)
            lines.append(
                f"{name}第 {intraday.volume.phase_slot} 槽 · 有效 {intraday.volume.sample_days}/{intraday.volume.eligible_days} 日"
            )
        elif (
            brief.us_native_index_calendar or brief.us_equity_calendar
        ) and intraday.volume.status == "VOLUME_NOT_COMPARABLE":
            lines.append("未提供可比较的标的原生量")
        sections.append(("日线预案盘中跟踪", tuple(lines)))
    if context.wave_constituents:
        labels = {
            "MISSING_ROSTER": "缺窗口当时已知的完整成分",
            "MEMBERSHIP_CHANGED": "成分或成分表来源在两窗之间改变",
            "UNMATCHED_DURATION": "实际交易时长不可比",
            "MIXED_SOURCE": "成分数据来源或量单位混用",
            "INSUFFICIENT_COVERAGE": "可核成分或权重覆盖不足",
        }
        card_titles = {card.scenario_id: card_role(i) for i, card in enumerate(brief.cards)}
        lines = []
        for row in context.wave_constituents:
            breadth = row.method == "LEG_BREADTH"
            title = f"{row.label} 浪同向广度" if breadth else f"浪 {row.label} 成分代理量"
            if row.status == "OBSERVED":
                number = f"{row.value:.1%}" if breadth else f"{row.value:.3g} 倍（不是指数原生量）"
                number += (
                    f" · {row.samples[0].source} · 可核 {market_time_text(row.known_at, brief)}"
                )
            else:
                number = f"不可用 · {labels[row.status]}"
            if row.coverage is not None:
                number += f" · 成分 {row.coverage:.0%} / 权重 {row.weight_coverage:.0%}"
            if row.partial_members:
                number += f" · {row.partial_members} 个成分栏未收完，不计入"
            lines.append(f"{card_titles[row.scenario_id]} · {title} · {number}")
        sections.append(("按浪成分证据", tuple(lines)))
    if context.events:
        lines = []
        for window in context.events:
            horizon = "短线" if window.horizon == "SHORT" else "波段"
            lines.append(
                f"{horizon} {window.start} 至 {window.end} · 调样 {label(window.rebalance_status)} · 业绩 {label(window.earnings_status)}"
            )
            if window.closed_weekdays:
                lines.append("工作日休市 " + "、".join(map(str, window.closed_weekdays)))
            if window.unverified_sessions:
                lines.append("未核发布日 " + "、".join(map(str, window.unverified_sessions)))
            if window.earnings_event_weight is not None:
                lines.append(f"已知业绩披露权重 {window.earnings_event_weight:.1%}")
            for row in window.events:
                kind = (
                    ("ETF 持仓调整" if window.subject_role == "ETF" else "指数调样")
                    if row.kind == "REBALANCE"
                    else "业绩披露"
                )
                lines.append(
                    f"{row.symbol} {kind} · {market_time_text(row.window_timestamp(brief.as_of), brief)}"
                )
        if next_open := context.events[0].next_open_at:
            lines.append(f"下次开市 {market_time_text(next_open, brief)}")
        sections.append(("持有期已知事件", tuple(lines)))
    if context.known_us_halts:
        sections.append(
            (
                "已核实停复牌",
                tuple(
                    f"{market_time_text(row.halt.effective_at, brief)} 至 {market_time_text(row.resume.effective_at, brief)}"
                    f" · {row.halt.feed} · 状态实收 {market_time_text(row.known_at, brief)}"
                    for row in context.known_us_halts
                ),
            )
        )
    return tuple(sections)
