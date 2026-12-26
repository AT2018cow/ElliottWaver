"""Create the pre-outcome H4 decisions. No future labels are read by this worker."""

import importlib.metadata
import inspect
import json
import resource
from collections import Counter
from datetime import datetime
from pathlib import Path
from time import monotonic

from elliottwaver.brief import attach_previous, build_brief
from elliottwaver.config import Settings
from elliottwaver.data.periods import background_bundle
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.engine.current_wave import selection_key
from elliottwaver.engine.period_evidence import compatible_source
from elliottwaver.errors import ElliottWaverError
from elliottwaver.leg_review import review_legs
from elliottwaver.multi_index import daily_evidence, wave
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.multi_index import PeriodResult
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from scripts._wave_candidate import business, frozen_source
from scripts.verify_index_decision_usability import physical_prefix
from scripts.verify_multi_index import require, sha

ARMS = ("R0", "R1", "R2", "R3", "R4", "P", "R3_daily_weekly")


def research_sources():
    # Pure daily analysis plus the two v1.3.0 multi-index projections actually used here.
    # CLI, document and presentation changes only require separate rendering validation.
    root = Path(__file__).resolve().parents[1] / "src" / "elliottwaver"
    files = {
        str(p.relative_to(root)): sha(p)
        for p in root.rglob("*.py")
        if p.relative_to(root).parts[0] not in {"cli", "visualization"}
        and p.stem
        not in {
            "multi_index",
            "multi_archive",
            "history",
            "decision_records",
            "settlement",
            "retention",
            "report_cleanup",
            "watchlist",
        }
    }
    return digest(
        [
            files,
            inspect.getsource(daily_evidence),
            inspect.getsource(wave),
            {
                k: importlib.metadata.version(k)
                for k in ("pyarrow", "numpy", "pydantic", "exchange-calendars")
            },
        ]
    )


def freeze_id(run):
    return digest(
        [
            research_sources(),
            sha(Path(__file__)),
            sha(run / "baseline-seal.json"),
            sha(Path("scripts/verify_index_decision_usability.py")),
            sha(Path("scripts/_wave_candidate.py")),
        ]
    )


def paper_root(run):
    return run / "research" / freeze_id(run)


def auxiliary(r, settings, data):
    b = r.brief
    available = [x for x in data.values() if x.instrument.canonical_symbol == b.symbol]
    if not available:
        return None, "NO_REGISTERED_SOURCE"
    raw = available[0]
    if not compatible_source(r.prepared, raw):
        return None, "CROSS_FEED"
    visible = (
        physical_prefix(raw, b.as_of) if any(x.usable_at <= b.as_of for x in raw.bars) else None
    )
    if not visible or not visible.bars:
        return None, "NO_COVERAGE"
    try:
        hours = background_bundle(visible, "60m", as_of=b.as_of)
    except ElliottWaverError:
        return None, "NO_COMPLETE_HOUR"
    if not hours.bars:
        return None, "NO_COMPLETE_HOUR"
    return review_legs(
        b,
        r.prepared,
        settings,
        b.leg_review.questions,
        context="DAILY",
        parents=(r.weekly_prepared, hours, visible),
        weekly_scope=b.leg_review.weekly_scope,
    ), "PREFIX_ONLY"


def price_sign(prepared):
    bars = prepared.raw_bars
    if len(bars) < 21 or any(t >= bars[-21].start_at for t in proof_gap_times(prepared)):
        return "UNKNOWN"
    if any(not b.is_final or b.usable_at > prepared.as_of for b in bars[-21:]):
        return "UNKNOWN"
    delta = bars[-1].close - bars[-21].close
    return "UP" if delta > 0 else "DOWN" if delta < 0 else "UNKNOWN"


def terms(row, h):
    if not row or row.remaining_bars is not None and row.remaining_bars < h:
        return []
    return [
        dict(
            id=x.level_id,
            role=x.role,
            side=x.condition.side,
            op=x.condition.op,
            price=x.condition.price,
            extreme=x.witness.extreme,
            confirmation=x.witness.confirmation,
            known=x.witness.known_at,
        )
        for x in row.levels
        if x.witness
    ]


def target(row, scenario, price):
    if not row or row.stage != "W5_DEVELOPING" or not row.endpoint or not scenario.target_zones:
        return None
    zone = scenario.target_zones[0]
    side = "UP" if zone.low > price else "DOWN" if zone.high < price else None
    if not side:
        return None
    return dict(
        direction=side,
        low=zone.low,
        high=zone.high,
        mode="AFTER_ADVANCE" if row.current not in {"UNKNOWN", side} else "ACTIVE",
        confirmed=row.endpoint.known_at,
    )


def reference_side(b, row):
    if not row:
        return []
    primary = next((c for c in b.index_decision.counts if c.scenario_id == row.scenario_id), None)
    if not primary:
        return []
    return [
        dict(
            id=digest(r),
            role=(
                "ADVANCE"
                if r.advances_stage
                else "CURRENT_EVIDENCE"
                if r.condition.kind == "CONFIRMATION"
                else r.condition.kind
            ),
            side=r.condition.side,
            op=r.condition.op,
            price=r.condition.price,
            extreme=r.extreme_raw_bar_id,
            confirmation=r.confirmation_raw_bar_id,
            known=r.known_at,
        )
        for r in primary.references
    ]


def day_reading(r, study, aux_state, streak):
    b = r.brief
    ev = b.wave_evidence
    d = b.index_decision
    rows = {c.scenario_id: c for c in ev.counts}
    scenarios = {s.scenario_id: s for s in r.ranked_before_display}
    first = r.assessments[0] if r.assessments else None
    card = b.cards[0] if b.cards else None
    if card:
        require(first and first.scenario_id == card.scenario_id, "original primary")
    old = PeriodResult(
        timeframe="1d",
        state="PUBLISHED",
        evidence=ev.cutoff,
        waves=[wave(card)] if card else [],
        quality=ev.market,
        as_of=b.as_of,
    )
    daily_evidence(b, old, r.prepared)
    if old.breach:
        require(first.tier == "ENDED", "old breach restored")
    after = study or b.leg_review
    earlier = reference_side(b, first)
    split = []
    current_keys = {}
    for reading in ev.horizons:
        h = reading.sessions
        picks = sorted(
            [rows[k] for k in reading.representatives], key=lambda x: selection_key(x, h)
        )
        pick = picks[0] if picks else None
        event = next((e for e in ev.events if e.sessions == h), None)
        conflict = (
            [dict(owner=x.scenario_id, terms=terms(rows[x.scenario_id], h)) for x in event.effects]
            if event
            else []
        )
        if event:
            require(
                pick and pick.scenario_id == event.effects[0].scenario_id, "wrong research subject"
            )
        claim = terms(pick, h)
        weekly = b.cross_timeframe.weekly_bias if b.cross_timeframe else None
        linked = bool(pick and any(x[2] == pick.scenario_id for x in b.leg_review.weekly_scope))
        week = "UNKNOWN"
        if pick and weekly in ("UP", "DOWN") and pick.advance in ("UP", "DOWN"):
            week = ("EXACT" if linked else "ALIGNED") if weekly == pick.advance else "OPPOSITE"
        changed = next(
            (c for c in b.evolution.changes if pick and c.owner == pick.scenario_id), None
        )
        key = (h, changed.lineage if changed else pick.structure_key if pick else None)
        n = streak.get(key, 0) + 1 if pick else 0
        if pick:
            current_keys[key] = n
        checks = [
            c
            for q, c in zip(after.questions, after.checks, strict=True)
            if pick and q.owner == pick.scenario_id
        ]
        for arm in ARMS:
            baseline = arm == "R0"
            price = arm == "P"
            who = first if baseline else None if price else pick
            direction = (
                (card.next_leg_bias if card else "UNKNOWN")
                if baseline
                else price_sign(r.prepared)
                if price
                else reading.direction
            )
            if who and who.remaining_bars is not None and who.remaining_bars < h:
                direction = "UNKNOWN"
            enabled = arm in ("R2", "R3", "R4", "R3_daily_weekly")
            check = (
                after if arm in ("R3", "R4") else b.leg_review if arm == "R3_daily_weekly" else None
            )
            levels = earlier if baseline else [] if price else claim
            if who and who.remaining_bars is not None and who.remaining_bars < h:
                levels = []
            selected_event = (
                event if enabled and event and all(t["terms"] for t in conflict) else None
            )
            hypothesis = (
                digest(
                    [
                        b.symbol,
                        h,
                        who.structure_key,
                        [
                            (
                                x["role"],
                                x["side"],
                                x["op"],
                                x["price"],
                                x["extreme"],
                                x["confirmation"],
                            )
                            for x in levels
                        ],
                    ]
                )
                if who
                else None
            )
            row = dict(
                arm=arm,
                horizon=h,
                direction=direction,
                reason=("ORIGINAL" if baseline else "PRICE_20" if price else reading.reason),
                owner=who.scenario_id if who else None,
                stage=who.stage if who else None,
                tier=who.tier if who else None,
                hypothesis=hypothesis,
                levels=levels,
                target=target(who, scenarios[who.scenario_id], b.latest_price)
                if who and levels
                else None,
                event=selected_event,
                participants=conflict if selected_event else [],
                check=check,
                auxiliary=aux_state if arm in ("R3", "R4") else None,
                evolution=changed if arm == "R4" else None,
                provenance="PRICE" if price else "FROZEN_DATA_REPLAY",
                streak=n if arm == "R4" else None,
                weekly=week if not baseline and not price else None,
                required="VERIFIED"
                if check
                and all(c.status == "VERIFIED" for c in checks)
                and checks
                and check == after
                else "PENDING"
                if check
                else None,
            )
            split.append(row)
    streak.clear()
    streak.update(current_keys)
    return dict(
        symbol=b.symbol,
        session=b.market_asof,
        feed=b.feed,
        market=r.prepared.instrument.market,
        cutoff=b.as_of,
        signal=r.prepared.raw_bars[-1].bar_id,
        close=b.latest_price,
        atr=b.decision_atr,
        periods=d.periods,
        search=b.status,
        market_state=ev.market,
        pool=ev.pool,
        tiers=ev.tiers,
        original_rank=first.scenario_id if first else None,
        old_breach=old.breach,
        earlier_terms=earlier,
        missing_challengers=sum(
            c.right not in {x.scenario_id for x in d.counts} for c in ev.contrasts
        ),
        changes=Counter(c.kind for c in b.evolution.changes),
        forecasts=bool(b.forecasts),
        policy=ev.policy,
        original=digest(business(b)),
        rows=split,
    )


def grid(seal):
    return sorted(seal["H4"], key=lambda x: (x["day"][:7], x["symbol"], x["day"]))


def verify_slot(folder, slot, upstream):
    record = json.loads((folder / "cell.json").read_bytes())
    require(record["slot"] == slot and record["upstream"] == upstream, folder)
    require(record["frozen"] == sha(folder / "frozen.json"), folder)
    frozen = json.loads((folder / "frozen.json").read_bytes())
    require(
        (frozen["signal"], frozen["session"], frozen["symbol"])
        == (slot["signal"], slot["day"], slot["symbol"])
        and datetime.fromisoformat(frozen["cutoff"]) == datetime.fromisoformat(slot["as_of"]),
        folder,
    )
    require(
        len(frozen["rows"]) == 14
        and {(r["arm"], r["horizon"]) for r in frozen["rows"]}
        == {(arm, h) for arm in ARMS for h in (5, 20)},
        folder,
    )
    path = folder / record["path"]
    require(sha(path / "manifest.json") == record["manifest"], folder)
    b, main = read_brief_report(path, expected_digest=record["brief"])
    require(
        b.input_snapshot_id == record["prepared"] and digest(business(b)) == frozen["original"],
        folder,
    )
    require(
        b.wave_evidence.policy == frozen["policy"]
        and b.as_of == datetime.fromisoformat(slot["as_of"]),
        folder,
    )
    for row in frozen["rows"]:
        for term in row["levels"]:
            require(datetime.fromisoformat(term["known"]) <= b.as_of, "future decision witness")
    return b, main, frozen


def freeze(args, seal):
    run = args.run.resolve()
    base = paper_root(run)
    code = package_source_digest()
    inputs = json.loads((run / "inputs.json").read_bytes())
    aux = {k: frozen_source(run, v["snapshot"]) for k, v in inputs["M3"].items()}
    settings = Settings(
        analysis={"engine_profile": "classical_v1"},
        cache={"directory": base / "cache"},
        output={"directory": base / "reports"},
    )
    prior = None
    marker = None
    roots = {}
    streak = {}
    receipts = []
    for slot in grid(seal):
        day, symbol = slot["day"], slot["symbol"]
        if args.month and day[:7] != args.month or args.symbol and symbol != args.symbol:
            continue
        if args.split and slot["split"] != args.split:
            continue
        group = day[:7], symbol
        if group != marker:
            marker = group
            prior = None
            streak = {}
            upstream = digest([base.name, slot["snapshot"], group, settings])
            source = frozen_source(run, slot["snapshot"])
            roots[group] = upstream
        started = monotonic()
        folder = base / symbol / day
        cell = folder / "cell.json"
        req = AnalysisRequest(
            symbol=symbol,
            as_of=slot["as_of"],
            mode="FROZEN_DATA_REPLAY",
            bar_end_at=slot["bar_end_at"],
        )
        prefix = physical_prefix(source, req.as_of)
        require(prefix.raw_bars[-1].bar_id == slot["signal"], "signal cap")
        if cell.exists():
            require(args.resume, "frozen day already exists, use --resume")
        else:
            raw = build_brief(req, prefix, settings)
            previous, previous_result, previous_source = prior or (None, None, None)
            r = attach_previous(
                raw,
                previous,
                previous_source=previous_source,
                current_source=prefix,
                previous_result=previous_result,
            )
            require(
                r.brief.wave_evidence.horizons == raw.brief.wave_evidence.horizons
                and r.brief.wave_evidence.events == raw.brief.wave_evidence.events,
                "history changed independent decision",
            )
            check, state = auxiliary(raw, settings, aux)
            outcome = day_reading(r, check, state, streak)
            path = publish_brief(r, folder / "reports", formats=())
            read_brief_report(path, expected_digest=r.brief.brief_digest)
            atomic_write(folder / "frozen.json", canonical_json(outcome))
            record = dict(
                slot=slot,
                code=code,
                upstream=upstream,
                prepared=r.brief.input_snapshot_id,
                brief=r.brief.brief_digest,
                manifest=sha(path / "manifest.json"),
                path=str(path.relative_to(folder)),
                frozen=sha(folder / "frozen.json"),
                pool=digest(r.assessments),
                elapsed=monotonic() - started,
                peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
            atomic_write(cell, canonical_json(record))
            del raw, r
        b, main, frozen = verify_slot(folder, slot, upstream)
        prior = b, main, prefix
        streak = {}
        for row in frozen["rows"]:
            if row["arm"] == "R4" and row["owner"]:
                key = (
                    row["evolution"]["lineage"]
                    if row["evolution"]
                    else next(
                        r.structure_key
                        for r in b.wave_evidence.counts
                        if r.scenario_id == row["owner"]
                    )
                )
                streak[row["horizon"], key] = row["streak"]
        upstream = sha(cell)
        receipts.append((symbol, day, upstream))
        print(
            "frozen",
            symbol,
            day,
            len(receipts),
            round(monotonic() - started, 2),
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            flush=True,
        )
        if args.limit and len(receipts) >= args.limit:
            return
    require(receipts, "no H4 dates selected")
    require(base.name == freeze_id(run), "research inputs changed during freeze")
    if not (args.symbol or args.month or args.split):
        require(len(receipts) == 240 and len(roots) == 48, "incomplete H4 grid")
        atomic_write(
            base / "seal.json",
            canonical_json(
                dict(
                    identity=base.name,
                    receipts=receipts,
                    config=settings,
                    script=sha(Path(__file__)),
                    baseline=sha(run / "baseline-seal.json"),
                )
            ),
        )


def frozen_inputs(run, seal):
    base = paper_root(run)
    registration = json.loads((base / "seal.json").read_bytes())
    slots = grid(seal)
    require(
        len(slots) == len(registration["receipts"]) == 240
        and registration["identity"] == base.name
        and registration["script"] == sha(Path(__file__))
        and registration["baseline"] == sha(run / "baseline-seal.json"),
        "study identity changed",
    )
    marker = None
    for slot, (symbol, day, checksum) in zip(slots, registration["receipts"], strict=True):
        require((symbol, day) == (slot["symbol"], slot["day"]), "key order changed")
        group = day[:7], symbol
        if group != marker:
            marker = group
            upstream = digest([base.name, slot["snapshot"], group, registration["config"]])
        folder = base / symbol / day
        require(sha(folder / "cell.json") == checksum, folder)
        _, _, frozen = verify_slot(folder, slot, upstream)
        upstream = checksum
        yield slot, frozen
