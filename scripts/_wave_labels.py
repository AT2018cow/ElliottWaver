"""Offline event settlement on the separate, post-decision tape."""

from collections import Counter
from datetime import datetime
from operator import ge, gt, le, lt

from scripts.verify_multi_index import require

OPS = {"<": lt, "<=": le, ">": gt, ">=": ge}
STOP = {"INVALIDATION", "STAGE_EXIT"}


def result(status, tape=(), index=None, *, possible=False, hits=()):
    seen = tape[: index + 1] if index is not None else []
    return dict(
        status=status,
        offset=index + 1 if index is not None else None,
        bar=seen[-1].bar_id if seen else None,
        available=max((bar.usable_at for bar in seen), default=None),
        possible=possible,
        hits=tuple(x["id"] for x in hits),
    )


def touched(levels, b):
    return [x for x in levels if OPS[x["op"]](getattr(b, x["side"].lower()), x["price"])]


def first_condition(levels, bars, target=None):
    roles = {x["role"] for x in levels}
    if (
        not roles & STOP
        or (not target or target["mode"] == "AFTER_ADVANCE")
        and "ADVANCE" not in roles
    ):
        return result("UNDEFINED")
    active = bool(target and target["mode"] == "ACTIVE")
    for i, b in enumerate(bars):
        if b is None or b.range_source != "OHLC":
            return result("INCOMPLETE")
        hits = touched(levels, b)
        stop = [x for x in hits if x["role"] in STOP]
        advance = [x for x in hits if x["role"] == "ADVANCE"]
        reached = bool(
            target
            and (
                b.high >= target["low"] if target["direction"] == "UP" else b.low <= target["high"]
            )
        )
        decisive = advance
        if target:
            if reached and not active and advance and any(x["side"] != "CLOSE" for x in advance):
                return result("AMBIGUOUS", bars, i, possible=True, hits=hits)
            decisive = (
                [dict(side="HIGH" if target["direction"] == "UP" else "LOW")]
                if reached and active
                else []
            )
            active = active or bool(advance)
        if stop and decisive:
            wick = any(x["side"] != "CLOSE" for x in decisive)
            wick_stop = any(x["side"] != "CLOSE" for x in stop)
            if wick == wick_stop:
                return result("AMBIGUOUS", bars, i, possible=True, hits=hits)
            if wick:
                stop = []
        if stop:
            types = {x["role"] for x in stop}
            label = next(iter(types)) if len(types) == 1 else "AMBIGUOUS"
            return result(label, bars, i, hits=hits)
        if decisive:
            return result("TARGET" if target else "ADVANCE", bars, i, hits=hits)
    return result("EXPIRED", bars, len(bars) - 1) if bars else result("CENSORED")


def branch(participants, bars):
    if not participants:
        return result("UNDEFINED")
    common = False
    clue = None
    for i, bar in enumerate(bars):
        if bar is None or bar.range_source != "OHLC":
            return result("INCOMPLETE")
        a, b = [touched(c["terms"], bar) for c in participants]
        if not a and not b:
            continue
        hits = a + b
        if any(
            {"HIGH", "LOW"} <= {x["side"] for x in part} and len({x["role"] for x in part}) > 1
            for part in (a, b)
        ):
            return result("AMBIGUOUS", bars, i, hits=hits)
        u, v = [{x["role"] for x in part} for part in (a, b)]
        if u == v:
            common = True
            if u & (STOP | {"ADVANCE"}):
                return result("COMMON", bars, i, hits=hits)
            continue
        if (u | v) & STOP:
            if {"HIGH", "LOW"} <= {x["side"] for x in hits} and (u | v) & {"ADVANCE"}:
                return result("AMBIGUOUS", bars, i, hits=hits)
            return result(
                "EXCLUDED" if (u | v) & {"INVALIDATION"} else "RECOUNT", bars, i, hits=hits
            )
        if "ADVANCE" in u | v:
            return result("SUPPORT", bars, i, hits=hits)
        if not clue:
            clue = result("CLUE", bars, i, hits=hits)
    if clue:
        return clue
    return (
        result("COMMON" if common else "EXPIRED", bars, len(bars) - 1)
        if bars
        else result("CENSORED")
    )


def price_labels(bars, close, atr):
    if not atr or atr <= 0:
        return result("UNDEFINED"), result("UNDEFINED")
    if not bars:
        return result("CENSORED"), result("CENSORED")
    upper, lower = close + atr, close - atr
    last = bars[-1]
    band = (
        result("INCOMPLETE")
        if last is None or any(b is None for b in bars)
        else result(
            "UP" if last.close > upper else "DOWN" if last.close < lower else "RANGE",
            bars,
            len(bars) - 1,
        )
    )
    for i, bar in enumerate(bars):
        if bar is None or bar.range_source != "OHLC":
            return result("INCOMPLETE"), band
        up, down = bar.high >= upper, bar.low <= lower
        if up or down:
            return result("AMBIGUOUS" if up and down else "UP" if up else "DOWN", bars, i), band
    return result("EXPIRED", bars, len(bars) - 1), band


def cutoff_boundaries(slots):
    return {
        s: min(datetime.fromisoformat(r["as_of"]) for r in slots if r["split"] == after)
        for s, after in [("development", "validation"), ("validation", "evaluation")]
    }


def classify(direction, label):
    if direction not in {"UP", "DOWN"} or label not in {"UP", "DOWN", "RANGE", "EXPIRED"}:
        return None
    return int(direction == label)


def settle_day(slot, frozen, bars_by_day, calendar, boundary):
    day = slot["day"]
    order = sorted(bars_by_day)
    start = order.index(day)
    require(
        bars_by_day[day].bar_id == slot["signal"] and bars_by_day[day].close == frozen["close"],
        "wrong price basis",
    )
    events = []
    for h in (5, 20):
        maturity = calendar[slot["symbol"], day, h]
        dates = [p["end_session"] for p in frozen["periods"][:h]]
        require(
            len(dates) == h
            and dates == order[start + 1 : start + h + 1]
            and dates[-1] == maturity["due"],
            (slot, h, dates),
        )
        bars = [bars_by_day[t] for t in dates]
        until = datetime.fromisoformat(maturity["available"])
        require(
            max(b.usable_at for b in bars) <= until
            and min(b.start_at for b in bars) > bars_by_day[day].start_at,
            "maturity mismatch",
        )
        purged = bool(
            boundary
            and (
                until >= boundary
                or datetime.fromisoformat(frozen["periods"][h - 1]["end_at"]) >= boundary
            )
        )
        first, band = price_labels(bars, frozen["close"], frozen["atr"])
        original = first_condition(frozen["earlier_terms"], bars)
        for row in frozen["rows"]:
            if row["horizon"] != h:
                continue
            price = row["arm"] == "P"
            advance = first_condition(row["levels"], bars)
            target = (
                first_condition(row["levels"], bars, row["target"])
                if row["target"]
                else result("UNDEFINED")
            )
            dispute = branch(row["participants"], bars)
            same_question = bool(
                row["event"]
                and original["status"] in {"ADVANCE", "STAGE_EXIT", "INVALIDATION"}
                and dispute["status"] in {"SUPPORT", "EXCLUDED", "RECOUNT"}
                and any(
                    s["owner"] == frozen["original_rank"]
                    and {(x["role"], x["side"], x["op"], x["price"]) for x in s["terms"]}
                    == {
                        (x["role"], x["side"], x["op"], x["price"]) for x in frozen["earlier_terms"]
                    }
                    for s in row["participants"]
                )
            )
            check = row["check"]
            c = check["checks"] if check else []
            prediction = row["direction"]
            reason = (
                "PURGED"
                if purged
                else "PREDICTED"
                if prediction in ("UP", "DOWN")
                else ("OBSERVATION" if row["levels"] else "ABSTAIN")
            )
            settled = dict(
                advance_first=advance,
                wave4_target_first=target,
                disagreement=dispute,
                close_plus_minus_atr=first,
                close_band=band,
            )
            if purged:
                settled = {k: result("PURGED") for k in settled}
            events.append(
                dict(
                    symbol=slot["symbol"],
                    day=day,
                    month=day[:7],
                    split=slot["split"],
                    market=frozen["market"],
                    arm=row["arm"],
                    horizon=h,
                    available=until,
                    due=dates[-1],
                    events=settled,
                    direction=prediction,
                    reason=reason,
                    decision_reason=row["reason"],
                    stage=row["stage"],
                    state=row["tier"],
                    search=frozen["search"],
                    quality=frozen["market_state"],
                    owner=row["owner"],
                    origin=frozen["original_rank"],
                    hypothesis=row["hypothesis"],
                    old_breach=frozen["old_breach"],
                    missing_challengers=frozen["missing_challengers"],
                    levels=len(row["levels"]),
                    both=bool(row["event"] and row["event"]["kind"] == "OPPOSITE"),
                    observed=not price and bool(row["levels"]),
                    weekly=row["weekly"],
                    required=row["required"],
                    queried=len(c),
                    mapped=sum(bool(x["mapping"]) for x in c),
                    spent=sum(x["spent"] for x in c),
                    proofs=Counter(x["status"] for x in c),
                    known=[x["known_at"] for x in c if x["status"] == "VERIFIED"],
                    auxiliary=row["auxiliary"],
                    streak=row["streak"],
                    change=row["evolution"]["kind"] if row["evolution"] else None,
                    lead=original["offset"] - dispute["offset"]
                    if same_question and not purged
                    else None,
                    price_hit=None if purged else classify(prediction, first["status"]),
                    close_hit=None if purged else classify(prediction, band["status"]),
                )
            )
    return events
