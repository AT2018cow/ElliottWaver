"""Render a canonical result; never recompute wave labels or scores."""

import html
import io
import os
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

from elliottwaver.engine.classical_guidance import channel_price
from elliottwaver.engine.indicators import calculate
from elliottwaver.errors import ExportError
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.visualization.brief_text import (
    alternation_lines,
    appearance_lines,
    candidate_title,
    classical_channel_lines,
    compound_stage_lines,
    correction_ratio_lines,
    degree_text,
    guideline_target_lines,
    impulse_detail_sections,
    impulse_detail_summary,
    retracement_lines,
    triangle_thrust_lines,
    wave_character_lines,
    wave_multiple_lines,
    wave_timing_lines,
    zigzag_ambiguity_lines,
)

PLOTLY_RENDER_VERSION = "plotly-v2"


def bar_label(bar, result):
    if result.timeframe.endswith("m"):
        return bar.start_at.astimezone(ZoneInfo(result.instrument.timezone)).strftime("%m-%d %H:%M")
    return str(bar.session_date)


def _chart_scenario_title(scenario):
    if scenario.structure is not None and scenario.structure.version == "classical_structure_v1":
        return f"{candidate_title(scenario)} · {degree_text(scenario)}"
    return scenario.stage


def guideline_traces(scenario, bars):
    """Sample archived lines on the same ordinal price chart in both renderers."""
    evidence = scenario.classical_guidance
    if not evidence:
        return
    occupied = set()
    for channel in evidence.channels:
        start = max(channel.left.bar_index, channel.right.bar_index)
        if channel.parallel is not None:
            start = max(start, channel.parallel.bar_index)
        if channel.phase_start is not None:
            start = max(start, channel.phase_start.bar_index)
        start = next(
            (
                index
                for index in range(start, len(bars))
                if bars[index].usable_at >= channel.known_at
            ),
            len(bars),
        )
        # Lines with identical anchors/geometry need only one trace, even if
        # another reference leg asks to draw the same baseline again.
        for parallel in (False, True) if channel.parallel else (False,):
            key = (
                channel.axis,
                channel.left.bar_id,
                channel.right.bar_id,
                channel.parallel.bar_id if parallel else None,
                start,
            )
            if key in occupied:
                continue
            occupied.add(key)
            data = [
                (index, channel_price(channel, index, parallel=parallel))
                for index in range(start, len(bars))
            ]
            data = [(index, price) for index, price in data if price is not None]
            if not data:
                continue
            positions, prices = zip(*data, strict=True)
            label = (
                f"{channel.clause} {channel.role} "
                f"{'半对数' if channel.axis == 'LOG' else '线性'}"
                f"{' 平行轨' if parallel else ''}"
            )
            yield label, positions, prices, channel.known_at


def guideline_apices(scenario, *, last: int, future: float, cutoff):
    evidence = scenario.classical_guidance
    if evidence is not None:
        yield from (
            apex
            for apex in evidence.triangle_apices
            if apex.observed_through_bar == last
            and apex.known_at <= cutoff
            and last < apex.bar_index <= future
        )


def build_plotly(result: AnalysisResult, bundle: MarketDataBundle):
    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
    except ImportError as exc:
        raise ExportError(
            "Plotly is unavailable; install project dependencies or use --renderer svg"
        ) from exc
    bars = bundle.bars
    indicators = calculate(bars)
    x = list(range(len(bars)))
    future = len(bars) + max(
        (p.reference_bars for s in result.scenarios for p in s.projected_path), default=25
    )
    fig = make_subplots(
        rows=3, cols=1, shared_xaxes=True, row_heights=[0.65, 0.15, 0.20], vertical_spacing=0.035
    )
    trusted = [
        i
        for i, (bar, raw) in enumerate(zip(bars, bundle.raw_bars, strict=True))
        if bar.range_source == raw.range_source == "OHLC"
    ]
    fig.add_trace(
        go.Candlestick(
            x=trusted,
            open=[bars[i].open for i in trusted],
            high=[bars[i].high for i in trusted],
            low=[bars[i].low for i in trusted],
            close=[bars[i].close for i in trusted],
            name="OHLC",
            text=[
                f"{bar_label(b, result)} · {b.start_at.isoformat()} → {b.end_at.isoformat()}"
                for i in trusted
                for b in (bars[i],)
            ],
        ),
        row=1,
        col=1,
    )
    if len(trusted) != len(bars):
        missing = sorted(set(x) - set(trusted))
        fig.add_trace(
            go.Scatter(
                x=missing, y=[bars[i].close for i in missing], name="Close only", mode="markers"
            ),
            row=1,
            col=1,
        )
    fig.add_trace(
        go.Bar(x=x, y=[b.volume for b in bars], name="Volume", marker_color="#8295b1"), row=2, col=1
    )
    for values, name in ((indicators.dif, "DIF"), (indicators.dea, "DEA")):
        fig.add_trace(go.Scatter(x=x, y=values, name=name, mode="lines"), row=3, col=1)
    fig.add_trace(go.Bar(x=x, y=indicators.histogram, name="MACD histogram"), row=3, col=1)
    base_count = len(fig.data)
    trace_groups, shape_groups = [], []
    for i, scenario in enumerate(result.scenarios):
        indices = []
        waves = scenario.completed_waves
        fig.add_trace(
            go.Scatter(
                x=[w.pivot.index for w in waves],
                y=[w.pivot.price for w in waves],
                text=[f"({w.label})" for w in waves],
                mode="lines+markers+text",
                textposition="top center",
                line={"color": "#3d83d9", "width": 3},
                customdata=[[str(w.pivot.extreme_at), str(w.pivot.confirmed_at)] for w in waves],
                hovertemplate="%{text}<br>extreme=%{customdata[0]}<br>confirmed=%{customdata[1]}<extra></extra>",
                visible=i == 0,
                name=_chart_scenario_title(scenario),
            ),
            row=1,
            col=1,
        )
        indices.append(len(fig.data) - 1)
        tip = scenario.developing_tip
        fig.add_trace(
            go.Scatter(
                x=[waves[-1].pivot.index, tip.index],
                y=[waves[-1].pivot.price, tip.price],
                mode="lines+markers",
                line={"dash": "dash", "color": "#bf883c"},
                name="Developing (unconfirmed)",
                visible=i == 0,
            ),
            row=1,
            col=1,
        )
        indices.append(len(fig.data) - 1)
        if scenario.projected_path:
            point = scenario.projected_path[0]
            fig.add_trace(
                go.Scatter(
                    x=[len(bars) - 1, len(bars) - 1 + point.reference_bars],
                    y=[result.latest_price, point.target_price],
                    mode="lines+markers",
                    line={"dash": "dot", "color": "#4ab58c"},
                    name="Conditional reference path",
                    visible=i == 0,
                ),
                row=1,
                col=1,
            )
            indices.append(len(fig.data) - 1)
        for label, px, py, known in guideline_traces(scenario, bars):
            fig.add_trace(
                go.Scatter(
                    x=px,
                    y=py,
                    mode="lines+markers" if len(px) == 1 else "lines",
                    name=label,
                    line={"color": "#9b7dba", "dash": "dot", "width": 1},
                    meta=known.isoformat(),
                    hovertemplate="%{y:.2f}<br>可见 %{meta}<extra></extra>",
                    visible=i == 0,
                ),
                row=1,
                col=1,
            )
            indices.append(len(fig.data) - 1)
        for apex in guideline_apices(
            scenario,
            last=len(bars) - 1,
            future=future,
            cutoff=result.evidence_as_of or result.as_of,
        ):
            fig.add_trace(
                go.Scatter(
                    x=[apex.bar_index],
                    y=[apex.price],
                    mode="markers",
                    marker={"color": "#9b7dba", "size": 10, "symbol": "diamond-open"},
                    meta=apex.known_at.isoformat(),
                    name=f"G11 轨交点 ({apex.price_axis})",
                    hovertemplate="栏位 %{x:.2f}<br>几何价 %{y:.2f}<br>可见 %{meta}<extra></extra>",
                    visible=i == 0,
                ),
                row=1,
                col=1,
            )
            indices.append(len(fig.data) - 1)
        shapes = []
        for condition in scenario.conditions:
            shapes.append(
                dict(
                    type="line",
                    xref="x",
                    yref="y",
                    x0=waves[0].pivot.index,
                    x1=future,
                    y0=condition.price,
                    y1=condition.price,
                    line=dict(
                        color="#ce5362" if condition.kind == "INVALIDATION" else "#578ea7",
                        dash="dash",
                    ),
                )
            )
        for zone in scenario.target_zones:
            shapes.append(
                dict(
                    type="rect",
                    xref="x",
                    yref="y",
                    x0=len(bars) - 1,
                    x1=future,
                    y0=zone.low,
                    y1=zone.high,
                    fillcolor="rgba(62,172,129,0.16)",
                    line=dict(width=0),
                )
            )
        trace_groups.append(indices)
        shape_groups.append(shapes)
    buttons = []
    for scenario, group, shapes in zip(result.scenarios, trace_groups, shape_groups, strict=True):
        buttons.append(
            dict(
                label=f"{_chart_scenario_title(scenario)} | quality {scenario.score.quality_score:.0f}",
                method="update",
                args=[
                    {"visible": [i < base_count or i in group for i in range(len(fig.data))]},
                    {"shapes": shapes},
                ],
            )
        )
    ticks = list(range(0, len(bars), max(1, len(bars) // 10)))
    fig.update_layout(
        title={
            "text": (
                f"{result.instrument.canonical_symbol} · {result.timeframe} · "
                f"{result.market_asof} · {result.feed} · {result.adjustment} · "
                f"{bundle.provenance.provider}"
            ),
            "subtitle": {
                "text": f"数据模式 {result.mode} · 决策截止 {result.as_of.isoformat()}",
            },
        },
        template="plotly_white",
        height=900,
        xaxis_rangeslider_visible=False,
        shapes=shape_groups[0] if shape_groups else [],
        updatemenus=[dict(buttons=buttons, x=0, y=1.06, direction="down")] if buttons else [],
        legend=dict(orientation="h", y=-0.10),
        margin=dict(t=145, b=90),
    )
    fig.update_xaxes(
        range=[max(0, len(bars) - 600), future],
        tickvals=ticks,
        ticktext=[bar_label(bars[i], result) for i in ticks],
    )
    fig.update_xaxes(title_text="K-line index (future bar offsets are illustrative)", row=3, col=1)
    return fig


def svg_chart(result: AnalysisResult, bundle: MarketDataBundle, scenario_index=0, *, png=False):
    os.environ.setdefault("MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "elliottwaver-mpl"))
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    bars = bundle.bars
    indicators = calculate(bars)
    first = max(0, len(bars) - 600)
    fig, axes = plt.subplots(
        3, 1, figsize=(14, 9), sharex=True, gridspec_kw={"height_ratios": [6.5, 1.5, 2]}
    )
    for i in range(first, len(bars)):
        bar = bars[i]
        color = "#27896e" if bar.close >= bar.open else "#c55864"
        if bar.range_source != "OHLC" or bundle.raw_bars[i].range_source != "OHLC":
            axes[0].scatter(i, bar.close, color="#777777", s=10)
            if bar.volume is not None:
                axes[1].bar(i, bar.volume, color="#777777", width=0.7)
            continue
        axes[0].vlines(i, bar.low, bar.high, color=color, linewidth=0.8)
        axes[0].add_patch(
            Rectangle(
                (i - 0.32, min(bar.open, bar.close)),
                0.64,
                max(abs(bar.close - bar.open), 0.005),
                color=color,
            )
        )
        if bar.volume is not None:
            axes[1].bar(i, bar.volume, color=color, width=0.7)
    x = list(range(first, len(bars)))
    axes[2].plot(x, indicators.dif[first:], label="DIF")
    axes[2].plot(x, indicators.dea[first:], label="DEA")
    axes[2].bar(x, indicators.histogram[first:], alpha=0.35)
    future = len(bars) + 25
    if result.scenarios:
        scenario = result.scenarios[scenario_index]
        waves = scenario.completed_waves
        axes[0].plot(
            [w.pivot.index for w in waves],
            [w.pivot.price for w in waves],
            "o-",
            color="#397eca",
            linewidth=2,
        )
        for wave in waves:
            axes[0].annotate(
                f"({wave.label})",
                (wave.pivot.index, wave.pivot.price),
                xytext=(0, 8),
                textcoords="offset points",
            )
        tip = scenario.developing_tip
        axes[0].plot(
            [waves[-1].pivot.index, tip.index],
            [waves[-1].pivot.price, tip.price],
            "--o",
            color="#b98137",
        )
        for _label, px, py, _known in guideline_traces(scenario, bars):
            axes[0].plot(
                px,
                py,
                color="#9b7dba",
                linestyle=":",
                linewidth=1,
                marker="." if len(px) == 1 else None,
            )
        for condition in scenario.conditions:
            axes[0].axhline(
                condition.price,
                linestyle=":",
                color="#c95d64" if condition.kind == "INVALIDATION" else "#6c8f9a",
                alpha=0.7,
            )
        for zone in scenario.target_zones:
            axes[0].fill_between(
                [len(bars) - 1, future], zone.low, zone.high, color="#6ec59c", alpha=0.25
            )
        if scenario.projected_path:
            point = scenario.projected_path[0]
            future = max(future, len(bars) - 1 + point.reference_bars)
            axes[0].plot(
                [len(bars) - 1, len(bars) - 1 + point.reference_bars],
                [result.latest_price, point.target_price],
                ":",
                color="#379e78",
            )
        for apex in guideline_apices(
            scenario,
            last=len(bars) - 1,
            future=future,
            cutoff=result.evidence_as_of or result.as_of,
        ):
            axes[0].scatter(
                [apex.bar_index],
                [apex.price],
                marker="D",
                facecolors="none",
                edgecolors="#9b7dba",
                gid=f"g11-apex-{apex.price_axis.lower()}",
            )
    for axis in axes:
        axis.grid(alpha=0.15)
    axes[0].set_title(
        f"{result.instrument.canonical_symbol} | {bundle.provenance.provider} | {result.market_asof} | {result.status}"
    )
    axes[1].set_ylabel("Volume")
    axes[2].legend(loc="upper left")
    ticks = list(range(first, len(bars), max(1, (len(bars) - first) // 8)))
    axes[2].set_xticks(ticks, [bar_label(bars[i], result) for i in ticks], rotation=25, ha="right")
    axes[2].set_xlabel("K-line index; dotted path is conditional, not calibrated")
    axes[0].set_xlim(first - 1, future)
    fig.tight_layout()
    stream = io.BytesIO()
    try:
        with matplotlib.rc_context({"svg.hashsalt": f"{result.result_digest}:{scenario_index}"}):
            fig.savefig(
                stream, format="png" if png else "svg", metadata={"Date": None} if not png else None
            )
    finally:
        plt.close(fig)
    return stream.getvalue()


def render_html(result: AnalysisResult, bundle: MarketDataBundle, renderer="plotly") -> str:
    notice = ""
    if evidence := zigzag_ambiguity_lines(result):
        details = "".join(f"<li>{html.escape(line)}</li>" for line in evidence)
        notice = f"<details><summary>同根双向歧义</summary><ul>{details}</ul></details>\n"
    if stages := compound_stage_lines(result):
        details = "".join(f"<li>{html.escape(line)}</li>" for line in stages)
        notice += f"<details><summary>复合调整阶段</summary><ul>{details}</ul></details>\n"
    if summary := impulse_detail_summary(result):
        notice += f"<p>{html.escape(summary)}</p>\n"
        for title, items in impulse_detail_sections(result):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in items)
            notice += (
                f"<details><summary>{html.escape(title)}</summary><ul>{details}</ul></details>\n"
            )
    for scenario in result.scenarios:
        title = html.escape(candidate_title(scenario))
        if retracements := retracement_lines(scenario.classical_guidance):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in retracements)
            notice += (
                f"<details><summary>{title} · 回撤区域参考</summary><ul>{details}</ul></details>\n"
            )
        if alternation := alternation_lines(scenario.classical_guidance):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in alternation)
            notice += (
                f"<details><summary>{title} · 交替观察</summary><ul>{details}</ul></details>\n"
            )
        if appearance := appearance_lines(
            scenario.classical_guidance, scenario.score.appearance_rank_bonus
        ):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in appearance)
            notice += (
                f"<details><summary>{title} · 浪级协调性</summary><ul>{details}</ul></details>\n"
            )
        if evidence := guideline_target_lines(scenario.classical_guidance) + correction_ratio_lines(
            scenario.classical_guidance
        ):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in evidence)
            notice += (
                f"<details><summary>{title} · 条件比例参考</summary><ul>{details}</ul></details>\n"
            )
        if scenario.classical_guidance and (
            multiples := wave_multiple_lines(scenario.classical_guidance.multiples)
        ):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in multiples)
            notice += f"<details><summary>{title} · 已完结浪段比例对照</summary><ul>{details}</ul></details>\n"
        if evidence := classical_channel_lines(scenario.classical_guidance, result.instrument):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in evidence)
            notice += (
                f"<details><summary>{title} · 越轨观察</summary><ul>{details}</ul></details>\n"
            )
        if thrust := triangle_thrust_lines(scenario.classical_guidance, result.instrument):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in thrust)
            notice += (
                f"<details><summary>{title} · 短推观察</summary><ul>{details}</ul></details>\n"
            )
        if timing := wave_timing_lines(scenario.classical_guidance, result.instrument):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in timing)
            notice += (
                f"<details><summary>{title} · 时间观察</summary><ul>{details}</ul></details>\n"
            )
        if character := wave_character_lines(scenario.classical_guidance, result.instrument):
            details = "".join(f"<li>{html.escape(line)}</li>" for line in character)
            notice += (
                f"<details><summary>{title} · 浪位观察</summary><ul>{details}</ul></details>\n"
            )
    if renderer == "plotly":
        chart = build_plotly(result, bundle).to_html(include_plotlyjs=True, full_html=True)
        if not notice:
            return chart
        body, tail, end = chart.rpartition("</body>")
        return body + notice + tail + end if tail else chart + notice
    choices, panels = [], []
    count = max(1, len(result.scenarios))
    for i in range(count):
        label = result.scenarios[i].name if result.scenarios else "No qualified scenario"
        choices.append(f'<option value="{i}">{html.escape(label)}</option>')
        svg = svg_chart(result, bundle, i).decode()
        svg = svg[svg.index("<svg") :]
        panels.append(
            f'<div class="panel" style="display:{"block" if i == 0 else "none"}">{svg}</div>'
        )
    return f"""<!doctype html><html lang="zh"><meta charset="utf-8"><title>ElliottWaver {html.escape(result.instrument.canonical_symbol)}</title>
<style>body{{font:15px system-ui;margin:24px;background:#f7f9fb;color:#1c3046}}.panel{{overflow:auto}}svg{{width:100%;height:auto}}select{{padding:10px}}code{{overflow-wrap:anywhere}}</style>
<h1>{html.escape(result.instrument.canonical_symbol)} · {html.escape(bundle.provenance.provider)}</h1>
<p>周期 {result.timeframe} · 行情截至 {result.market_asof} · {html.escape(result.feed)} · {html.escape(result.adjustment)} · {html.escape(result.mode)} · 决策截止 {result.as_of.isoformat()}。候选权重不是成功概率。</p>
{notice}<select aria-label="切换剧本" onchange="document.querySelectorAll('.panel').forEach((p,i)=>p.style.display=i==this.value?'block':'none')">{"".join(choices)}</select>
<label>缩放 <input aria-label="图表缩放" type="range" min="100" max="300" value="100" oninput="document.querySelectorAll('svg').forEach(s=>s.style.width=this.value+'%')"></label>
{"".join(panels)}<p>输入快照：<code>{result.input_snapshot_id}</code></p></html>"""
