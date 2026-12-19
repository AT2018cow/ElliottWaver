"""Register and verify immutable offline multi-index evidence."""

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

from elliottwaver.cli.daily import INDEX_NAMES
from elliottwaver.cli.multi_index import assemble
from elliottwaver.cli.multi_replay import replay
from elliottwaver.cli.watchlists import Lists, expand
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.multi_archive import Archive
from elliottwaver.multi_index import extract
from elliottwaver.schemas.multi_index import IndexRow
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import read_brief_report
from scripts.verify_index_decision_usability import COHORTS, physical_prefix, reading_signature

ARCHIVES = {
    "000688.SH": ("da93adbc964fd4", "1c27bf75bb261d", 1156.565, None),
    "000698.SH": ("4d21fabaf1e1d6", "cf7261c1b8fc77", 1173.767, None),
    "000001.SH": ("ba976d0f3b4a52", "4a936680b02c0d", 3574.271, ("2026-11-17", 3565.59)),
    "000852.SH": ("ef8cb4aef256a8", "0f878ad6f77176", 6136.517, ("2026-11-17", 6055.734)),
    "399006.SZ": ("04886c20f98dc0", "660d33d8f9bd49", 2494.215, ("2026-10-30", 2413.629)),
}
RETURNS = {
    "000688.SH": (-9.55623, -5.10111),
    "000001.SH": (-0.25180, -0.55825),
    "SPX": (-0.50325, 0.08870),
    "NDX": (-0.59938, 0.37617),
}
CACHE = Path(".cache/elliottwaver")
SPX = Path("reports/index-execution-validation/2026-11-25-spx-spy-v1/cache")
PLAN = Path("docs/MULTI_INDEX_ANALYSIS_IMPLEMENTATION_PLAN.md")


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(str(message))


def source(root, sid):
    folder = root / "snapshots" / sid
    return SnapshotStore.read_archive(folder, sid), dict(
        root=str(root), snapshot=sid, manifest=sha(folder / "manifest.json")
    )


def archives():
    rows = []
    for symbol, (day, intra, level, hit) in ARCHIVES.items():
        files = list(
            (Path("reports") / symbol / "archive/brief").glob("2026-12-1[678]*/brief.json")
        )
        for tf, prefix in [("1d", day), ("15m", intra)]:
            (path,) = [
                p.parent
                for p in files
                if json.loads(p.read_bytes())["brief_digest"].startswith(prefix)
            ]
            b, _ = read_brief_report(path)
            require(
                (b.symbol, b.timeframe, b.mode, b.retrospective) == (symbol, tf, "LIVE", False),
                path,
            )
            bundle, meta = source(CACHE, b.input_snapshot_id)
            if tf == "1d":
                tree = b.cards[0].structure
                point = next(n for n in tree.nodes if n.node_id == tree.root_id).points[-1]
                require(point.pivot.price == level and point.confirmation_bar_end_at, path)
                first = next(
                    (
                        (x.session_date.isoformat(), x.low)
                        for x in bundle.raw_bars
                        if x.end_at > point.confirmation_bar_end_at and x.low < level
                    ),
                    None,
                )
                require(first == hit, (path, first))
                meta.update(level=level, first=first)
            rows.append(
                dict(
                    symbol=symbol,
                    timeframe=tf,
                    path=str(path),
                    digest=b.brief_digest,
                    receipt=sha(path / "issuance.json"),
                    report=sha(path / "manifest.json"),
                    as_of=b.as_of,
                    evidence=b.evidence_as_of,
                    end=b.last_bar_end_at,
                    feed=b.feed,
                    config=b.config_hash,
                    adjustment=b.adjustment,
                    **meta,
                )
            )
    return rows


def daily():
    rows = {}
    for symbol, (_, _, sid) in COHORTS.items():
        s, meta = source(SPX if symbol == "SPX" else CACHE, sid)
        start, end = date(2026, 7, 20), date(2026, 9, 4)
        grid = [d for d in load_calendar(s.instrument, start, end).dates if start <= d <= end]
        bars = [b for b in s.raw_bars if start <= b.session_date <= end]
        require(len(grid) == 35 and grid == [b.session_date for b in bars], symbol)
        values = tuple(round(100 * (bars[-1].close / bars[-1 - h].close - 1), 5) for h in (20, 5))
        require(values == RETURNS[symbol], values)
        rows[symbol] = dict(**meta, returns=values, bars=[b.model_dump(mode="json") for b in bars])
    return rows


def intraday():
    cases = json.loads(Path("docs/protocols/search-usability-baseline-v1.json").read_bytes())[
        "cases"
    ]
    result = {}
    for key, n in zip(
        ("cn-intraday", "us-intraday", "ndx-known-gap"), (1135, 649, 1261), strict=True
    ):
        (item,) = [c for c in cases if c["id"] == key]
        info = item["source"]
        _, meta = source(Path(info["root"]), info["snapshot_id"])
        result[key] = dict(**meta, case=item, expected=n)
    return result


def freeze(out):
    data = dict(
        head=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        plan=sha(PLAN),
        M1=archives(),
        M2=daily(),
        M3=intraday(),
        M4=PLAN.read_text().split("### M4")[1].split('<a id="acceptance"')[0],
    )
    target = out / "inputs.json"
    content = canonical_json(data)
    if target.exists():
        require(target.read_text() == content, "changed inputs")
    else:
        target.write_text(content)
    print("M1 10 M2 140 M3 3 M4 registered", sha(target))


def isolated(root):
    return Settings(
        analysis={"engine_profile": "classical_v1"},
        cache={"directory": root / "cache"},
        output={"directory": root / "reports"},
    )


def example(out, data):
    rows = {}
    for item in data["M1"]:
        path = Path(item["path"])
        b, _ = read_brief_report(path, expected_digest=item["digest"])
        s, _ = source(CACHE, b.input_snapshot_id)
        row = rows.setdefault(
            b.symbol,
            IndexRow(
                symbol=b.symbol,
                name=INDEX_NAMES[b.symbol],
                market="CN",
                origins=[b.symbol],
                periods={},
            ),
        )
        row.periods.update(extract(b, s, path, "ARCHIVED"))
    selection = expand(list(rows), Lists(), isolated(out))
    batch = assemble(selection, list(rows.values()), datetime.now(UTC), "历史原件汇编", "M1")
    batch.panels = [{"lines": ["来源时刻不同，仅展示各自判断。同步对照见 M2。"]}]
    store = Archive(out / "M1")
    folder = store.install(batch)
    text = (folder / "index.html").read_text()
    require(
        all(
            k in text
            for k in ["备选升格", "条件窗口缺证", "第 3 名 · 最低价低于 3455.036", "行情修订 16 栏"]
        ),
        "M1 attribution",
    )
    require(sum(bool(r.periods["1d"].breach) for r in batch.rows) == 3, "M1 breaches")
    atomic_write(out / "example.html", text)
    print("M1", folder, flush=True)


def signature(row):
    p = row.periods["1d"]
    b, _ = read_brief_report(Path(p.path), expected_digest=p.archive)
    return digest(
        [b.status, b.latest_price, b.last_bar_id, b.cards, b.weekly, reading_signature(b)]
    )


def validated_prefix(bundle, cutoff):
    prefix = physical_prefix(bundle, cutoff)
    tail = prefix.bars[-1].session_date
    return type(bundle).model_validate(
        {
            **prefix.model_dump(),
            **{
                name: tuple(
                    x
                    for x in getattr(prefix, name)
                    if x.usable_at <= cutoff and x.end_at <= prefix.bars[-1].end_at
                )
                for name in ("auxiliary", "daily_context", "raw_daily_context")
            },
            "provenance": prefix.provenance.model_copy(update={"basis_date": tail}),
        }
    )


def historical(out, data, smoke):
    base = out / ("smoke" if smoke else "study")
    previous = {}
    observations = []
    symbols = ["000688.SH"] if smoke else list(RETURNS)
    raw = {s: source(Path(data["M2"][s]["root"]), data["M2"][s]["snapshot"])[0] for s in symbols}
    for day in [3] if smoke else [3, 4]:
        bars = {
            s: next(b for b in raw[s].raw_bars if b.session_date == date(2026, 9, day))
            for s in symbols
        }
        cutoff = max(b.usable_at for b in bars.values())
        ends = {s: b.end_at for s, b in bars.items()}
        signatures = {}
        for name in ["batch", "prefix", "single", "reverse"]:
            cfg = isolated(base / ("validated-prefix" if name == "prefix" else name))
            groups = (
                [[s] for s in symbols]
                if name == "single"
                else [list(reversed(symbols)) if name == "reverse" else symbols]
            )
            for group in groups:
                key = (name, group[0])
                sel = expand(group, Lists(), cfg)
                sources = {
                    s: validated_prefix(raw[s], cutoff) if name == "prefix" else raw[s]
                    for s in group
                }
                batch = replay(sel, sources, cfg, cutoff, previous.get(key), ends)
                archive = Archive(cfg.output.directory)
                directory = archive.install(batch)
                warm = replay(sel, sources, cfg, cutoff, previous.get(key), ends)
                require(all(r.periods["1d"].state == "REUSED" for r in warm.rows), "warm miss")
                for row in batch.rows:
                    symbol = row.symbol
                    p = row.periods["1d"]
                    require(
                        p.end == ends[symbol] and p.price == bars[symbol].close,
                        (symbol, p.end, p.price),
                    )
                    sig = signature(row)
                    require(
                        signatures.setdefault(symbol, sig) == sig,
                        (symbol, day, name, sig, signatures[symbol]),
                    )
                    observations.append(
                        dict(
                            symbol=symbol,
                            day=day,
                            variant=name,
                            signature=sig,
                            archive=str(directory),
                            state=p.state,
                        )
                    )
                    print("M2", symbol, day, name, p.state, "warm verified", flush=True)
                if name == "batch" and day == 4:
                    for s, (r20, r5) in RETURNS.items():
                        (panel,) = [g for g in batch.panels if s in g.get("members", [])]
                        require(
                            [round(panel["returns"][str(n)][s], 5) for n in (20, 5)] == [r20, r5], s
                        )
                previous[key] = batch
    atomic_write(base / "observations.json", canonical_json(observations))


def minute_evidence(out, key, meta, batch_path, single_path):
    """Reopen both reports and independently check the registered physical prefix."""
    from elliottwaver.data.periods import background_bundle
    from elliottwaver.data.quality import missing_intervals
    from elliottwaver.schemas.market import AnalysisRequest
    from elliottwaver.service import prepare_bundle

    source_data, seal = source(Path(meta["root"]), meta["snapshot"])
    require(seal["manifest"] == meta["manifest"], key)
    req = AnalysisRequest.model_validate(meta["case"]["request"])
    prepared = prepare_bundle(req, source_data)
    hourly = prepare_bundle(
        req.model_copy(update={"timeframe": "60m"}),
        background_bundle(source_data, "60m", as_of=req.as_of),
    )
    gaps = len(missing_intervals(prepared))
    require(len(prepared.bars) == meta["expected"], key)
    require(gaps == (6 if key == "ndx-known-gap" else 0), (key, gaps))
    paths = {}
    reports = []
    for role, path in (("batch", batch_path), ("single", single_path)):
        root = out / "minutes" / key / role / "reports" / req.symbol / "archive/brief"
        require(path.resolve().parent == root.resolve(), (key, role))
        paths[role] = str(path.resolve().relative_to(out.resolve()))
        b, _ = read_brief_report(path)
        require(
            b.mode == "FROZEN_DATA_REPLAY"
            and not b.retrospective
            and b.source_snapshot_id == meta["snapshot"]
            and b.symbol == req.symbol
            and b.timeframe == "15m"
            and b.as_of == req.as_of
            and b.last_bar_end_at == req.bar_end_at == prepared.bars[-1].end_at
            and b.last_bar_id == meta["case"]["signal_bar_id"],
            (key, role, "signal"),
        )
        require(
            b.background
            and b.background.timeframe == "60m"
            and b.background.reading
            and b.background.reading.market.last_end_at
            and b.background.reading.market.last_end_at == hourly.bars[-1].end_at <= req.bar_end_at,
            (key, role, "background"),
        )
        reports.append(b)
    batch, single = reports
    require(batch.brief_digest == single.brief_digest, (key, "report mismatch"))
    return dict(
        case=key,
        length=len(prepared.bars),
        gaps=gaps,
        main=batch.status,
        background=batch.background_state,
        archive=batch.brief_digest,
        paths=paths,
        signal_end=batch.last_bar_end_at.isoformat(),
        background_end=batch.background.reading.market.last_end_at.isoformat(),
    )


def minute_history(out, data):
    from elliottwaver.cli.main import _run_brief_core
    from elliottwaver.cli.multi_replay import frozen_row
    from elliottwaver.schemas.market import AnalysisRequest

    evidence = []
    for key, meta in data["M3"].items():
        s, _ = source(Path(meta["root"]), meta["snapshot"])
        req = AnalysisRequest.model_validate(meta["case"]["request"])
        root = out / "minutes" / key
        settings = isolated(root / "batch")
        sel = expand([req.symbol], Lists(), settings)
        row = frozen_row(req.symbol, s, settings, req.as_of, sel, replay_end=req.bar_end_at)
        p = row.periods["15m"]
        _, single_path = _run_brief_core(
            req.symbol,
            snapshot=s.snapshot_id,
            snapshot_bundle=s,
            offline=True,
            settings=isolated(root / "single"),
            timeframe="15m",
            as_of=req.as_of.isoformat(),
            replay_end=req.bar_end_at,
            format="json",
        )
        evidence.append(minute_evidence(out, key, meta, Path(p.path), single_path))
        print("M3", evidence[-1], flush=True)
    atomic_write(out / "minutes/evidence.json", canonical_json(evidence))


def check_minutes(out, data):
    minutes = json.loads((out / "minutes/evidence.json").read_bytes())
    require(len(minutes) == 3 and {r["case"] for r in minutes} == set(data["M3"]), "missing M3")
    for r in minutes:
        key = r["case"]
        paths = r.get("paths")
        require(
            isinstance(paths, dict) and set(paths) == {"batch", "single"},
            (key, "missing report paths"),
        )
        actual = minute_evidence(
            out, key, data["M3"][key], out / paths["batch"], out / paths["single"]
        )
        require(actual == r, (key, "M3 evidence mismatch"))


def check(out, data):
    study = out / "study"
    samples = json.loads((study / "observations.json").read_bytes())
    expected = {
        (s, d, v) for s in RETURNS for d in (3, 4) for v in ("batch", "prefix", "single", "reverse")
    }
    require(
        len(samples) == 32 and {(r["symbol"], r["day"], r["variant"]) for r in samples} == expected,
        "incomplete",
    )
    seals = {}
    for row in samples:
        path = Path(row["archive"])
        report = Archive(path.parents[2]).load(path.name)
        (item,) = [r for r in report.rows if r.symbol == row["symbol"]]
        sig = signature(item)
        key = (item.symbol, row["day"])
        require(sig == row["signature"] == seals.setdefault(key, sig), key)
        p = item.periods["1d"]
        require(p.session == date(2026, 9, key[1]), key)
        if key[1] == 4:
            require(report.previous_id and p.prior, key)
    check_minutes(out, data)
    text = (out / "example.html").read_text()
    require(
        text.count("<article ") == 5 and "需重数 3/5" in text and "仅观察 2/5" in text, "M1 sample"
    )
    print("M1 5/5 rows, M2 32/32 comparisons, M3 3/3")


def run(out, action, smoke):
    if action == "freeze":
        return freeze(out)
    data = json.loads((out / "inputs.json").read_bytes())
    require(data["plan"] == sha(PLAN), "plan changed")
    if action == "minutes":
        return minute_history(out, data)
    if action == "replay":
        example(out, data)
        historical(out, data, smoke)
        if not smoke:
            minute_history(out, data)
    else:
        check(out, data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["freeze", "replay", "check", "minutes"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    run(args.out, args.action, args.smoke)
