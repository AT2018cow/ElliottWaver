"""G: replay the sealed boards. Never consult the user's live store."""

import json
import resource
from datetime import date
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from elliottwaver.cli.multi_replay import replay
from elliottwaver.cli.watchlists import Lists, expand
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.multi_archive import Archive
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import read_brief_report
from elliottwaver.visualization.multi_index import html, sections
from scripts import verify_multi_index as m
from scripts._wave_candidate import candidate_root, frozen_source
from scripts._wave_chain import evolution_signature
from scripts.verify_multi_index import require, sha


def read(path):
    return json.loads(path.read_bytes())


def data_for(run):
    data = read(run / "inputs.json")
    for item in data["M1"]:
        item["path"] = str(run / "originals" / item["path"])
        require(sha(Path(item["path"]) / "issuance.json") == item["receipt"], item["symbol"])
    for key in ("M2", "M3"):
        for item in data[key].values():
            item["root"] = str(run / "cache")
    return data


def signature(row):
    p = row.periods["1d"]
    b, _ = read_brief_report(Path(p.path), expected_digest=p.archive)
    e = b.wave_evidence
    require(p.review is not None or not e.counts, row.symbol)
    if e.counts:
        require(
            p.review.witnesses == {x.scenario_id: x.rank for x in e.counts}
            and p.review.snapshot == e.snapshot
            and p.review.cutoff == e.cutoff
            and p.review.representatives == [list(x.representatives) for x in e.horizons],
            row.symbol,
        )
    return digest(
        [
            m.signature(row),
            e.model_dump(exclude={"snapshot"}),
            evolution_signature(b),
            b.as_of,
            b.evidence_as_of,
            b.last_bar_end_at,
            p.closes,
        ]
    )


def one_group(base, raw, day, name, group, prior, ends, cutoff):
    cfg = m.isolated(base / name)
    selected = expand(group, Lists(), cfg)
    books = {k: m.validated_prefix(raw[k], cutoff) if name == "prefix" else raw[k] for k in group}
    archive = Archive(cfg.output.directory)
    key = digest(
        [
            day,
            name,
            group,
            {k: v.snapshot_id for k, v in books.items()},
            cutoff,
            prior.run_id if prior else None,
        ]
    )
    receipt = base / "steps" / (key + ".json")
    if not receipt.exists():
        start = monotonic()
        cold = replay(selected, books, cfg, cutoff, prior, ends, refresh=True)
        folder = archive.install(cold)
        middle = monotonic()
        warm = replay(selected, books, cfg, cutoff, prior, ends)
        warm_path = archive.install(warm)
        state = dict(
            cold=folder.name,
            warm=warm_path.name,
            first=middle - start,
            reuse=monotonic() - middle,
            peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        )
        atomic_write(receipt, canonical_json(state))
    state = read(receipt)
    cold = archive.load(state["cold"])
    warm = archive.load(state["warm"])
    require(
        cold.members == warm.members == group
        and cold.previous_id == warm.previous_id == (prior.run_id if prior else None),
        key,
    )
    require(cold.panels == warm.panels, key)
    rows = []
    for a, b in zip(cold.rows, warm.rows, strict=True):
        p, q = a.periods["1d"], b.periods["1d"]
        require(
            p.state == "PUBLISHED"
            and q.state == "REUSED"
            and p.archive == q.archive
            and p.end == ends[a.symbol],
            key,
        )
        for x in (a, b):
            for v in x.periods.values():
                v.state = "CHECKED"
                v.details = [s for s in v.details if not s.startswith("冻结回放 · ")]
        require(a == b, key)
        rows.append(
            dict(
                symbol=a.symbol,
                day=day,
                variant=name,
                signature=m.signature(a),
                wave=signature(a),
                archive=str(archive.folder(cold.run_id)),
                warm=str(archive.folder(warm.run_id)),
                receipt=str(receipt),
                sha=sha(receipt),
            )
        )
    print("M2", day, name, group, round(state["first"], 2), round(state["reuse"], 2), flush=True)
    return archive.load(cold.run_id), rows


def boards(run, out, data, smoke=False):
    if not (out / "example.html").exists():
        with patch.object(m, "CACHE", run / "cache"):
            m.example(out, data)
    base = out / ("smoke" if smoke else "study")
    symbols = list(m.RETURNS)[:1] if smoke else list(m.RETURNS)
    raw = {s: frozen_source(run, data["M2"][s]["snapshot"]) for s in symbols}
    previous = {}
    records = []
    for day in [3] if smoke else [3, 4]:
        bars = {
            s: next(b for b in raw[s].raw_bars if b.session_date == date(2026, 9, day))
            for s in symbols
        }
        cutoff = max(b.usable_at for b in bars.values())
        ends = {s: v.end_at for s, v in bars.items()}
        for name in ["batch"] if smoke else ["batch", "single", "reverse", "prefix"]:
            groups = (
                [[s] for s in symbols]
                if name == "single"
                else [symbols[::-1] if name == "reverse" else symbols]
            )
            for group in groups:
                key = name, group[0]
                old = previous.get(key)
                batch, rows = one_group(base, raw, day, name, group, old, ends, cutoff)
                previous[key] = batch
                records.extend(rows)
                for row in batch.rows:
                    require(row.periods["1d"].price == bars[row.symbol].close, key)
                if name == "batch":
                    atomic_write(out / f"day-{day}.html", html(batch, out, base))
    atomic_write(base / "observations.json", canonical_json(records))
    if smoke:
        return
    if not (out / "minutes/evidence.json").exists():
        m.minute_history(out, data)
    verify(run, out, data)


def verify(run, out, data):
    m.check(out, data)
    rows = read(out / "study/observations.json")
    prior = {(v["day"], v["symbol"], v["variant"]): v for v in read(run / "baseline/M2.json")}
    seals = {}
    for v in rows:
        path = Path(v["archive"])
        archive = Archive(path.parents[2])
        s = v["symbol"]
        batch = archive.load(path.name)
        warm = archive.load(Path(v["warm"]).name)
        a, b = (next(x for x in group.rows if x.symbol == s) for group in (batch, warm))
        p = a.periods["1d"]
        k = (v["day"], s)
        receipt = Path(v["receipt"])
        require(
            sha(receipt) == v["sha"]
            and read(receipt)["warm"] == warm.run_id
            and read(receipt)["cold"] == batch.run_id,
            k,
        )
        require(
            p.archive == b.periods["1d"].archive
            and b.periods["1d"].state == "REUSED"
            and batch.panels == warm.panels,
            k,
        )
        require(v["signature"] == prior[(*k, v["variant"])]["signature"], k)
        require(signature(a) == v["wave"] == signature(b) == seals.setdefault(k, v["wave"]), k)
        store = SnapshotStore(archive.root.parent / "cache")
        brief, _ = read_brief_report(Path(p.path), expected_digest=p.archive)
        for sid in {p.snapshot, brief.source_snapshot_id, *brief.leg_review.sources}:
            store.load(sid)
        if v["day"] == 4:
            old = archive.load(batch.previous_id)
            last = next(r.periods["1d"] for r in old.rows if r.symbol == s)
            require(
                p.prior["archive"]
                == last.archive
                == brief.previous.previous_digest
                == brief.evolution.previous,
                k,
            )
            if v["variant"] == "batch":
                panel = next(g for g in batch.panels if s in g.get("members", []))
                require(
                    tuple(round(panel["returns"][str(n)][s], 5) for n in (20, 5)) == m.RETURNS[s], s
                )
        if v["variant"] == "batch":
            page = out / f"day-{v['day']}.html"
            require(page.read_text() == html(batch, out, out / "study"), page)
            require(
                all(
                    t in page.read_text()
                    for cell in sections(a)
                    for t in cell
                    if "<" not in t and ">" not in t and "&" not in t
                ),
                s,
            )
    for r in data["M1"]:
        brief, _ = read_brief_report(Path(r["path"]), expected_digest=r["digest"])
        require(
            brief.input_snapshot_id == r["snapshot"] and brief.symbol == r["symbol"], r["symbol"]
        )
        frozen_source(run, r["snapshot"])
    folders = list((out / "M1/multi/runs").iterdir())
    require(
        len(folders) == 1 and sha(folders[0] / "index.html") == sha(out / "example.html"), "M1 page"
    )
    originals = Archive(out / "M1").load(folders[0].name)
    require(
        {p.archive for x in originals.rows for p in x.periods.values()}
        == {r["digest"] for r in data["M1"]},
        "M1 binding",
    )
    print("M2 cold and warm 32 + 32", flush=True)


def board_root(run):
    return candidate_root(run) / "G" / sha(Path(__file__))[:12]
