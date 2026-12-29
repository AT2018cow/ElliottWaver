"""Read-only source comparison and directory maintenance in isolated replicas."""

import resource
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from time import perf_counter, process_time
from unittest.mock import patch

from elliottwaver.cli.index_context import _parents
from elliottwaver.cli.leg_inputs import freeze_auxiliary, prior_inputs
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.engine.period_evidence import compatible_source
from elliottwaver.history import HistoryStore
from elliottwaver.multi_archive import Archive
from elliottwaver.retention import cleanup
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.visualization.brief_formatter import read_brief_report
from elliottwaver.visualization.report_index import write_report_index
from scripts.verify_multi_index import isolated


def clone(inputs, dest, reports):
    root = dest / "cache"
    root.mkdir()
    dbfile = root / "history.sqlite3"
    shutil.copyfile(inputs / "history.sqlite3", dbfile)
    with closing(sqlite3.connect(dbfile)) as db, db:
        for table in ("briefs", "expired_decisions", "live_issuances", "frozen_report_requests"):
            paths = db.execute(f"SELECT DISTINCT report_path FROM {table}").fetchall()
            for (previous,) in paths:
                tail = previous.partition("/reports/")[2]
                if not tail or not (reports / tail).resolve().is_relative_to(reports):
                    raise ValueError("unsafe history path")
                db.execute(
                    f"UPDATE {table} SET report_path=? WHERE report_path=?",
                    (str(reports / tail), previous),
                )
    return HistoryStore(root, read_only=True)


def compare(inputs, case, dest, spec):
    from elliottwaver import retention

    archive = Archive(inputs / "reports")
    (key,) = [k for k in archive.entries() if k.startswith("a5e440e1")]
    batch = archive.load(key)
    settings = isolated(dest)
    if spec["operation"] == "directory":
        reports = dest / "reports"
        # No multi archive here. Its original paths point outside this replica.
        for p in (inputs / "reports").glob("*/archive/brief"):
            shutil.copytree(p, reports / p.relative_to(inputs / "reports"))
        clone(inputs, dest, reports)
        start = perf_counter()
        cpu = process_time()
        validated = []
        original = retention._publication

        def scan(path, kind):
            validated.append(str(path.relative_to(reports)))
            return original(path, kind)

        with patch.object(retention, "_publication", scan):
            for folder in sorted(reports.iterdir()):
                if folder.is_dir():
                    write_report_index(folder)
            removed = cleanup(reports, settings, batch.cutoff)
        elapsed = perf_counter() - start
        facts = {
            "removed": sorted(str(p.relative_to(reports)) for p in removed),
            "remaining": sorted(
                str(p.relative_to(reports)) for p in reports.glob("*/archive/brief/*/brief.json")
            ),
            "links": {
                str(p.relative_to(reports)): p.read_text().replace(str(reports), "<root>")
                for p in reports.glob("*/index.html")
            },
        }
        metrics = {"checked": len(validated)}
    else:
        history = clone(inputs, dest, inputs / "reports")
        reads = []

        class Tape:
            def load(self, sid):
                reads.append(sid)
                return SnapshotStore.read_archive(inputs / "live/snapshots" / sid, sid)

        store = Tape()
        calls = []
        for row in batch.rows:
            for tf in ("1d", "15m"):
                info = row.periods[tf]
                folder = inputs / "reports" / row.symbol / "archive/brief" / Path(info.path).name
                b, _ = read_brief_report(folder, expected_digest=info.archive)
                calls.append((b, store.load(info.snapshot)))
        reads.clear()
        start = perf_counter()
        cpu = process_time()
        facts = {}
        metrics = {}
        for b, bundle in calls:
            now = perf_counter()
            before = len(reads)
            slot = f"{b.symbol}-{b.timeframe}"
            if spec["operation"] == "parents":
                if b.timeframe == "1d":
                    continue
                parent, origins = _parents(b, history, store)
                if not parent:
                    raise ValueError("expected verified daily parent")
                facts[slot] = [parent.brief_digest, len(origins)]
            else:
                daily = b.timeframe == "1d"
                req = AnalysisRequest(
                    symbol=b.symbol,
                    timeframe=b.timeframe,
                    as_of=b.as_of,
                    evidence_as_of=b.evidence_as_of,
                )
                frozen = freeze_auxiliary(req, bundle.instrument, settings) if daily else None
                values = prior_inputs(
                    b,
                    history,
                    store,
                    "15m" if daily else "1d",
                    b.as_of if daily else b.evidence_as_of,
                    frozen,
                )
                facts[slot] = [
                    prev.brief_digest
                    for prev, _, child in values
                    if compatible_source(bundle, child)
                ]
            metrics[slot] = dict(loads=len(reads) - before, elapsed=perf_counter() - now)
        elapsed = perf_counter() - start
    return dict(
        case=case,
        facts=facts,
        costs=dict(
            elapsed=elapsed,
            cpu=process_time() - cpu,
            counts=metrics,
            rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        ),
    )
