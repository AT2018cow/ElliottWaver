"""Replay the registered Chinese and US index sessions and their horizon baselines offline."""

import argparse
import json
import operator
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from elliottwaver.brief import attach_previous, build_brief
from elliottwaver.config import DEFAULT_DELAYED_ACCESS_BUFFER_MINUTES, Settings
from elliottwaver.data.calendar import Session, load_calendar
from elliottwaver.data.periods import coherent_bar_prices, covers_daily_session, daily_window
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.index_guidance import observe_plan
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.report_index import write_report_index

# Registered before inspecting any outcome. Use verified source files, never a network fetch.
COHORTS = {
    "000688.SH": (
        "development",
        date(2025, 8, 18),
        "386e1f23af90a90e5d4dfddfc8b496d33f5fe32f876a8d1b495d2775d04d0242",
    ),
    "SPX": (
        "development",
        date(2025, 8, 18),
        "eb78a2caba3a47f9db7a3881ad72be1ca765adc0c06f101c01148b2580a1a9e7",
    ),
    "000001.SH": (
        "independent",
        date(2025, 9, 8),
        "49ae904202ac177c063b421c437df88b7ba1bc572c80c804341d0f9df3ffc66d",
    ),
    "NDX": (
        "independent",
        date(2025, 9, 8),
        "7a54a102f68376217e8c9bf4ff412d4cdcb2f2f74933ce74ccb17ccbd0a60928",
    ),
}


def physical_prefix(source, cutoff):
    pairs = [
        (bar, raw)
        for bar, raw in zip(source.bars, source.raw_bars, strict=True)
        if max(bar.usable_at, raw.usable_at) <= cutoff
    ]
    return source.model_copy(
        update={
            "as_of": cutoff,
            "bars": tuple(b for b, _ in pairs),
            "raw_bars": tuple(r for _, r in pairs),
            "expected_bar_starts": tuple(
                t for t in source.expected_bar_starts if t <= pairs[-1][0].start_at
            ),
        }
    )


def reading_signature(brief):
    decision = brief.index_decision
    watches = [
        (
            w.terms.model_dump(exclude={"origin_snapshot"}),
            w.state,
            w.short_state,
            w.touches,
            w.checked_through,
            w.first_gap_reason,
        )
        for w in decision.watches
    ]
    tracks = [
        (
            t.observation,
            t.plan.model_dump(exclude={"source_snapshot_id", "plan_id", "parent_plan_id"})
            if t.plan
            else None,
        )
        for t in brief.index_guidance.tracks
    ]
    previous = brief.previous
    return digest(
        [
            brief.input_snapshot_id,
            decision.model_dump(exclude={"watches"}),
            watches,
            tracks,
            (previous.input_change, previous.data_revision, previous.change) if previous else None,
        ]
    )


def baseline(source, pairs, periods, direction, price, atr):
    if direction not in {"UP", "DOWN"} or not atr or not periods:
        return "INELIGIBLE"
    for p in periods:
        pair = pairs.get(p.end_session)
        if (
            not pair
            or not covers_daily_session(*pair, source, p.end_session, p.start_at, p.end_at)
            or not coherent_bar_prices(*pair, source.provenance.adjustment)
            or any(b.range_source != "OHLC" or b.usable_at > source.as_of for b in pair)
        ):
            return "INCOMPLETE"
        up = pair[0].high >= price + atr
        down = pair[0].low <= price - atr
        if up and down:
            return "AMBIGUOUS"
        if up or down:
            return "TARGET_FIRST" if up == (direction == "UP") else "EXIT_FIRST"
    return "NEITHER"


def _raw_hit(condition, raw):
    compare = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
    return compare[condition.op](getattr(raw, condition.side.lower()), condition.price)


def event_outcome(ref, periods, source, pairs, cutoff):
    """An independent raw-bar oracle for a frozen condition on an unadjusted index."""
    if not periods:
        return {"state": "NO_WINDOW"}
    for number, p in enumerate(periods, 1):
        if p.end_at > cutoff:
            return {"state": "WAITING"}
        pair = pairs.get(p.end_session)
        if (
            not pair
            or not covers_daily_session(*pair, source, p.end_session, p.start_at, p.end_at)
            or not coherent_bar_prices(*pair, source.provenance.adjustment)
            or max(b.usable_at for b in pair) > cutoff
            or ref.condition.side != "CLOSE"
            and any(b.range_source != "OHLC" for b in pair)
        ):
            return {"state": "INCOMPLETE"}
        raw = pair[1]
        if _raw_hit(ref.condition, raw):
            return {
                "state": "TOUCHED",
                "session": p.end_session,
                "bar": raw.bar_id,
                "sessions_to_touch": number,
            }
    return {"state": "EXPIRED"}


def _watch_outcome(terms, periods, source, pairs, cutoff):
    references = terms.count.references
    buffer = terms.daily_buffer_minutes or DEFAULT_DELAYED_ACCESS_BUFFER_MINUTES
    sessions = set(source.sessions)
    missing = False
    seen_at = terms.issued_at
    for period in periods:
        day, opened, closed = period.end_session, period.start_at, period.end_at
        if daily_window(Session(day, opened, closed), source, buffer)[2] > cutoff:
            return ("INCOMPLETE" if missing else "WAITING"), ()
        pair = pairs.get(day)
        if (
            pair is None
            or day not in sessions
            or not covers_daily_session(*pair, source, day, opened, closed)
            or not coherent_bar_prices(*pair, source.provenance.adjustment)
            or any(row.usable_at > cutoff for row in pair)
        ):
            missing = True
            continue
        seen_at = max(seen_at, *(row.usable_at for row in pair))
        has_range = all(row.range_source == "OHLC" for row in pair)
        eligible = [
            (i, ref)
            for i, ref in enumerate(references)
            if has_range or ref.condition.side == "CLOSE"
        ]
        missing |= len(eligible) < len(references)
        first = [(i, ref) for i, ref in eligible if _raw_hit(ref.condition, pair[1])]
        if first:
            wicks = [ref for _, ref in first if ref.condition.side != "CLOSE"]
            unlike_wicks = {ref.condition.side for ref in wicks} == {"HIGH", "LOW"} and len(
                {(ref.condition.kind, bool(ref.advances_stage)) for ref in wicks}
            ) > 1
            state = "INCOMPLETE" if missing else "AMBIGUOUS" if unlike_wicks else "TOUCHED"
            return state, tuple((i, day, pair[1].bar_id, seen_at) for i, _ in first)
    return ("INCOMPLETE" if missing else "EXPIRED"), ()


def audit_watch_rows(brief, source, pairs):
    results = []
    for watch in brief.index_decision.watches:
        if watch.state in {"REVISED", "NOT_COMPARABLE", "POLICY_CHANGED"}:
            continue
        frozen = watch.terms
        short = frozen.periods[: frozen.short_sessions]
        touches = tuple(
            (h.reference_index, h.session, h.raw_bar_id, h.observable_at) for h in watch.touches
        )
        short_touches = tuple(t for t in touches if t[1] <= short[-1].end_session)
        for periods, state, actual_touches in (
            (short, watch.short_state, short_touches),
            (frozen.periods, watch.state, touches),
        ):
            expected_state, expected_touches = _watch_outcome(
                frozen, periods, source, pairs, brief.as_of
            )
            if (state, actual_touches) != (expected_state, expected_touches):
                raise ValueError(
                    f"{brief.market_asof} {watch.watch_id[:12]} {len(periods)}-session watch:"
                    f" expected {expected_state} {expected_touches}, got {state} {actual_touches}"
                )
        results.append(watch.state)
    return Counter(results)


def horizons(brief, source, pairs):
    result = []
    for track in brief.index_guidance.tracks:
        n = track.holding_sessions
        periods = brief.index_decision.periods[:n]
        direction = brief.index_guidance.direction
        row = {
            "sessions": n,
            "grid_baseline": baseline(
                source, pairs, periods, direction, brief.latest_price, brief.decision_atr
            ),
            "due": periods[-1].end_session if periods else None,
            "formal": track.observation.reason,
            "paired_baseline": None,
            "activation_sessions_elapsed": None,
            "paired_outcome": None,
            "next_observation": None,
        }
        decision = brief.index_decision
        if decision.events:
            event = decision.events[0]
            count = next(c for c in decision.counts if c.scenario_id == event.owner)
            row["next_observation"] = event_outcome(
                count.references[event.reference_index], periods, source, pairs, source.as_of
            )
        plan = track.plan
        if plan and plan.decision_session == brief.market_asof:
            observed, _ = observe_plan(plan, source)
            row.update(formal=observed.state, quality=observed.quality)
            if observed.activation_session and observed.due_session:
                after = tuple(
                    p
                    for p in plan.periods
                    if observed.activation_session < p.end_session <= observed.due_session
                )
                row["activation_sessions_elapsed"] = sum(
                    p.end_session <= observed.activation_session for p in plan.periods
                )
                row["paired_baseline"] = baseline(
                    source, pairs, after, "UP", observed.activation_price, plan.atr
                )
                if observed.quality == "OK" and row["paired_baseline"] not in {
                    "INCOMPLETE",
                    "INELIGIBLE",
                }:
                    row["paired_outcome"] = {
                        "TARGET_REACHED": "TARGET_FIRST",
                        "INVALIDATED": "EXIT_FIRST",
                        "STAGE_EXIT": "EXIT_FIRST",
                        "EXPIRED": "NEITHER",
                        "AMBIGUOUS": "AMBIGUOUS",
                    }.get(observed.state)
        result.append(row)
    return result


def replay(symbol, store, archive_cache, directory, settings, identity):
    split, start, snap = COHORTS[symbol]
    if (
        not (store.root / "snapshots" / snap).is_dir()
        and (archive_cache / "snapshots" / snap).is_dir()
    ):
        store = SnapshotStore(archive_cache)
    source = store.load(snap)
    assert source.instrument.canonical_symbol == symbol and source.timeframe == "1d"
    end = start + timedelta(days=4)
    grid = tuple(
        day for day in load_calendar(source.instrument, start, end).dates if start <= day <= end
    )
    if len(grid) != 5:
        raise ValueError("registered sample must contain five exchange sessions")
    pairs = {b.session_date: (b, r) for b, r in zip(source.bars, source.raw_bars, strict=True)}
    report = directory / (symbol + ".json")
    if report.exists():
        old = json.loads(report.read_text())
        if (
            old.get("identity") == identity
            and old.get("snapshot") == snap
            and old.get("rows_sha256") == digest(old.get("rows"))
            and [r["day"] for r in old["rows"]] == [d.isoformat() for d in grid]
        ):
            return old["rows"]
    rows = []
    last = None
    clipped_last = None
    previous_prefix = None
    for day in grid:
        base = {"symbol": symbol, "split": split, "day": day}
        if day not in pairs:
            rows.append({**base, "status": "MISSING_SIGNAL_BAR", "horizons": []})
            continue
        bar, raw = pairs[day]
        cutoff = max(bar.usable_at, raw.usable_at)
        request = AnalysisRequest(
            symbol=symbol, as_of=cutoff, bar_end_at=bar.end_at, mode="FROZEN_DATA_REPLAY"
        )
        prefix = physical_prefix(source, cutoff)
        run = build_brief(request, source, settings)
        run = attach_previous(
            run,
            last.brief if last else None,
            previous_result=last.result if last else None,
            previous_source=source if last else None,
            current_source=source,
        )
        clipped = build_brief(request, prefix, settings)
        clipped = attach_previous(
            clipped,
            clipped_last.brief if clipped_last else None,
            previous_result=clipped_last.result if clipped_last else None,
            previous_source=previous_prefix,
            current_source=prefix,
        )
        b = run.brief
        Brief.model_validate_json(b.model_dump_json())
        decision = b.index_decision
        if reading_signature(b) != reading_signature(clipped.brief):
            raise ValueError(f"prefix changed the reading for {symbol} {day}")
        if symbol == "000688.SH" and day in grid[:2]:
            sample = publish_brief(run, directory / "tryout" / identity, formats=("html", "md"))
            read_brief_report(sample, expected_digest=b.brief_digest)
            write_report_index(sample.parents[2])
            base["sample_report"] = (sample / "index.html").relative_to(directory).as_posix()
        rows.append(
            {
                **base,
                "status": b.status,
                "cutoff": cutoff,
                "prefix_equal": True,
                "digest": b.brief_digest,
                "input": b.input_snapshot_id,
                "qualified": decision.competition.qualified_count,
                "opposing": decision.competition.opposing,
                "unresolved": decision.competition.unresolved,
                "market": b.reading.market.state,
                "direction": b.index_guidance.direction,
                "events": len(decision.events),
                "advances": sum(
                    bool(r.advances_stage) for c in decision.counts for r in c.references
                ),
                "watches": audit_watch_rows(b, source, pairs),
                "horizons": horizons(b, source, pairs),
            }
        )
        last, clipped_last, previous_prefix = run, clipped, prefix
        print(f"{symbol} {day} {b.status} prefix verified", flush=True)
    atomic_write(
        report,
        canonical_json(
            {"identity": identity, "snapshot": snap, "rows": rows, "rows_sha256": digest(rows)}
        ),
    )
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".cache/elliottwaver"))
    parser.add_argument(
        "--archive-cache",
        type=Path,
        default=Path("reports/index-execution-validation/2026-11-25-spx-spy-v1/cache"),
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--symbol", choices=COHORTS)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    settings = Settings.model_validate({"analysis": {"engine_profile": "classical_v1"}})
    identity = digest(
        [
            settings.computation_hash,
            settings.index_guidance_policy_hash,
            package_source_digest(),
            Path(__file__).read_text(),
        ]
    )
    store = SnapshotStore(args.cache)
    all_rows = []
    for symbol in [args.symbol] if args.symbol else COHORTS:
        all_rows.extend(replay(symbol, store, args.archive_cache, args.out, settings, identity))
    if not args.symbol:
        atomic_write(
            args.out / "summary.json",
            canonical_json(
                {
                    "mode": "FROZEN_DATA_REPLAY",
                    "identity": identity,
                    "registered": len(all_rows),
                    "prefix_equal": sum(bool(r.get("prefix_equal")) for r in all_rows),
                    "periods": {
                        split: {
                            str(n): {
                                "formal": Counter(
                                    h["formal"]
                                    for r in all_rows
                                    if r["split"] == split
                                    for h in r["horizons"]
                                    if h["sessions"] == n
                                ),
                                "grid_baseline": Counter(
                                    h["grid_baseline"]
                                    for r in all_rows
                                    if r["split"] == split
                                    for h in r["horizons"]
                                    if h["sessions"] == n
                                ),
                                "paired": sum(
                                    h["paired_outcome"] is not None
                                    for r in all_rows
                                    if r["split"] == split
                                    for h in r["horizons"]
                                    if h["sessions"] == n
                                ),
                            }
                            for n in (5, 20)
                        }
                        for split in ("development", "independent")
                    },
                }
            ),
        )


if __name__ == "__main__":
    main()
