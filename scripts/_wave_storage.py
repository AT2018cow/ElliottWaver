"""Same business decision, three render policies, plus the registered 1.3.0 control."""

import json
import sys
from pathlib import Path
from statistics import median
from time import monotonic

from elliottwaver.brief import BriefRun
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.multi_archive import Archive
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report_components


def restored(folder, cache, request=None, prepared_cache=None):
    def load(sid):
        return SnapshotStore.read_archive(cache / "snapshots" / sid, sid)

    b, main, week = read_brief_report_components(folder)
    source = load(b.source_snapshot_id)
    if prepared_cache:
        # The minute input includes the exact hourly auxiliary prefix frozen by H3.
        current = SnapshotStore(prepared_cache).load(b.input_snapshot_id)
        weekly = None
    elif request:
        current = prepare_bundle(request, source)
        weekly = (
            prepare_bundle(
                request.model_copy(update={"timeframe": "1w", "anchor": None, "anchor_at": None}),
                source,
            )
            if week
            else None
        )
    else:
        current = load(b.input_snapshot_id)
        weekly = load(b.weekly.input_snapshot_id) if week else None
    return BriefRun(b, main, current, source, week, weekly)


def control(directory, cache, output):
    import elliottwaver

    if not Path(elliottwaver.__file__).is_relative_to(Path.cwd() / "origin"):
        raise ValueError("wrong release")
    print(publish_brief(restored(directory, cache), output))


def sources(run, out):
    from scripts import _wave_legs
    from scripts._wave_candidate import candidate_root
    from scripts.verify_multi_index import sha

    base = candidate_root(run)
    seal = json.loads((run / "manifest.json").read_bytes())
    for key, meta in seal["fixed"].items():
        req = AnalysisRequest.model_validate(meta["case"]["request"])
        if key in seal["policy"]["H1"]:
            cell = base / f"{key}-6000-3"
            old = run / "baseline" / f"{key}-6000" / "cell.json"
            prev = run / json.loads(old.read_bytes())["paths"]["default"]["folder"]
            path = cell / json.loads((cell / "cell.json").read_bytes())["path"]
        else:
            root = base / "H3" / sha(Path(_wave_legs.__file__))[:16]
            cell = root / key
            path = root / json.loads((cell / "cell.json").read_bytes())["folder"]
            prev = (
                run / json.loads((run / "baseline/M3" / key / "size.json").read_bytes())["folder"]
            )
        prepared = root / "cache" if key in seal["policy"]["H3"] else None
        yield key, (path, run / "cache", req, prepared), prev, None
    old = json.loads((run / "baseline/M2.json").read_bytes())
    for item in json.loads((out / "study/observations.json").read_bytes()):
        if item["variant"] != "batch":
            continue
        s, d = item["symbol"], item["day"]
        prior = next(x for x in old if (x["symbol"], x["day"], x["variant"]) == (s, d, "batch"))

        def locate(row, symbol):
            p = Path(row["archive"])
            b = Archive(p.parents[2]).load(p.name)
            return Path(
                next(r.periods["1d"].path for r in b.rows if r.symbol == symbol)
            ), p.parents[3] / "cache"

        previous, cache = locate(prior, s)
        yield f"M2-{s}-{d}", locate(item, s), previous, cache


def measure(folder):
    from scripts.verify_multi_index import sha

    files = {
        p.name: dict(size=p.stat().st_size, allocated=p.stat().st_blocks * 512, sha=sha(p))
        for p in folder.iterdir()
    }
    return dict(
        path=str(folder),
        files=files,
        bytes=sum(v["size"] for v in files.values()),
        disk=sum(v["allocated"] for v in files.values()),
    )


def verify_row(row, brief):
    from scripts.verify_multi_index import require

    for name in ("release", "light", "chart", "json"):
        data = row[name]
        path = Path(data["path"])
        require(measure(path) == data, path)
        b, main, week = read_brief_report_components(path)
        require(
            (b.last_bar_id, b.symbol, b.input_snapshot_id, b.as_of, b.feed)
            == (brief.last_bar_id, brief.symbol, brief.input_snapshot_id, brief.as_of, brief.feed),
            path,
        )
        if name != "release":
            require(b == brief and main.result_digest == b.result_digest, path)
        charts = {n for n in data["files"] if n in ("daily.html", "weekly.html")}
        if name in ("release", "chart"):
            require(charts == ({"daily.html", "weekly.html"} if week else {"daily.html"}), path)
        else:
            require(not charts, path)
        if name == "light":
            html = (path / "index.html").read_text()
            require(
                "plotly.js" not in html.lower()
                and "daily.html" not in html
                and "reports chart" in html
                and "report.md" in data["files"],
                path,
            )
        if name == "json":
            require(not any(k.endswith((".html", ".md")) for k in data["files"]), path)
    require(row["light"]["bytes"] < row["chart"]["bytes"], "chart delta")


def audit_storage(run, out, checking=False):
    from elliottwaver.visualization.brief_charts import export_charts
    from scripts._wave_expiry import size
    from scripts._wave_reference import release
    from scripts.verify_multi_index import require, sha

    rows = {}
    base = out / "storage" / sha(Path(__file__))[:12]
    for key, args, old, cache in sources(run, out):
        folder = base / key
        record = folder / "sizes.json"
        b = read_brief_report_components(args[0])[0]
        if not checking and not record.exists():
            if cache:
                old = Path(
                    release(
                        run,
                        str(Path(__file__).resolve()),
                        str(old),
                        str(cache),
                        str(folder / "release"),
                    ).strip()
                )
            r = restored(*args)
            row = dict(
                release=measure(old), elapsed={}, signal=b.last_bar_id, archive=b.brief_digest
            )
            for label, formats, renderer in [
                ("light", ("html", "md"), None),
                ("chart", ("html", "md"), "plotly"),
                ("json", (), None),
            ]:
                start = monotonic()
                path = publish_brief(r, folder / "reports", formats, renderer)
                row["elapsed"][label] = monotonic() - start
                row[label] = measure(path)
                repeat = publish_brief(r, folder / "reports", formats, renderer)
                require(path == repeat and row[label] == measure(repeat), label)
            store = SnapshotStore(folder / "cache")
            for book in (r.prepared, r.weekly_prepared):
                if book:
                    store.save(book)
            row["cache"] = size(store.root)
            light = Path(row["light"]["path"])
            start = monotonic()
            copies = export_charts(light, store)
            row["elapsed"]["recreate"] = monotonic() - start
            copy = measure(copies[0].parent)
            require(
                export_charts(light, store) == copies and measure(copies[0].parent) == copy,
                "chart retry",
            )
            row["copies"] = copy
            verify_row(row, b)
            atomic_write(record, canonical_json(row))
        row = json.loads(record.read_bytes())
        require(row["signal"] == b.last_bar_id and row["archive"] == b.brief_digest, key)
        verify_row(row, b)
        require(measure(Path(row["copies"]["path"])) == row["copies"], key)
        require(size(folder / "cache") == row["cache"], key)
        if cache:
            require(
                read_brief_report_components(old)[0].brief_digest
                == read_brief_report_components(Path(row["release"]["path"]))[0].brief_digest,
                key,
            )
        else:
            require(measure(old) == row["release"], key)
        rows[key] = row
        print(
            "sizes",
            key,
            row["release"]["bytes"],
            row["light"]["bytes"],
            row["chart"]["bytes"],
            flush=True,
        )
    require(len(rows) == 13, "expected 13 render pairs")
    result = {}
    for label in ("release", "light", "chart", "json", "copies"):
        values = [x[label]["bytes"] for x in rows.values()]
        result[label] = dict(
            n=len(values),
            total=sum(values),
            peak=max(values),
            median=median(values),
            allocated=sum(x[label]["disk"] for x in rows.values()),
        )
    result["extra_render_input_cache"] = [sum(x["cache"][i] for x in rows.values()) for i in (0, 1)]
    read_policy = json.loads((run / "manifest.json").read_bytes())["policy"]
    result["groups"] = {}
    for group, items in [
        ("H1", [row for key, row in rows.items() if key in read_policy["H1"]]),
        ("M2", [row for key, row in rows.items() if key.startswith("M2-")]),
        ("M3", [row for key, row in rows.items() if key in read_policy["H3"]]),
    ]:
        result["groups"][group] = {}
        for label in ("release", "light", "chart", "json", "copies"):
            lengths = [r[label]["bytes"] for r in items]
            elapsed = [r["elapsed"].get("recreate" if label == "copies" else label) for r in items]
            result["groups"][group][label] = dict(
                n=len(items),
                median=median(lengths),
                peak=max(lengths),
                total=sum(lengths),
                allocated=sum(r[label]["disk"] for r in items),
                seconds=sum(elapsed) if all(x is not None for x in elapsed) else None,
            )
    result["observations"] = digest(rows)
    if not checking:
        atomic_write(base / "summary.json", canonical_json(result))
    require(json.loads((base / "summary.json").read_bytes()) == result, base)
    return result


if __name__ == "__main__":
    control(*map(Path, sys.argv[1:]))
