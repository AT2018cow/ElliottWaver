"""Historical scoring requires the full sealed judgment grid, even for a split run."""

import json
from collections import Counter
from pathlib import Path

from elliottwaver.util import atomic_write, canonical_json, digest
from scripts._wave_candidate import frozen_source
from scripts._wave_freeze import frozen_inputs, grid, paper_root
from scripts._wave_labels import cutoff_boundaries, settle_day
from scripts._wave_metrics import metrics
from scripts.verify_multi_index import require, sha


def score_root(base):
    tools = [
        Path(__file__).with_name(f"_wave_{name}.py") for name in ("labels", "score", "metrics")
    ]
    return base / "scores" / digest([sha(base / "seal.json"), *[sha(p) for p in tools]])


def verify_independent(slot, frozen, bars, rows, calendar):
    """Simple daily high/low and close oracle. Never calls the production event evaluator."""
    days = sorted(bars)
    i = days.index(slot["day"])
    require(i >= 20, "price history")
    prior = bars[days[i - 20]].close
    price = frozen["close"]
    atr = frozen["atr"]
    expected = "UP" if price > prior else "DOWN" if price < prior else "UNKNOWN"
    sample = {}
    for r in rows:
        h = r["horizon"]
        if r["arm"] == "P":
            require(r["direction"] == expected, "price baseline")
        if r["reason"] == "PURGED":
            continue
        span = [bars[d] for d in days[i + 1 : i + 1 + h]]
        require(
            len(span) == h
            and str(span[-1].session_date) == calendar[slot["symbol"], slot["day"], h]["due"],
            "wrong horizon",
        )
        band = (
            "UP"
            if span[-1].close > price + atr
            else "DOWN"
            if span[-1].close < price - atr
            else "RANGE"
        )
        u = next((j for j, b in enumerate(span) if b.high >= price + atr), h)
        d = next((j for j, b in enumerate(span) if b.low <= price - atr), h)
        label = "UP" if u < d else "DOWN" if d < u else "EXPIRED" if d == h else "AMBIGUOUS"
        require(
            r["events"]["close_band"]["status"] == band
            and r["events"]["close_plus_minus_atr"]["status"] == label,
            "independent label mismatch",
        )
        if r["arm"] == "P":
            sample[h] = dict(
                day=slot["day"],
                close=price,
                prior=prior,
                atr=atr,
                band=band,
                first=label,
                bars=[(b.bar_id, b.high, b.low, b.close) for b in span],
            )
    return sample


EVENT_TITLES = {
    "advance_first": "推进与退出谁先到",
    "wave4_target_first": "第 4 浪结束后是否先到目标",
    "disagreement": "解释之间能否分出先后",
    "close_plus_minus_atr": "收盘上下一个 ATR 的先达方向",
    "close_band": "到期收盘区间",
}


def describe_events(rows, selected=None):
    lines = []
    for key, label in EVENT_TITLES.items():
        if selected and key != selected:
            continue
        lines.extend(
            [f"### {label} · {key}", "", "| 读取方式 | 逐格结果 | 可评比例 |", "|---|---|---|"]
        )
        for arm, row in rows.items():
            counts = "、".join(
                f"{status} {n}" for status, n in sorted(row["labels"][key].items()) if n
            )
            note = "按后果分列"
            if key in row["rates"]:
                r = row["rates"][key]
                note = (
                    f"{r['positive']}/{r['n']}，未计 {r['excluded']}"
                    if r["n"]
                    else f"无可评分样本，未计 {r['excluded']}"
                )
                if r["bounds"] and r["states"].get("AMBIGUOUS"):
                    note += "，歧义范围 " + " 至 ".join(f"{v:.1%}" for v in r["bounds"])
            elif key in {"close_plus_minus_atr", "close_band"}:
                field = "price" if key == "close_plus_minus_atr" else "close"
                r = row[field]
                note = f"{r['correct']}/{r['n']}" if r["n"] else "无可评分方向"
                for other in ("R0", "P"):
                    pair = row["pairs"][other][field + "_hit"]
                    if pair["n"]:
                        note += f"，对 {other} {pair['delta']:+.1%}（{pair['n']} 对，{pair['blocks']} 块）"
                    else:
                        note += f"，对 {other} 无配对"
            lines.append(f"| {arm} | {counts} | {note} |")
        lines.append("")
    return lines


def report(summary, split="all", symbol=None, horizon=None, event=None):
    lines = [
        "# 固定历史窗口的判断对照",
        "",
        "开发 2025-11 至 2026-03，校验 2026-04 至 05，评价 2026-06 至 10。R0 原主选，R1 当前适用性，R2 加分歧，R3 加定向核查，R4 加演化。P 为 20 日价格方向。R3_daily_weekly 只查日周，单列消融，不增加市场样本。",
        "",
        "每项显示原始后果代码。UNDEFINED 表示条件未定义，PURGED 为跨段排除，AMBIGUOUS 为顺序不明，EXPIRED 为到期未达。价格事件的后果与预测评分分开。不同数法的目标不同，不能直接比较各自命中率。",
        "",
        "回顾性冻结行情研究。每月只取前五个交易日。旧研究已见过部分窗口，结果仅描述这四个指数及已登记时段。历史比例不代表当前胜率。",
        "",
        "搜索受限、无法确定方向、同栏歧义及跨段样本单列。方向得分以先触及一个 ATR 的一侧为准，完整到期均未达计零。差异按同日有判断的共同样本计算。",
        "",
    ]
    for h in [horizon] if horizon else (5, 20):
        scopes = summary[f"{split}-{h}"]
        for name in [symbol] if symbol else sorted(scopes):
            require(name in scopes, "unknown symbol")
            lines.extend(
                [
                    f"## {name} · {split} · {h} 个交易日",
                    "",
                    "| 读取方式 | 登记 | 剔除 | 仅观察 | 弃判 | 方向先达 / 可评 | 到期收盘正确 / 可评 | 推进先达 / 可评 | 与价格配对数 | 配对差异及区间 |",
                    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
                ]
            )
            for arm, r in scopes[name].items():
                statuses = r["status"]

                def fraction(v, k):
                    return f"{v[k]}/{v['n']}" if v["n"] else "无可评分样本"

                pair = r["pairs"]["P"]["price_hit"]
                note = "无配对"
                if pair["n"]:
                    note = f"{pair['delta']:+.1%}"
                    note += (
                        " [" + ", ".join(f"{v:+.1%}" for v in pair["interval"]) + "]"
                        if pair["interval"]
                        else "，区间不可估"
                    )
                lines.append(
                    f"| {arm} | {r['registered']} | {statuses.get('PURGED', 0)} | {statuses.get('OBSERVATION', 0)} | {statuses.get('ABSTAIN', 0)} | {fraction(r['price'], 'correct')} | {fraction(r['close'], 'correct')} | {fraction(r['rates']['advance_first'], 'positive')} | {pair['n']} | {note} |"
                )
            lines.append("")
            lines.extend(describe_events(scopes[name], event))
    return "\n".join(lines)


def compute(run, seal, split=None):
    slots = grid(seal)
    cutoffs = cutoff_boundaries(slots)
    calendar = {
        (r["symbol"], r["day"], r["horizon"]): r
        for r in json.loads((run / "baseline/H4.json").read_bytes())
    }
    require(len(calendar) == 480, "registered label scope")
    # Verify every source archive before revealing even the first post-signal label.
    inputs = list(frozen_inputs(run, seal))
    prices = {}
    rows = []
    samples = {}
    cases = {}
    for slot, day in inputs:
        if split and slot["split"] != split:
            continue
        symbol = slot["symbol"]
        if symbol not in prices:
            bundle = frozen_source(run, slot["snapshot"])
            require(bundle.instrument.canonical_symbol == symbol, "wrong market")
            prices[symbol] = {str(b.session_date): b for b in bundle.raw_bars}
        tape = prices[symbol]
        scored = settle_day(slot, day, tape, calendar, cutoffs.get(slot["split"]))
        oracle = verify_independent(slot, day, tape, scored, calendar)
        if len(oracle) == 2:
            samples.setdefault(symbol, oracle)
        for row in scored:
            for label, event in row["events"].items():
                cases.setdefault(
                    (label, event["status"]),
                    dict(
                        symbol=symbol,
                        day=slot["day"],
                        arm=row["arm"],
                        horizon=row["horizon"],
                        label=label,
                        event=event,
                    ),
                )
        rows.extend(scored)
    require(len(samples) == 4, "four independent windows")
    selected = [s for s in slots if not split or s["split"] == split]
    summary = metrics(rows, selected)
    return dict(
        rows=rows,
        metrics=summary,
        examples=list(cases.values()),
        oracle=samples,
        counts=Counter(r["arm"] for r in rows),
    )


def evaluate(args, seal):
    run = args.run
    base = paper_root(run)
    root = score_root(base)
    split = args.split or "all"
    out = root / split
    manifest = out / "summary.json"
    if args.action == "show":
        state = json.loads(manifest.read_bytes())
        require(state["freeze"] == sha(base / "seal.json"), "wrong prediction seal")
        require(state["files"]["metrics.json"] == sha(out / "metrics.json"), "summary changed")
        print(
            report(
                json.loads((out / "metrics.json").read_bytes()),
                split,
                args.symbol,
                args.horizon,
                args.event,
            )
        )
        return
    data = compute(run, seal, args.split)
    values = {k + ".json": canonical_json(v) for k, v in data.items() if k != "counts"}
    values["summary.md"] = report(data["metrics"], split)
    if args.action == "score":
        for name, value in values.items():
            atomic_write(out / name, value)
        atomic_write(
            manifest,
            canonical_json(
                dict(
                    freeze=sha(base / "seal.json"),
                    counts=data["counts"],
                    files={name: sha(out / name) for name in values},
                )
            ),
        )
    state = json.loads(manifest.read_bytes())
    require(
        state["freeze"] == sha(base / "seal.json") and state["counts"] == data["counts"],
        "score seal mismatch",
    )
    for name, value in values.items():
        require(state["files"][name] == sha(out / name) and (out / name).read_text() == value, name)
    if args.action == "check" and not args.split:
        for phase in seal["policy"]["H4"]["split_starts"]:
            isolated = root / phase
            registered = json.loads((isolated / "summary.json").read_bytes())
            require(
                registered["freeze"] == state["freeze"]
                and set(registered["files"]) == set(values)
                and all(sha(isolated / name) == v for name, v in registered["files"].items()),
                phase,
            )
            segment = [r for r in data["rows"] if r["split"] == phase]
            require(registered["counts"] == Counter(r["arm"] for r in segment), phase)
            require((isolated / "rows.json").read_text() == canonical_json(segment), phase)
            other = json.loads((isolated / "metrics.json").read_bytes())
            for h in (5, 20):
                key = f"{phase}-{h}"
                require(canonical_json(data["metrics"][key]) == canonical_json(other[key]), key)
    print(out, dict(data["counts"]))
