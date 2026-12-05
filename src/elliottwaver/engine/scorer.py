"""Observable fit and evidence coverage, never a claimed success probability."""

import math
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, NamedTuple, cast

import numpy as np

from elliottwaver.config import ScoringProfile
from elliottwaver.engine.indicators import Indicators
from elliottwaver.engine.matcher import Candidate
from elliottwaver.schemas.market import Bar
from elliottwaver.schemas.wave import ScoreBreakdown, ScoreEvidence, WaveScenario


def fibonacci_fit(
    ratio: float, preferred: tuple[float, ...], sigma: float, secondary: tuple[float, ...] = ()
) -> float:
    if sigma <= 0 or not preferred:
        raise ValueError("positive sigma and preferred ratios required")
    return max(
        weight * math.exp(-((ratio - target) ** 2) / (2 * sigma**2))
        for values, weight in ((preferred, 1.0), (secondary, 0.7))
        for target in values
    )


def _volume_mean(bars: Sequence[Bar]) -> float:
    values = [bar.volume for bar in bars]
    # Retain the established mean arithmetic for complete native series.
    if not values:
        return 0.0
    return float(np.mean(values)) if all(v is not None and v > 0 for v in values) else math.nan


class ScoringRanges:
    """Bounded, exact range statistics for one immutable analysis prefix."""

    def __init__(self, bars: tuple[Bar, ...], indicators: Indicators, limit: int = 2048):
        self.bars = bars
        self.indicators = indicators
        self._dif = indicators.dif.copy()
        self._volume: OrderedDict[tuple[int, int], float] = OrderedDict()
        self._peaks: OrderedDict[tuple[int, int, int], float] = OrderedDict()
        self._limit = max(0, limit)

    def _remember(self, cache, key, value):
        if self._limit:
            cache[key] = value
            if len(cache) > self._limit:
                cache.popitem(last=False)
        return value

    def mean_volume(self, span: slice) -> float:
        key = span.start, span.stop
        if (stored := self._volume.get(key)) is not None:
            self._volume.move_to_end(key)
            return stored
        values = self.bars[span]
        # Do not substitute prefix subtraction for the original mean. An
        # ulp can move correction volume through the scored 0.85 boundary.
        result = _volume_mean(values)
        return self._remember(self._volume, key, result)

    def peak(self, span: slice, direction: int) -> float:
        key = span.start, span.stop, direction
        if (stored := self._peaks.get(key)) is not None:
            self._peaks.move_to_end(key)
            return stored
        return self._remember(self._peaks, key, max(direction * self._dif[span]))


class _EvidenceRow(NamedTuple):
    feature: str
    group: str
    weight: float
    value: float | None
    fit: float
    status: Literal["AVAILABLE", "UNAVAILABLE", "NOT_APPLICABLE"]
    explanation: str

    def materialize(self) -> ScoreEvidence:
        return ScoreEvidence(**self._asdict())


@dataclass(frozen=True, slots=True)
class ScoreDraft:
    quality_score: float
    fit_score: float
    coverage: float
    evidence: tuple[_EvidenceRow, ...]

    def materialize(self) -> ScoreBreakdown:
        return ScoreBreakdown(
            quality_score=self.quality_score,
            fit_score=self.fit_score,
            coverage=self.coverage,
            evidence=tuple(row.materialize() for row in self.evidence),
        )


def _score(
    candidate: Candidate,
    bars: Sequence[Bar],
    indicators: Indicators,
    *,
    volume_comparable: bool,
    profile: ScoringProfile = "ew_score_v2",
    subwave_fit: float | None = None,
    ranges: ScoringRanges | None = None,
    draft: bool = False,
    impulse_alternation: bool = True,
) -> ScoreBreakdown | ScoreDraft:
    if profile not in {"ew_score_v1", "ew_score_v2"}:
        raise ValueError(f"Unsupported scoring profile: {profile}")
    points = candidate.points
    q = [candidate.direction * p.price for p in points]
    evidence: list[ScoreEvidence | _EvidenceRow] = []
    if ranges is not None and (ranges.bars is not bars or ranges.indicators is not indicators):
        raise ValueError("scoring ranges do not match the current analysis prefix")

    def add(feature, group, weight, value, fit, explanation, *, applicable=True):
        status = (
            "NOT_APPLICABLE" if not applicable else "UNAVAILABLE" if value is None else "AVAILABLE"
        )
        bounded_fit = min(1, max(0, fit))
        if draft:
            row = _EvidenceRow(
                feature, group, float(weight), value, float(bounded_fit), status, explanation
            )
            # Rejected candidates still must surface a non-finite calculation.
            if value is not None and not math.isfinite(value):
                row.materialize()
            evidence.append(row)
        else:
            evidence.append(
                ScoreEvidence(
                    feature=feature,
                    group=group,
                    weight=weight,
                    value=value,
                    fit=bounded_fit,
                    status=status,
                    explanation=explanation,
                )
            )

    def segment(j: int):
        end = len(bars) - 1 if candidate.developing and j == len(points) - 1 else points[j].index
        return slice(points[j - 1].index + 1, end + 1)

    def mean_volume(j: int) -> float:
        span = segment(j)
        if ranges is not None:
            return ranges.mean_volume(span)
        data = bars[span]
        # Classic drafts verify positive source volume. Keep the legacy estimator
        # unchanged so archived model and replay identities retain their meaning.
        return (
            float(np.mean(np.asarray([bar.volume for bar in data], dtype=float))) if data else 0.0
        )

    def peak(j: int) -> float:
        span = segment(j)
        if ranges is not None:
            return ranges.peak(span, candidate.direction)
        return max(candidate.direction * indicators.dif[span])

    ratios: list[
        tuple[str, float, tuple[float, ...], float, tuple[float, ...], float | None, str]
    ] = []
    impulse_like = candidate.template.name in {"IMPULSE", "DIAGONAL"}
    l1 = q[1] - q[0]
    if len(q) >= 3:
        ratios.append(
            (
                "retracement_2_or_B",
                (q[1] - q[2]) / l1,
                (0.5, 0.618),
                0.06,
                (0.382, 0.786),
                None,
                "",
            )
        )
    if len(q) >= 4:
        targets = (1.618, 2.618) if impulse_like else (1.0, 1.618)
        secondary = (1.382, 2.0, 4.236) if impulse_like else (0.618, 1.272)
        ratios.append(
            (
                "extension_3_or_C",
                (q[3] - q[2]) / l1,
                targets,
                0.15 if impulse_like else 0.10,
                secondary,
                None,
                "",
            )
        )
    if len(q) >= 5:
        ratios.append(
            (
                "retracement_4",
                (q[3] - q[4]) / (q[3] - q[2]),
                (0.382,),
                0.05,
                (0.236, 0.5),
                None,
                "",
            )
        )
    if len(q) >= 6 and impulse_like:
        # Keep the original fifth-wave formula selectable; v2 explicitly uses
        # the broader best-of-two policy rather than silently replacing v1.
        w5 = q[5] - q[4]
        w5_w1 = w5 / l1
        w5_w3 = w5 / (q[3] - q[2])
        if profile == "ew_score_v1":
            w1_targets, sigma, w1_secondary = (1.0, 0.618), 0.10, (1.618,)
            ratio, basis = w5_w1, "浪1"
            fit = fibonacci_fit(ratio, w1_targets, sigma, w1_secondary)
            explanation = f"实测比例 {ratio:.3f}（相对浪1）"
        else:
            w1_targets, sigma, w1_secondary = (0.618, 1.0, 1.618, 2.618), 0.15, (0.382, 4.236)
            w1_fit = fibonacci_fit(w5_w1, w1_targets, sigma, w1_secondary)
            w3_fit = fibonacci_fit(w5_w3, (0.618, 1.0, 1.618), sigma, (0.382, 2.618))
            if w1_fit >= w3_fit:
                ratio, fit, basis = w5_w1, w1_fit, "浪1"
            else:
                ratio, fit, basis = w5_w3, w3_fit, "浪3"
            explanation = f"实测比例 {ratio:.3f}（相对{basis}；浪1={w5_w1:.3f}，浪3={w5_w3:.3f}）"
        ratios.append(
            (
                "extension_5",
                ratio,
                w1_targets,
                sigma,
                w1_secondary,
                fit,
                explanation,
            )
        )
    for i, (name, ratio, targets, sigma, secondary, fit_override, explanation) in enumerate(ratios):
        tentative = candidate.developing and i == len(ratios) - 1
        fit = (
            fit_override
            if fit_override is not None
            else fibonacci_fit(ratio, targets, sigma, secondary)
        )
        text = explanation or f"实测比例 {ratio:.3f}"
        add(
            name,
            "fibonacci",
            40 / len(ratios),
            ratio,
            fit * (0.8 if tentative else 1),
            text + ("；进行中端点暂定，贡献折减20%" if tentative else ""),
        )

    impulse = impulse_like
    if impulse and len(points) >= 4:
        p1 = peak(1)
        p3 = peak(3)
        fit = float(p3 >= p1)
        add(
            "wave3_momentum",
            "momentum_volume",
            10,
            float(p3),
            fit,
            "截至分析时点浪3的有向DIF峰值与浪1比较",
        )
    if impulse and len(points) >= 6:
        p3 = peak(3)
        p5 = peak(5)
        applicable = q[5] > q[3]
        add(
            "wave5_divergence",
            "momentum_volume",
            10,
            float(p5),
            float(p5 < p3),
            "价格越过浪3后比较浪5与浪3的DIF峰值",
            applicable=applicable,
        )
    correction_ratios = []
    if volume_comparable:
        for j in (2, 4):
            if j < len(points):
                base = mean_volume(j - 1)
                if base > 0 and math.isfinite(base):
                    correction = mean_volume(j)
                    if math.isfinite(correction):
                        correction_ratios.append(correction / base)
    vr = float(np.mean(correction_ratios)) if correction_ratios else None
    add(
        "correction_volume",
        "momentum_volume",
        5,
        vr,
        float(vr <= 0.85) if vr is not None else 0,
        "调整段平均量与前一推动段比较；缺少可靠跨公司行为量口径时不评分",
    )

    if impulse and len(points) >= 5:
        if ranges is None or (candidate.template.name == "IMPULSE" and impulse_alternation):
            r2, r4 = (q[1] - q[2]) / l1, (q[3] - q[4]) / (q[3] - q[2])
            t2, t4 = points[2].index - points[1].index, points[4].index - points[3].index
            alternate = (r2 > 0.5 and r4 < 0.382 and t4 > t2) or (
                r4 > 0.5 and r2 < 0.382 and t2 > t4
            )
            add(
                "alternation",
                "guidelines",
                10,
                abs(r2 - r4),
                float(alternate),
                "深浅回撤与耗时交替",
            )
        x1, x2, x3, x4 = [p.index for p in points[1:5]]
        slope = (q[3] - q[1]) / (x3 - x1)
        expected = q[2] + slope * (x4 - x2)
        atr = max(float(indicators.atr[x4]), 1e-12)
        distance = abs(q[4] - expected) / atr
        add(
            "channel_4",
            "guidelines",
            10,
            distance,
            math.exp(-0.5 * distance**2),
            "P1-P3平行过P2的通道，用未参与拟合的P4验证",
        )
    if subwave_fit is None:
        add(
            "subwave_structure",
            "subwaves",
            15,
            None,
            0,
            "次级模板尚未认证；不以5/9笔数代替内部结构证明",
        )
    else:
        add(
            "subwave_structure",
            "subwaves",
            15,
            subwave_fit,
            subwave_fit,
            "子浪规则认证拟合；仅对通过硬规则的子结构计分",
        )
    expected = sum(e.weight for e in evidence if e.status != "NOT_APPLICABLE")
    available = sum(e.weight for e in evidence if e.status == "AVAILABLE")
    contribution = sum(e.weight * e.fit for e in evidence if e.status == "AVAILABLE")
    quality = min(100, 100 * contribution / expected) if expected else 0
    fit = min(100, 100 * contribution / available) if available else 0
    coverage = min(1, available / expected) if expected else 0
    if draft:
        return ScoreDraft(quality, fit, coverage, tuple(cast(list[_EvidenceRow], evidence)))
    return ScoreBreakdown(
        quality_score=quality, fit_score=fit, coverage=coverage, evidence=evidence
    )


def score(
    candidate: Candidate,
    bars: Sequence[Bar],
    indicators: Indicators,
    *,
    volume_comparable: bool,
    profile: ScoringProfile = "ew_score_v2",
    subwave_fit: float | None = None,
) -> ScoreBreakdown:
    return cast(
        ScoreBreakdown,
        _score(
            candidate,
            bars,
            indicators,
            volume_comparable=volume_comparable,
            profile=profile,
            subwave_fit=subwave_fit,
        ),
    )


def score_draft(
    candidate: Candidate,
    ranges: ScoringRanges,
    *,
    volume_comparable: bool,
    profile: ScoringProfile,
    subwave_fit: float | None,
    impulse_alternation: bool = True,
) -> ScoreDraft:
    return cast(
        ScoreDraft,
        _score(
            candidate,
            ranges.bars,
            ranges.indicators,
            volume_comparable=volume_comparable,
            profile=profile,
            subwave_fit=subwave_fit,
            ranges=ranges,
            draft=True,
            impulse_alternation=impulse_alternation,
        ),
    )


def weight_scenarios(
    scenarios: Sequence[WaveScenario], temperature: float, top_k: int
) -> tuple[tuple[WaveScenario, ...], float]:
    if temperature <= 0 or top_k < 1:
        raise ValueError("positive temperature and top_k required")
    ordered = sorted(
        scenarios, key=lambda s: (-s.score.ranking_score, -s.score.coverage, s.scenario_id)
    )
    if not ordered:
        return (), 0
    maximum = ordered[0].score.ranking_score
    values = [math.exp((s.score.ranking_score - maximum) / temperature) for s in ordered]
    total = sum(values)
    weighted = [
        s.model_copy(update={"relative_weight": v / total})
        for s, v in zip(ordered, values, strict=True)
    ]
    displayed = tuple(weighted[:top_k])
    return displayed, max(0, 1 - sum(s.relative_weight for s in displayed))
