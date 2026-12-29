"""Physical daily prefixes, simulated receipts, independent linear crossing checks."""

import gc
import json
import operator
import resource
import shutil
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from elliottwaver.brief import attach_previous, build_brief
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.decision_records import business_receipt
from elliottwaver.history import HistoryStore
from elliottwaver.retention import cleanup
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from scripts._wave_candidate import frozen_source
from scripts._wave_expiry import settled
from scripts.verify_multi_index import sha


def read(p):
    return json.loads(p.read_bytes())


def save(p, v):
    if p.exists():
        assert read(p) == json.loads(canonical_json(v)), p
    else:
        atomic_write(p, canonical_json(v))


def material(base, sym):
    DATA = json.loads((base / "inputs.json").read_bytes())["M2"]
    sid = DATA[sym]["snapshot"]
    b = frozen_source(base, sid)
    assert b.snapshot_id == sid and b.instrument.canonical_symbol == sym
    assert not (
        b.factors
        or b.auxiliary
        or (b.daily_context and b.daily_context != b.raw_bars)
        or b.provenance.adjustment != "none"
    )
    assert all(a.bar_id == r.bar_id for a, r in zip(b.bars, b.raw_bars, strict=True))
    dates = [r.session_date for r in b.raw_bars]
    cal = load_calendar(b.instrument, dates[-100], dates[-1])
    assert [
        s.date for s in cal.sessions if s.trading_segments and dates[-100] <= s.date <= dates[-1]
    ] == dates[-100:], (sym, dates[-100:])
    return b


def prefix(b, n):
    # n=1..60 for issue, 61..80 for final maturities. Last session reserved for boundary checks.
    end = len(b.bars) - 81 + n
    rows = tuple(x.model_copy(update={"observed_at": x.usable_at}) for x in b.raw_bars[:end])
    stamp = rows[-1].usable_at + timedelta(seconds=3)
    last = rows[-1].session_date
    meta = b.provenance.model_copy(
        update=dict(
            basis_date=last,
            requested_end=last,
            fetched_at=stamp,
            coverage_end=last,
            price_coordinate_id=digest(
                [b.instrument.instrument_id, last, b.provenance.feed, "SIMULATION"]
            ),
        )
    )
    return MarketDataBundle.model_validate(
        dict(
            instrument=b.instrument,
            bars=rows,
            raw_bars=rows,
            daily_context=rows if b.daily_context else (),
            raw_daily_context=rows if b.daily_context else (),
            sessions=tuple(d for d in b.sessions if d <= last),
            as_of=stamp,
            provenance=meta,
        )
    )


def analysis(b, cfg):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return b.as_of.astimezone(tz)

    req = AnalysisRequest(
        symbol=b.instrument.canonical_symbol, as_of=b.as_of, evidence_as_of=b.as_of
    )
    from uuid import UUID

    ids = iter(UUID(digest([b.snapshot_id, i])[:32]) for i in range(100))
    with (
        patch("elliottwaver.brief.datetime", Clock),
        patch("elliottwaver.service.datetime", Clock),
        patch("elliottwaver.service.uuid4", lambda: next(ids)),
    ):
        return build_brief(req, b, cfg)


def audit(raw):
    bars = raw.prepared.raw_bars
    indexes = {x.bar_id: i for i, x in enumerate(bars)}
    c = Counter()
    ops = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
    for r in raw.assessments:
        c[r.tier] += 1
        if not r.endpoint or r.has_gap:
            assert r.tier not in ("BOUNDARY", "OBSERVABLE")
            continue
        start = indexes[r.endpoint.extreme] + 1
        for level in r.levels:
            k = level.condition
            hit = next(
                (x for x in bars[start:] if ops[k.op](getattr(x, k.side.lower()), k.price)), None
            )
            assert (hit.bar_id if hit else None) == (level.hit.raw_id if level.hit else None), (
                r.rank,
                k,
            )
            c["checked"] += 1
            if hit and level.role in {"STAGE_EXIT", "INVALIDATION"}:
                assert r.tier == "ENDED"
                c["breach"] += 1
            if r.rank > 3:
                c["hidden_levels"] += 1
    return dict(c)


def config(path):
    return Settings(
        analysis={"engine_profile": "classical_v1"},
        cache={"directory": path / "cache"},
        output={"directory": path / "reports", "retention": {"enabled": path.name == "five"}},
    )


def step(folder, n, s, prior):
    cfg = config(folder)
    h = HistoryStore(cfg.cache.directory)
    store = SnapshotStore(h.root)
    raw = analysis(s, cfg)
    assert (
        raw.brief.last_bar_id == s.raw_bars[-1].bar_id
        and raw.brief.market_asof == s.bars[-1].session_date
    )
    checks = audit(raw)
    for part in (s, raw.prepared, raw.weekly_prepared):
        if part:
            store.save(part)
    row = h.previous(raw.brief)
    prev, compare = h.load_report(row) if row else (None, None)
    assert (prev.brief_digest if prev else None) == (prior[-1]["digest"] if prior else None)
    run = attach_previous(
        raw,
        prev,
        retained_readable_at=business_receipt(h.root, Path(row["report_path"]), prev)
        if prev
        else None,
        previous_result=compare,
        previous_source=store.load(prev.source_snapshot_id) if prev else None,
        current_source=s,
    )
    b = run.brief
    root = cfg.output.directory
    path = publish_brief(run, root, clock=lambda: s.as_of)
    key = digest([s.snapshot_id, b.as_of])
    h.register(b, path, request_key=key)
    assert read_brief_report(path)[0] == b
    removed = cleanup(root, cfg, s.as_of)
    keep = ([t["folder"] for t in prior] + [path.name])[-5 if folder.name == "five" else -60 :]
    assert sorted(p.parent.name for p in root.glob("*/archive/brief/*/brief.json")) == sorted(
        keep
    ), (n, keep)
    assert len(removed) == int(folder.name == "five" and n > 5), (n, removed)
    assert b.evolution and b.index_decision and b.index_guidance
    return dict(
        folder=path.name,
        symbol=b.symbol,
        day=str(b.market_asof),
        digest=b.brief_digest,
        report=sha(path / "manifest.json"),
        receipt=sha(path / "issuance.json"),
        asof=s.as_of.isoformat(),
        key=key,
        source=s.snapshot_id,
        signal=b.last_bar_id,
        pool=digest(raw.assessments),
        analysis=raw.result.result_digest,
        ranked=digest(raw.ranked_before_display),
        status=b.status,
        proof=checks,
        count=len(raw.assessments),
        plan=digest(b.index_guidance),
        history=digest(b.evolution),
        previous=digest(b.previous),
        observed=digest(b.index_decision),
        watch_count=len(b.index_decision.watches) + len(b.evolution.additional),
        plan_count=sum(t.plan is not None for t in b.index_guidance.tracks),
        market=b.reading.market.state,
    )


def load_day(path, r, expired):
    h = HistoryStore(path / "cache", read_only=True)
    row = h.by_digest(r["digest"])
    b = h.load(row)
    p = Path(row["report_path"])
    assert p.name == r["folder"] and (not p.exists()) == expired
    assert bool(row.get("expired")) == expired
    assert h.lookup_issuance(r["key"]) == (p, r["digest"])
    assert business_receipt(h.root, p, b) == datetime.fromisoformat(r["asof"])
    assert (
        b.brief_digest == r["digest"]
        and digest(b.evolution) == r["history"]
        and digest(b.index_decision) == r["observed"]
        and digest(b.index_guidance) == r["plan"]
    )
    if not expired:
        assert sha(p / "manifest.json") == r["report"] and sha(p / "issuance.json") == r["receipt"]
    return h, b, p


def recover_day(root):
    """The atomic day record commits both history and retention changes."""
    pending = root / "pending"
    scratch = root / "checkpoint.tmp"
    if scratch.exists():
        shutil.rmtree(scratch)
    if not pending.exists():
        return
    day = read(pending / "day.json")
    folder = root / "five"
    if day > 1 and not (pending / "five").is_dir():
        raise ValueError("missing pre-day snapshot")
    if not (root / f"day-{day:02d}.json").exists():
        # Keep the backup intact even if a second interruption hits the restore.
        if folder.exists():
            shutil.rmtree(folder)
        if (pending / "five").exists():
            shutil.copytree(pending / "five", folder)
    pending.rename(scratch)
    shutil.rmtree(scratch)


def begin_day(root, n):
    # There are no open SQLite writers between steps. Copy the entire private
    # state, including any WAL and issued reports, before mutating either.
    scratch = root / "checkpoint.tmp"
    scratch.mkdir()
    if (root / "five").exists():
        shutil.copytree(root / "five", scratch / "five")
    save(scratch / "day.json", n)
    scratch.rename(root / "pending")


def segment(inputs, root, sym, limit):
    recover_day(root)
    b = material(inputs, sym)
    prior = []
    folder = root / "five"
    for n in range(1, limit + 1):
        record = root / f"day-{n:02d}.json"
        if record.exists():
            old = read(record)
            if old["upstream"] != digest(prior) or old["row"]["signal"] != b.bars[n - 82].bar_id:
                raise ValueError("bad daily checkpoint")
            prior.append(old["row"])
            continue
        begin_day(root, n)
        start = monotonic()
        row = step(folder, n, prefix(b, n), prior)
        save(
            record,
            dict(
                upstream=digest(prior),
                row=row,
                elapsed=monotonic() - start,
                rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            ),
        )
        recover_day(root)
        prior.append(row)
        print(sym, n, row["day"], round(monotonic() - start, 2), flush=True)
        gc.collect()
    if limit == 60:
        for n, row in enumerate(prior, 1):
            h, issued, p = load_day(folder, row, n <= 55)
            for horizon in (5, 20):
                future = prefix(b, n + horizon)
                due = future.raw_bars[-1].session_date
                if (
                    issued.index_decision.periods
                    and issued.index_decision.periods[horizon - 1].end_session != due
                ):
                    raise ValueError("wrong due session")
                result = settled(h, future, row["digest"], p)
                save(
                    root / "score" / f"{n:02d}-{horizon}.json",
                    dict(due=str(due), snapshot=future.snapshot_id, rows=result),
                )


if __name__ == "__main__":
    import elliottwaver

    source, inputs, root, sym, limit = sys.argv[1:]
    assert Path(elliottwaver.__file__).resolve().is_relative_to(Path(source) / "src")
    segment(Path(inputs), Path(root), sym, int(limit))
