"""One isolated measurement, imported with an explicitly selected source tree."""

import json
import resource
import sys
import time
from datetime import datetime
from pathlib import Path

import elliottwaver
from elliottwaver import brief, service
from elliottwaver.cli import main
from elliottwaver.data.quality import missing_intervals
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import read_brief_report
from scripts._wave_candidate import frozen_source
from scripts.profile_search_usability import PhaseClock
from scripts.verify_multi_index import isolated


def prefix(bundle, end, cutoff):
    """Remove every future price, including background sources, before replay."""

    def trim(rows):
        return tuple(row for row in rows if row.end_at <= end and row.usable_at <= cutoff)

    bars = trim(bundle.bars)
    return bundle.model_copy(
        update={
            "as_of": cutoff,
            "bars": bars,
            "raw_bars": trim(bundle.raw_bars),
            "daily_context": trim(bundle.daily_context),
            "raw_daily_context": trim(bundle.raw_daily_context),
            "auxiliary": trim(bundle.auxiliary),
            "expected_bar_starts": tuple(
                t for t in bundle.expected_bar_starts if t <= bars[-1].start_at
            ),
        }
    )


def measure(inputs, case, dest, spec):
    b = frozen_source(inputs, spec["snapshot"])
    end = datetime.fromisoformat(spec["signal"])
    cutoff = datetime.fromisoformat(spec["cutoff"])
    if spec.get("arm") in ("physical", "advance"):
        b = prefix(b, end, cutoff)
    req = AnalysisRequest(
        symbol=b.instrument.canonical_symbol,
        timeframe=b.timeframe,
        mode="FROZEN_DATA_REPLAY",
        as_of=cutoff,
        bar_end_at=end if b.timeframe == "15m" or "limit" in spec else None,
    )
    settings = isolated(dest)
    if "limit" in spec:
        settings = settings.model_copy(
            update={
                "search": settings.search.model_copy(
                    update={"classical_max_candidates": spec["limit"]}
                )
            }
        )
    clk = PhaseClock()

    def label(stack, args, kw):
        return ("window-" if any(t[0] == "windows" for t in stack) else "main-") + args[1].timeframe

    for obj, name, tag in [
        (service.AnalysisService, "analyze_with_context", label),
        (brief, "_advanced_windows", "windows"),
        (main, "build_brief", "build"),
        (main, "publish_brief", "publish"),
        (brief, "link_intraday_timeframes", "link"),
        (brief, "link_timeframes", "link"),
        (main, "attach_previous", "prev"),
    ]:
        setattr(obj, name, clk.around(getattr(obj, name), tag))
    start = time.perf_counter()
    cpu = time.process_time()
    run, path = main._run_brief_core(
        req.symbol,
        snapshot=b.snapshot_id,
        snapshot_bundle=b,
        offline=True,
        settings=settings,
        as_of=req.as_of.isoformat(),
        timeframe=req.timeframe,
        replay_end=req.bar_end_at,
    )
    elapsed = time.perf_counter() - start
    costs = dict(
        elapsed=elapsed,
        cpu=time.process_time() - cpu,
        phases=clk.stats,
        rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )
    if read_brief_report(path, expected_digest=run.brief.brief_digest)[0] != run.brief:
        raise ValueError("brief mismatch")
    facts = dict(
        archive=run.brief.brief_digest,
        source=b.snapshot_id,
        input=run.prepared.snapshot_id,
        signal_id=run.brief.last_bar_id,
        cutoff=run.brief.as_of,
        analysis=run.result.result_digest,
        pool=digest(run.ranked_before_display),
        proof=digest(run.assessments),
        rows=len(run.prepared.bars),
        status=run.brief.status,
        gaps=len(missing_intervals(run.prepared)),
        signal=run.prepared.bars[-1].end_at,
        background=run.background_prepared.bars[-1].end_at if run.background_prepared else None,
    )
    atomic_write(dest / "pool.json", canonical_json(run.ranked_before_display))
    atomic_write(dest / "proof.json", canonical_json(run.assessments))
    return dict(case=case, costs=costs, facts=facts, path=str(path.relative_to(dest)))


def archived(inputs, stamp):
    from elliottwaver.data.snapshots import SnapshotStore
    from elliottwaver.multi_archive import Archive
    from elliottwaver.visualization.brief_formatter import read_issuance

    archive = Archive(inputs / "reports")
    (key,) = [k for k in archive.entries() if k.startswith(stamp)]
    batch = archive.load(key)
    rows = []
    for member in batch.rows:
        for tf in ["1d", "15m"]:
            period = member.periods[tf]
            if period.state != "PUBLISHED":
                rows.append(dict(symbol=member.symbol, tf=tf, state=period.state))
                continue
            path = inputs / "reports" / member.symbol / "archive/brief" / Path(period.path).name
            b, _ = read_brief_report(path, expected_digest=period.archive)
            readable = read_issuance(path, b)
            if not (
                readable == period.issued
                and b.mode == "LIVE"
                and b.symbol == member.symbol
                and b.timeframe == tf
                and b.input_snapshot_id == period.snapshot
            ):
                raise ValueError("archive identity")

            def load(sid):
                return SnapshotStore.read_archive(inputs / "live/snapshots" / sid, sid)

            data = load(period.snapshot)
            raw = load(b.source_snapshot_id)
            if data.bars[-1].bar_id != b.last_bar_id or data.bars[-1].end_at != period.end:
                raise ValueError("archived signal")
            rows.append(
                dict(
                    symbol=b.symbol,
                    tf=tf,
                    archive=b.brief_digest,
                    state=period.state,
                    readable=readable,
                    signal=b.last_bar_id,
                    source=raw.snapshot_id,
                    prepared=data.snapshot_id,
                    rows=len(data.bars),
                    prices=digest(
                        [
                            (r.bar_id, r.open, r.high, r.low, r.close, r.volume)
                            for r in data.raw_bars
                        ]
                    ),
                )
            )
    return dict(rows=rows, run=key, cutoff=batch.cutoff, members=batch.members)


if __name__ == "__main__":
    import socket

    def reject_data_access(*args, **kwargs):
        raise RuntimeError("network disabled in offline acceptance worker")

    socket.create_connection = reject_data_access
    socket.socket.connect = reject_data_access
    source, inputs, case, dest = sys.argv[1:]
    if not Path(elliottwaver.__file__).resolve().is_relative_to(Path(source) / "src") or not Path(
        sys.modules[frozen_source.__module__].__file__
    ).resolve().is_relative_to(Path(source) / "scripts"):
        raise RuntimeError("unexpected import")
    spec = json.loads((Path(dest) / "spec.json").read_text())
    if "legacy" in spec:
        from _performance_check import legacy

        row = {"case": case, "facts": legacy(Path(inputs))}
    elif "operation" in spec:
        from _performance_history import compare

        row = compare(Path(inputs), case, Path(dest), spec)
    elif "faults" in spec:
        from _performance_faults import exercise

        sys.path.append(str(Path(source) / "tests"))
        row = {"case": case, "facts": exercise(Path(dest) / "faults")}
    elif "simulate" in spec:
        from _performance_live import measure as simulate

        row = simulate(Path(inputs), case, Path(dest), spec)
    elif "modules" in spec:
        from _performance_cases import fixtures

        row = {"case": case, "facts": fixtures(Path(source), Path(dest), spec)}
    elif "batch" in spec:
        row = {"case": case, "facts": archived(Path(inputs), spec["batch"])}
    else:
        row = measure(Path(inputs), case, Path(dest), spec)
    atomic_write(Path(dest) / "result.json", canonical_json(row))
    print(case, row.get("costs", {}).get("elapsed", "verified"), flush=True)
