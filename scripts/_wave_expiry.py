"""Run two isolated 22-session simulated LIVE lineages. Never target the daily root."""

import json
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from elliottwaver.brief import attach_previous, build_brief
from elliottwaver.config import Settings
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.decision_records import business_receipt
from elliottwaver.history import HistoryStore
from elliottwaver.retention import cleanup
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.settlement import SettlementStore
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.wave_history import settle_wave_history
from scripts.verify_multi_index import require, sha


def inputs(symbol):
    sample = demo_bundle(symbol)
    cal = load_calendar(sample.instrument, date(2024, 1, 2), date(2025, 12, 5))
    first = next(i for i, s in enumerate(cal.sessions) if s.date == date(2025, 8, 29))
    sessions = cal.sessions[first + 1 - len(sample.bars) :]
    tape = []
    for j, s in enumerate(sessions[: len(sample.bars) + 21]):
        template = sample.bars[min(j, len(sample.bars) - 1)]
        start, end, known = bar_window(s, sample.instrument.market)
        tape.append(
            template.model_copy(
                update=dict(
                    start_at=start,
                    end_at=end,
                    available_at=known,
                    observed_at=known,
                    session_date=s.date,
                )
            )
        )
        if j + 1 < len(sample.bars):
            continue
        cutoff = known + timedelta(seconds=3)
        yield MarketDataBundle.model_validate(
            {
                **sample.model_dump(),
                "as_of": cutoff,
                "bars": tuple(tape),
                "raw_bars": tuple(tape),
                "sessions": tuple(x.date for x in sessions),
                "provenance": sample.provenance.model_copy(
                    update=dict(
                        calendar_version=cal.version,
                        basis_date=s.date,
                        requested_start=sessions[0].date,
                        requested_end=s.date,
                        fetched_at=known,
                    )
                ),
            }
        )


def generate(source, cfg):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return source.as_of.astimezone(tz)

    request = AnalysisRequest(
        symbol=source.instrument.canonical_symbol, as_of=source.as_of, evidence_as_of=source.as_of
    )
    with patch("elliottwaver.brief.datetime", Clock):
        return build_brief(request, source, cfg, include_weekly=False, check_windows=False)


def size(folder):
    sizes = [p.stat() for p in folder.rglob("*") if p.is_file()]
    return [sum(f.st_size for f in sizes), sum(f.st_blocks * 512 for f in sizes)]


def inventory(root):
    return {
        str(p.relative_to(root)): dict(
            hash=sha(p), size=p.stat().st_size, allocated=p.stat().st_blocks * 512
        )
        for p in root.glob("*/archive/*/[0-9]*/*")
        if p.is_file()
    }


def settled(history, snapshot, first, report):
    row = history.by_digest(first)
    b = history.load(row)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return snapshot.as_of.astimezone(tz)

    # Recompute each maturity independently. Never use a later SQLite revision to grade an earlier day.
    with tempfile.TemporaryDirectory() as scratch, patch("elliottwaver.settlement.datetime", Clock):
        ledger = SettlementStore(Path(scratch))
        ledger.root = history.root
        ledger.register_brief(b, report)
        result = ledger.settle_brief(b, report, snapshot)
        terms = ledger.settle_index_guidance(b, snapshot, receipt_cutoff=snapshot.as_of)
        for event in result:
            require(event["report_path"] == str(report), report)
            event["report_path"] = report.name
    watches = settle_wave_history(b, snapshot, business_receipt(history.root, report, b))
    return dict(digest=b.brief_digest, results=result, plans=terms, observations=watches)


def advance(root, raw, source, enabled, seq):
    base = root / ("five" if enabled else "all")
    cfg = Settings(
        cache={"directory": base / "cache"},
        output={"directory": base / "reports", "retention": {"enabled": enabled}},
    )
    history = HistoryStore(cfg.cache.directory)
    snapshots = SnapshotStore(history.root)
    snapshots.save(source)
    snapshots.save(raw.prepared)
    row = history.previous(raw.brief)
    old, result = history.load_report(row) if row else (None, None)
    prev = Path(row["report_path"]) if row else None
    current = attach_previous(
        raw,
        old,
        retained_readable_at=business_receipt(history.root, prev, old) if prev else None,
        previous_result=result,
        previous_source=snapshots.load(old.source_snapshot_id) if old else None,
        current_source=source,
    )
    b = current.brief
    key = digest([source.snapshot_id, b.as_of])
    folder = publish_brief(current, cfg.output.directory, clock=lambda: source.as_of)
    history.register(b, folder, request_key=key)
    before = inventory(cfg.output.directory)
    removed = cleanup(cfg.output.directory, cfg, source.as_of)
    after = inventory(cfg.output.directory)
    prior = [*seq, dict(folder=str(folder), key=key, archive=b.brief_digest)]
    expected = prior[-5:] if enabled else prior
    require(
        {p.parent for p in cfg.output.directory.glob("*/archive/brief/*/brief.json")}
        == {Path(t["folder"]) for t in expected},
        folder,
    )
    require(len(removed) == int(enabled and len(prior) > 5), len(prior))
    history = HistoryStore(history.root)
    first = prior[0]
    report = Path(first["folder"])
    require(history.lookup_issuance(first["key"]) == (report, first["archive"]), "issuance retry")
    record = dict(
        **prior[-1],
        before=before,
        after=after,
        receipt=sha(folder / "issuance.json"),
        source=source.snapshot_id,
        session=str(b.market_asof),
        comparison=digest(b.previous),
        plan=digest(b.index_guidance),
        history=digest(b.evolution),
        watches=digest(b.index_decision),
    )
    if len(prior) in {6, 20, 21, 22}:
        record["settled"] = settled(history, source, first["archive"], report)
    seq.append(record)
    return b


def verify(directory, limit=22):
    states = json.loads((directory / "lineages.json").read_bytes())
    require(
        set(states) == {"all", "five"} and all(len(seq) == limit for seq in states.values()),
        "retention denominator",
    )
    released = allocated = 0
    for name, seq in states.items():
        root = directory / name
        history = HistoryStore(root / "cache", read_only=True)
        snapshots = SnapshotStore(history.root)
        require(seq[-1]["after"] == inventory(root / "reports"), "retained inventory")
        for i, item in enumerate(seq):
            row = history.by_digest(item["archive"])
            b = history.load(row)
            require(bool(row.get("expired")) == (name == "five" and i < limit - 5), i)
            require(
                b.source_snapshot_id == item["source"]
                and b.brief_digest == states["all"][i]["archive"],
                i,
            )
            require(
                history.lookup_issuance(item["key"]) == (Path(item["folder"]), b.brief_digest), i
            )
            if not row.get("expired"):
                path = Path(item["folder"])
                require(
                    read_brief_report(path)[0] == b
                    and sha(path / "issuance.json") == item["receipt"],
                    i,
                )
            if i:
                require(b.previous.previous_digest == seq[i - 1]["archive"], i)
            require(
                all(
                    item[k] == digest(v)
                    for k, v in [
                        ("comparison", b.previous),
                        ("plan", b.index_guidance),
                        ("history", b.evolution),
                        ("watches", b.index_decision),
                    ]
                ),
                i,
            )
            before, after = item["before"], item["after"]
            expected = {
                Path(x["folder"]).name
                for x in seq[(max(0, i - 4) if name == "five" else 0) : i + 1]
            }
            require({Path(x).parent.name for x in after} == expected, i)
            require(all(before[f] == after[f] for f in after), i)
            if name == "five":
                full = states["all"][i]["after"]
                require(all(full[f] == before[f] for f in before), i)
                require(
                    set(before)
                    == set(states["five"][i - 1]["after"] if i else {})
                    | {f for f in full if Path(f).parent.name == Path(item["folder"]).name},
                    i,
                )
                for f in set(before) - set(after):
                    released += before[f]["size"]
                    allocated += before[f]["allocated"]
            if i + 1 in {6, 20, 21, 22}:
                actual = settled(
                    history,
                    snapshots.load(item["source"]),
                    seq[0]["archive"],
                    Path(seq[0]["folder"]),
                )
                require(
                    digest(actual)
                    == digest(item["settled"])
                    == digest(states["all"][i]["settled"]),
                    i,
                )
    if limit == 22:
        require(
            released > 0 and states["all"][20]["settled"]["observations"],
            "no actual expiry or observation",
        )
    return dict(
        sessions=limit,
        released=released,
        allocated=allocated,
        manifest=sha(directory / "lineages.json"),
    )


def exercise(base, limit=22):
    base.mkdir(parents=True, exist_ok=True)
    receipt = base / f"retention-{limit}.json"
    if receipt.exists():
        info = json.loads(receipt.read_bytes())
        output = base / info["path"]
        require(
            output.resolve().parent == base.resolve() and output.name.startswith("simulation-"),
            "invalid simulation",
        )
        result = verify(output, limit)
        require(result == info["summary"], "retention ledger mismatch")
        return result
    # Never clean a supplied target. Use a new private subdirectory and keep the evidence.
    output = Path(tempfile.mkdtemp(prefix="simulation-", dir=base))
    sequences = {"all": [], "five": []}
    cfg = Settings(
        analysis={"engine_profile": "classical_v1"}, cache={"directory": output / "input"}
    )
    for i, source in enumerate(inputs("000688.SH"), 1):
        raw = generate(source, cfg)
        a = advance(output, raw, source, False, sequences["all"])
        b = advance(output, raw, source, True, sequences["five"])
        require(a == b, i)
        print("SIMULATION", i, a.market_asof, len(a.index_decision.watches), flush=True)
        if i == limit:
            break
    atomic_write(output / "lineages.json", canonical_json(sequences))
    result = verify(output, limit)
    atomic_write(
        base / f"retention-{limit}.json",
        canonical_json(
            dict(
                path=output.name,
                summary=result,
                storage={name: size(output / name) for name in sequences},
            )
        ),
    )
    return result
