"""Paired monthly blocks; a repeated view of a judgment never adds a market day."""

from collections import Counter, defaultdict
from statistics import mean

import numpy as np

from scripts._wave_freeze import ARMS
from scripts.verify_multi_index import require

LABELS = {
    "advance_first",
    "wave4_target_first",
    "disagreement",
    "close_plus_minus_atr",
    "close_band",
}


def block_interval(months, values, h):
    width = 1 if h == 5 else 2
    blocks = [months[i : i + width] for i in range(0, len(months), width)]
    require([m for group in blocks for m in group] == list(months), "tail month omitted")
    samples = [[n for month in group for n in values.get(month, ())] for group in blocks]
    count = sum(bool(s) for s in samples)
    if count < 3:
        return dict(
            blocks=count, total_blocks=len(blocks), interval=None, reason="FEWER_THAN_THREE_BLOCKS"
        )
    rng = np.random.default_rng(20261212)
    draws = rng.integers(len(samples), size=(2000, len(samples)))
    totals = np.array([sum(s) for s in samples])[draws].sum(axis=1)
    counts = np.array([len(s) for s in samples])[draws].sum(axis=1)
    if not counts.all():
        return dict(
            blocks=count, total_blocks=len(blocks), interval=None, reason="UNESTIMABLE_RESAMPLE"
        )
    return dict(
        blocks=count,
        total_blocks=len(blocks),
        interval=np.quantile(totals / counts, [0.025, 0.975]).tolist(),
        reason=None,
    )


def paired(rows, reference, metric):
    values = defaultdict(list)
    pairs = []
    for r in rows:
        a = r[metric]
        b = reference[r["symbol"], r["day"]][metric]
        if a is not None and b is not None:
            pairs.append((a, b))
            values[r["month"]].append(a - b)
    return dict(
        n=len(pairs),
        left=sum(x for x, _ in pairs),
        right=sum(x for _, x in pairs),
        delta=mean(x - y for x, y in pairs) if pairs else None,
        **block_interval(sorted({r["month"] for r in rows}), values, rows[0]["horizon"]),
    )


def event_rate(rows, key):
    success = "ADVANCE" if key == "advance_first" else "TARGET"
    population = [r["events"][key] for r in rows]
    counts = Counter(x["status"] for x in population)
    n = sum(counts[k] for k in (success, "INVALIDATION", "STAGE_EXIT", "EXPIRED"))
    wins = counts[success]
    possible = sum(x["status"] == "AMBIGUOUS" and x["possible"] for x in population)
    bound = n + counts["AMBIGUOUS"]
    return dict(
        positive=wins,
        n=n,
        excluded=len(rows) - n,
        rate=wins / n if n else None,
        bounds=[wins / bound, (wins + possible) / bound] if bound else None,
        states=counts,
    )


def describe(rows, metric):
    usable = [r[metric] for r in rows if r[metric] is not None]
    return dict(n=len(usable), correct=sum(usable), rate=mean(usable) if usable else None)


def stratify(rows, field):
    groups = defaultdict(list)
    for r in rows:
        label = r[field]
        if field == "streak" and label and label >= 3:
            label = "3+"
        groups[str(label)].append(r)
    return {
        name: dict(
            n=len(g), direction=describe(g, "price_hit"), advance=event_rate(g, "advance_first")
        )
        for name, g in sorted(groups.items())
    }


def summarize(rows):
    cohorts = defaultdict(list)
    for row in rows:
        cohorts[row["arm"]].append(row)
    references = {arm: {(r["symbol"], r["day"]): r for r in cohorts[arm]} for arm in ("R0", "P")}
    answers = {}
    for arm, items in cohorts.items():
        initial = {}
        for r in sorted(items, key=lambda r: r["day"]):
            if r["hypothesis"]:
                initial.setdefault((r["symbol"], r["hypothesis"]), r)
        first = list(initial.values())
        checks = Counter()
        for row in items:
            checks.update(row["proofs"])
        leads = [r["lead"] for r in items if r["lead"] is not None]
        answers[arm] = dict(
            registered=len(items),
            status=Counter(r["reason"] for r in items),
            decisions=Counter(r["decision_reason"] for r in items),
            quality=Counter(r["quality"] for r in items),
            search=Counter(r["search"] for r in items),
            tiers=Counter(str(r["state"]) for r in items),
            observed=sum(r["observed"] for r in items),
            opposite=sum(r["both"] for r in items),
            old_breach=sum(bool(r["old_breach"]) for r in items),
            restored=sum(r["state"] == "ENDED" and r["observed"] for r in items),
            missing_challengers=sum(r["missing_challengers"] for r in items),
            replacement=sum(bool(r["owner"]) and r["owner"] != r["origin"] for r in items),
            agreement=sum(
                r["direction"] != "UNKNOWN"
                and references["R0"][r["symbol"], r["day"]]["direction"] == r["direction"]
                for r in items
            ),
            price=describe(items, "price_hit"),
            close=describe(items, "close_hit"),
            pairs={
                baseline: {
                    metric: paired(items, ref, metric) for metric in ("price_hit", "close_hit")
                }
                for baseline, ref in references.items()
            },
            labels={k: Counter(r["events"][k]["status"] for r in items) for k in sorted(LABELS)},
            rates={k: event_rate(items, k) for k in ("advance_first", "wave4_target_first")},
            distinct=dict(
                n=len(first),
                price=describe(first, "price_hit"),
                advance=event_rate(first, "advance_first"),
            ),
            groups={x: stratify(items, x) for x in ("weekly", "required", "streak", "stage")},
            lead_sessions=Counter(map(str, leads)),
            comparable_leads=len(leads),
            changes=Counter(str(x["change"]) for x in items),
            probes=checks,
            auxiliary=Counter(str(x["auxiliary"]) for x in items),
            queries=sum(x["queried"] for x in items),
            mapped=sum(x["mapped"] for x in items),
            expansions=sum(x["spent"] for x in items),
        )
    return answers


def validate_rows(rows, slots):
    required = {(s["symbol"], s["day"], h, a) for s in slots for h in (5, 20) for a in ARMS}
    actual = set()
    common = {}
    for row in rows:
        key = (row["symbol"], row["day"], row["horizon"], row["arm"])
        require(key in required and key not in actual and set(row["events"]) == LABELS, key)
        actual.add(key)
        labels = (row["events"]["close_plus_minus_atr"], row["events"]["close_band"])
        require(common.setdefault(key[:3], labels) == labels, "inconsistent common labels")
        for metric, label in zip(("price_hit", "close_hit"), labels, strict=True):
            state = label["status"]
            expected = (
                int(state == row["direction"])
                if state in {"UP", "DOWN", "EXPIRED", "RANGE"}
                and row["direction"] in {"UP", "DOWN"}
                else None
            )
            require(row[metric] == expected, (key, "abstention or score mismatch"))
    require(actual == required, "registered days missing")


def metrics(rows, slots):
    validate_rows(rows, slots)
    by_scope = {}
    for h in (5, 20):
        for split in ("development", "validation", "evaluation", "all"):
            segment = [
                r for r in rows if r["horizon"] == h and (split == "all" or r["split"] == split)
            ]
            if not segment:
                continue
            groups = defaultdict(list)
            symbols = sorted({row["symbol"] for row in segment})
            for row in segment:
                groups["all"].append(row)
                groups[row["symbol"]].append(row)
                groups[row["market"]].append(row)
                for symbol in symbols:
                    if row["symbol"] != symbol:
                        groups["without-" + symbol].append(row)
            summary = {k: summarize(v) for k, v in groups.items()}
            for symbol in symbols:
                for arm in ARMS:
                    for other in ("R0", "P"):
                        a = summary["all"][arm]["pairs"][other]["price_hit"]
                        b = summary["without-" + symbol][arm]["pairs"][other]["price_hit"]
                        b["sign_reversal"] = (
                            a["delta"] * b["delta"] < 0 if a["n"] and b["n"] else None
                        )
                        b["excluded_pairs"] = a["n"] - b["n"]
                        b["excluded_net"] = (a["left"] - a["right"]) - (b["left"] - b["right"])
            by_scope[f"{split}-{h}"] = summary
    return by_scope
