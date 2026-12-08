from collections.abc import Sequence
from datetime import date

from elliottwaver.config import AnalysisConfig
from elliottwaver.data.resample import weekly_bars
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.brief import BriefAnchor
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle


def select_anchors(
    bundle: MarketDataBundle,
    request: AnalysisRequest,
    config: AnalysisConfig,
) -> tuple[tuple[date, ...], tuple[str, ...]]:
    anchors, warnings = select_anchor_details(bundle, request, config)
    return tuple(sorted({item.date for item in anchors})), warnings


def select_anchor_details(
    bundle: MarketDataBundle, request: AnalysisRequest, config: AnalysisConfig
) -> tuple[tuple[BriefAnchor, ...], tuple[str, ...]]:
    bars = bundle.bars
    if request.anchor_at:
        match = next(
            (
                bar
                for bar in bars
                if bar.start_at == request.anchor_at and bar.usable_at <= request.as_of
            ),
            None,
        )
        if match is None:
            from elliottwaver.errors import InputError

            raise InputError("Explicit anchor timestamp must identify an available bar start")
        return (
            BriefAnchor(
                date=match.session_date,
                at=match.start_at,
                origin="EXPLICIT",
            ),
        ), ()
    if request.anchor:
        if request.anchor not in {b.session_date for b in bars}:
            from elliottwaver.errors import InputError

            raise InputError("Explicit anchor must identify an available bar")
        return (BriefAnchor(date=request.anchor, origin="EXPLICIT"),), ()
    earliest = max(0, len(bars) - config.max_analysis_bars)
    if request.start:
        earliest = max(
            earliest,
            next((i for i, b in enumerate(bars) if b.session_date >= request.start), len(bars) - 1),
        )
    background_raw = ()
    if bundle.timeframe == "1d":
        background = weekly_bars(bars, bundle.sessions, week_start=bundle.instrument.week_start)
        background_raw = weekly_bars(
            bundle.raw_bars, bundle.sessions, week_start=bundle.instrument.week_start
        )
    elif bundle.timeframe == "1w":
        background = weekly_bars(bundle.daily_context, bundle.sessions, monthly=True)
        background_raw = weekly_bars(bundle.raw_daily_context, bundle.sessions, monthly=True)
    elif bundle.timeframe.endswith("m"):
        background = bundle.auxiliary or bundle.daily_context
        background_raw = bundle.auxiliary or bundle.raw_daily_context
    else:
        background = bundle.daily_context
        background_raw = bundle.raw_daily_context
    from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES

    background_label = BACKGROUND_TIMEFRAMES.get(
        bundle.timeframe, {"1w": "1mo"}.get(bundle.timeframe, "1d")
    )
    eligible: dict[str, list[BriefAnchor]] = {"LOW": [], "HIGH": []}
    live = request.evidence_as_of is not None
    if live:
        from elliottwaver.data.periods import available_pairs

        pairs = available_pairs(
            background, background_raw, request.as_of, observed_by=request.evidence_as_of
        )
        background, background_raw = zip(*pairs, strict=True) if pairs else ((), ())
    if len(background) >= 15:
        zz = extract(
            background,
            calculate(background).atr,
            config.macro_scale,
            bundle.instrument.tick_size,
            receipt_bars=background_raw if live else None,
        )
        for pivot in zz.confirmed:
            if pivot.confirmed_at is None or pivot.confirmed_at > request.knowledge_cutoff:
                continue
            week = background[pivot.index]
            group = [b for b in bars if b.start_at < week.end_at and b.end_at > week.start_at]
            if not group:
                continue
            daily = (
                min(group, key=lambda b: b.low)
                if pivot.kind == "LOW"
                else max(group, key=lambda b: b.high)
            )
            index = next(i for i, b in enumerate(bars) if b.start_at == daily.start_at)
            age = len(bars) - 1 - index
            if index >= earliest and config.min_anchor_bars <= age <= config.max_analysis_bars:
                eligible[pivot.kind].append(
                    BriefAnchor(
                        date=daily.session_date,
                        at=daily.start_at,
                        origin="MACRO_LOW" if pivot.kind == "LOW" else "MACRO_HIGH",
                        background_timeframe=background_label,
                        confirmed_at=pivot.confirmed_at,
                    )
                )
    limit = max(1, config.max_anchors // 2)

    def choose(items: list[BriefAnchor]) -> list[BriefAnchor]:
        if len(items) <= limit:
            return items
        if config.anchor_mode == "spread":
            if limit == 1:
                return items[-1:]
            step = (len(items) - 1) / (limit - 1)
            return [items[round(index * step)] for index in range(limit)]
        return items[-limit:]

    anchors = choose(eligible["LOW"]) + choose(eligible["HIGH"])
    if anchors:
        days = sorted({anchor.date for anchor in anchors})[: config.max_anchors]
        return tuple(
            sorted(
                {anchor for anchor in anchors if anchor.date in days},
                key=lambda anchor: (anchor.date, anchor.origin, anchor.confirmed_at),
            )
        ), ()
    date_window = request.window_policy == "us-trading-dates-v1"
    fallback = earliest if date_window else max(earliest, len(bars) - 252)
    description = "指定交易日窗口" if date_window else "明确标记的252根K线窗口"
    return (
        BriefAnchor(
            date=bars[fallback].session_date,
            at=bars[fallback].start_at,
            origin="FALLBACK",
        ),
    ), (f"ANCHOR_FALLBACK: 未找到已确认的合格背景周期锚点，使用{description}",)


def require_history(bars: Sequence[Bar], minimum: int = 60) -> None:
    if len(bars) < minimum:
        from elliottwaver.errors import DataError

        raise DataError(f"At least {minimum} completed bars are required, received {len(bars)}")
