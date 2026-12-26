"""Independent assertions for the registered, already seen regression examples."""

import operator
from collections import Counter
from datetime import date, timedelta

OPS = {"<": operator.lt, ">": operator.gt, ">=": operator.ge, "<=": operator.le}


def check(ok, message):
    if not ok:
        raise ValueError(f"wave oracle: {message}")


def first_hits(rows, levels):
    """Report every simultaneous witness on the first hit, never infer OHLC order."""
    for bar in rows:
        hits = [
            key
            for key, (side, op, price) in levels.items()
            if OPS[op](getattr(bar, side.lower()), price)
        ]
        if hits:
            return bar.session_date.isoformat(), bar.bar_id, hits
    return None


def h1_oracle(bundle, data, brief, expected):
    symbol = brief.symbol
    rows = data["rows"]
    check([r["rank"] for r in rows] == list(range(1, len(rows) + 1)), "ranks")
    check(len({r["id"] for r in rows}) == len(rows), "scenario identities")
    summary = [
        len(rows),
        round(rows[0]["weight"] * 100, 2),
        len({tuple(r["endpoint"]) for r in rows}),
        sum(bool(r["refs"]) for r in rows),
        sum(any(ref.get("advances_stage") for ref in r["refs"]) for r in rows),
        sum(any(r.advances_stage for r in c.references) for c in brief.index_decision.counts),
        len(brief.index_decision.counts),
    ]
    check(
        summary
        == {
            "000688.SH": [668, 0.61, 17, 374, 68, 0, 4],
            "000698.SH": [762, 0.95, 15, 396, 6, 0, 3],
        }[symbol],
        summary,
    )
    raw = bundle.raw_bars
    positions = {b.bar_id: i for i, b in enumerate(raw)}
    check(
        all(r["endpoint"][0] in positions and r["endpoint"][1] in positions for r in rows),
        "missing witness",
    )
    output = dict(summary=summary, signal=raw[-1].bar_id)
    check(output["signal"] == brief.last_bar_id, "signal")
    if symbol == "000688.SH":
        crossings = []
        for rank, op, price, day, high in [*expected, [3, *expected[1][1:]]]:
            row = rows[rank - 1]
            card = next(c for c in brief.cards if c.original_rank == rank)
            check(card.scenario_id == row["id"] and not row["refs"], rank)
            check(
                any(c.side == "HIGH" and c.price == price and c.op == op for c in card.conditions),
                rank,
            )
            tail = raw[positions[row["endpoint"][1]] + 1 :]
            if rank == 1:
                check(len(tail) == 172, "first tail")
            match = first_hits(tail, {rank: ("HIGH", op, price)})
            check(match and match[0] == day and raw[positions[match[1]]].high == high, match)
            crossings.append(match)
        (ref,) = rows[7]["refs"]
        c = ref["condition"]
        check(
            (c["side"], c["op"], c["kind"], c["price"]) == ("LOW", "<", "STAGE_EXIT", 1132.326), c
        )
        output.update(crossings=crossings)
    else:
        for row in rows[:2]:
            x, y = row["endpoint"]
            check(
                [raw[positions[z]].session_date for z in (x, y)]
                == [date(2026, 11, 26), date(2026, 11, 27)],
                "terminal pivot",
            )
        check(not rows[2]["refs"], "third rank")
        matches = []
        for row in rows:
            for r in row["refs"]:
                c = r["condition"]
                if (c["side"], c["op"], c["price"]) == ("LOW", "<", expected["advance_below"]):
                    matches.append(
                        (row["rank"], "advance" if r.get("advances_stage") else c["kind"])
                    )
        check(Counter(v for _, v in matches) == {"advance": 6, "STAGE_EXIT": 65}, matches)
        check([k for k, v in matches if v == "advance"] == expected["old_ranks"], "advances")
        check(
            any(
                r["condition"]["kind"] == "INVALIDATION"
                and r["condition"]["side"] == "HIGH"
                and r["condition"]["op"] == ">="
                and r["condition"]["price"] == expected["invalidate_at_or_above"]
                for r in rows[160]["refs"]
            ),
            "161 stop",
        )
        output.update(matches=matches)
    return output


def calendar_oracle(seal):
    """Independent expected keys, including the exchange exceptions in the first week."""
    # Independently registered H2 dates, not derived from the production calendar.
    days = {
        "000688.SH": date(2025, 8, 18),
        "SPX": date(2025, 8, 18),
        "000001.SH": date(2025, 9, 8),
        "NDX": date(2025, 9, 8),
    }
    check(
        Counter((r["symbol"], r["day"]) for r in seal["H2"])
        == Counter(
            (s, (d + timedelta(days=i)).isoformat()) for s, d in days.items() for i in range(5)
        ),
        "H2 dates",
    )
    h4 = seal["H4"]
    check(len(h4) == len({(r["symbol"], r["day"]) for r in h4}) == 240, "H4 duplicate or absent")
    check(
        Counter(r["split"] for r in h4)
        == {"development": 100, "validation": 40, "evaluation": 100},
        "splits",
    )
    for s in days:
        group = Counter(r["day"][:7] for r in h4 if r["symbol"] == s)
        check(len(group) == 12 and set(group.values()) == {5}, s)
    check(seal["policy"]["H4"]["horizons"] == [5, 20], "horizons")


def maturity_grid(run, seal):
    """Record the expected sessions/availability independently of analysis and scoring."""
    from datetime import datetime

    from elliottwaver.data.calendar import load_calendar
    from elliottwaver.data.periods import covers_daily_session
    from elliottwaver.data.snapshots import SnapshotStore

    rows = []
    for symbol in seal["policy"]["H2"]:
        sample = [x for x in seal["H4"] if x["symbol"] == symbol]
        sid = sample[0]["snapshot"]
        bundle = SnapshotStore.read_archive(run / "cache/snapshots" / sid, sid)
        sessions = load_calendar(bundle.instrument, date(2025, 11, 1), date(2026, 11, 30)).sessions
        positions = {x.date: i for i, x in enumerate(sessions)}
        pairs = {r.session_date: (b, r) for b, r in zip(bundle.bars, bundle.raw_bars, strict=True)}
        for slot in sample:
            day = date.fromisoformat(slot["day"])
            idx = positions[day]
            check(
                sum(s.date.month == day.month and s.date.year == day.year for s in sessions[:idx])
                < 5,
                day,
            )
            initial = pairs[day]
            check(
                initial[1].bar_id == slot["signal"]
                and initial[1].end_at.isoformat() == slot["bar_end_at"]
                and max(b.usable_at for b in initial) == datetime.fromisoformat(slot["as_of"]),
                slot,
            )
            periods = sessions[idx : idx + 21]
            check(len(periods) == 21, symbol)
            visible = datetime.fromisoformat(slot["as_of"])
            for i, period in enumerate(periods):
                both = pairs[period.date]
                check(
                    covers_daily_session(
                        *both, bundle, period.date, period.open_at, period.close_at
                    )
                    and all(b.range_source == "OHLC" and b.usable_at <= bundle.as_of for b in both),
                    period.date,
                )
                visible = max(visible, *(b.usable_at for b in both))
                if i in (5, 20):
                    rows.append(
                        dict(symbol=symbol, day=day, horizon=i, due=period.date, available=visible)
                    )
    check(len(rows) == 480, "maturity keys")
    return rows
