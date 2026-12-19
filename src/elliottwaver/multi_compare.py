"""Descriptive cross-index comparisons, never an input to individual plans."""

from collections import defaultdict
from datetime import date, timedelta
from statistics import fmean

from elliottwaver.cli.watchlists import Selection
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.router import configured_instrument
from elliottwaver.errors import ElliottWaverError
from elliottwaver.schemas.multi_index import IndexRow, PeriodResult


def prices(p: PeriodResult, days: list[date], n: int) -> list[float]:
    if len(days) < n + 1:
        return []
    lookup = {c.day: c.value for c in p.closes}
    grid = days[-n - 1 :]
    if not all(lookup.get(d, 0) > 0 for d in grid):
        return []
    return [lookup[d] for d in grid]


def panel(market: str, rows: list[IndexRow], days: list[date], selection: Selection) -> dict:
    end = days[-1]
    by = {r.symbol: r.periods["1d"] for r in rows}
    names = list(by)
    lines = [f"{market} · 共同日线截至 {end} · {len(names)} 项"]
    result = {
        "market": market,
        "end": end.isoformat(),
        "members": names,
        "lines": lines,
        "returns": {},
        "excluded": {},
    }

    def coverage(title, usable, reason):
        missing = [s for s in names if s not in usable]
        result["excluded"][title] = missing
        lines.append(
            f"{title} · {len(usable)}/{len(names)}"
            + (" · " + reason + " " + "、".join(missing) if missing else "")
            + (" · 样本不足" if len(usable) < 2 else "")
        )
        return len(usable) >= 2

    eligible = {
        s: p
        for s, p in by.items()
        if p.scope == "regular"
        and p.adjustment == "none"
        and p.session
        and p.session >= end
        and p.state in {"PUBLISHED", "ARCHIVED", "REUSED"}
    }
    rates = {}
    for n in (5, 20):
        rates[n] = {}
        for s, p in eligible.items():
            values = prices(p, days, n)
            if values:
                rates[n][s] = 100 * (values[-1] / values[0] - 1)
        ret = rates[n]
        result["returns"][str(n)] = ret
        if not coverage(f"{n} 日强弱", ret, "缺完整同窗价格"):
            continue
        ordered = sorted(ret, key=lambda s: (-ret[s], s))
        scores = [ret[s] for s in ordered]
        lines.append("　".join(f"{scores.index(ret[s]) + 1}. {s} {ret[s]:+.2f}%" for s in ordered))
        styles = {}
        for name, group in selection.groups.items():
            members = [s for s in group.members if s in names]
            if not members:
                continue
            if group.benchmark:
                if group.benchmark in ret:
                    lines.append(
                        f"@{name} 相对 {group.benchmark}（百分点） "
                        + "、".join(
                            f"{s} {ret[s] - ret[group.benchmark]:+.3f}" for s in members if s in ret
                        )
                    )
                else:
                    lines.append(f"@{name} 基准 {group.benchmark} 缺证")
            if group.style:
                styles.setdefault(group.style, set()).update(members)
        if len(styles) == 1:
            lines.append("风格比较 · 仅一个标签，缺对照组")
        if len(styles) > 1:
            shared = {s for s in names if sum(s in g for g in styles.values()) > 1}
            if shared:
                lines.append("风格间剔除共有项 " + "、".join(sorted(shared)))
            means = {}
            for label, group in styles.items():
                use = sorted((group - shared) & ret.keys())
                if not use:
                    lines.append(f"{label} · 0/{len(group)} · 缺独立同窗价格")
                    continue
                means[label] = fmean(ret[s] for s in use)
                lines.append(
                    f"{label} {'个例' if len(use) == 1 else '等权'} {means[label]:+.3f}% · {len(use)}/{len(group)} "
                    + "、".join(use)
                )
            if len(means) >= 2:
                base = min(means)
                lines.append(
                    "相对 "
                    + base
                    + "（百分点） "
                    + "、".join(
                        f"{s} {means[s] - means[base]:+.3f}" for s in sorted(means) if s != base
                    )
                )
    if not any(g.style for g in selection.groups.values()):
        lines.append("风格比较 · 未指定标签")
    if rates[5] and min(rates[5].values()) < 0 < max(rates[5].values()):
        lines.append("5 日收益有正负分化")
    if len(rates[20]) >= 2:
        for up in (True, False):
            crossed = []
            evidence = []
            for s in sorted(rates[20]):
                values = prices(eligible[s], days, 20)
                boundary = (max if up else min)(values[:-1])
                if values[-1] > boundary if up else values[-1] < boundary:
                    crossed.append(s)
                evidence.append(f"{s} 收 {values[-1]} / 前界 {boundary}")
            if 0 < len(crossed) < len(evidence):
                lines.append(
                    "20 日"
                    + ("新高" if up else "新低")
                    + "未同步 · "
                    + "、".join(crossed)
                    + " 突破 · "
                    + "，".join(evidence)
                )
    matching = {
        s: p
        for s, p in eligible.items()
        if not p.code and p.session == end and p.waves and not p.breach and p.quality == "CHECKED"
    }
    active = {
        s: p
        for s, p in matching.items()
        if p.applicability.startswith("仅观察") and p.search == "NOT_TRUNCATED"
    }
    if coverage("当前下一段", active, "适用性或完整性不足"):
        lines.append(
            "　".join(
                f"{label} {sum(p.waves[0].bias == direction for p in active.values())}"
                for direction, label in (("UP", "偏上"), ("DOWN", "偏下"), ("UNKNOWN", "未定"))
            )
        )
    observed = {s: p for s, p in matching.items() if p.search == "TRUNCATED"}
    if observed:
        lines.append(
            "搜索受限 · 仅列原候选 "
            + "、".join(s + " " + p.waves[0].bias for s, p in observed.items())
        )
    families = defaultdict(list)
    events = defaultdict(dict)
    for s, p in active.items():
        wave = p.waves[0]
        families[wave.pattern, wave.direction, wave.stage].append(s)
    if coverage("形态同步", active, "当前浪段证据不足"):
        for members in families.values():
            lines.append(
                "、".join(sorted(members))
                + " · "
                + active[members[0]].waves[0].title
                + " · 级别未作同一认定"
            )
        if len(families) > 1:
            lines.append(
                "结构或阶段不同 · "
                + "、".join(f"{s} 下一段 {p.waves[0].bias}" for s, p in active.items())
            )
    for s, p in eligible.items():
        if p.code or s not in rates[20] or p.quality != "CHECKED" or p.session != end:
            continue
        # First witnessed watch touch in the window. A raw pivot is not a receipt.
        for event in p.events:
            if event.day not in days[-20:] or event.visible_day < event.day:
                continue
            slot = next((i for i, d in enumerate(days) if d >= event.visible_day), None)
            if slot is None:
                continue
            previous = events[event.kind].get(s)
            if not previous or event.known < previous[1]:
                events[event.kind][s] = (slot, event.known)
    result["events"] = {}
    for kind, values in events.items():
        if len(values) < 2:
            continue
        base = min(slot for slot, _ in values.values())
        result["events"][kind] = {s: slot - base for s, (slot, _) in values.items()}
        coverage("先后 " + kind, values, "缺同类确认")
        lines.append(
            kind
            + "（仅确认先后，无因果推断） "
            + "、".join(
                f"{s} {time.isoformat()} +{slot - base} 交易日"
                for s, (slot, time) in sorted(values.items(), key=lambda x: x[1])
            )
        )
    if not result["events"]:
        lines.append("确认先后 · 缺可比的完整首触证据")
    return result


def compare(rows: list[IndexRow], selection: Selection) -> list[dict]:
    groups = defaultdict(list)
    excluded = []
    for r in rows:
        if r.market in {"CN", "US"} and r.symbol != "VIX" and r.periods["1d"].scope == "regular":
            groups[r.market, r.periods["1d"].mode].append(r)
        else:
            excluded.append(r.symbol)
    out = []
    for (market, mode), items in groups.items():
        expected = [
            r.periods["1d"].expected_session for r in items if r.periods["1d"].expected_session
        ]
        if not expected:
            excluded.extend(r.symbol for r in items)
            continue
        end = min(expected)
        try:
            cal = load_calendar(
                configured_instrument(items[0].symbol, {}), end - timedelta(days=60), end
            )
        except ElliottWaverError:
            excluded.extend(r.symbol for r in items)
            continue
        days = [d for d in cal.dates if d <= end]
        if not days or days[-1] != end or cal.unverified_sessions:
            excluded.extend(r.symbol for r in items)
            continue
        result = panel(market, items, days, selection)
        result["mode"] = mode
        out.append(result)
    if excluded:
        out.append({"lines": ["未合并 · 缺日线资料或口径不同 " + "、".join(excluded)]})
    return out
