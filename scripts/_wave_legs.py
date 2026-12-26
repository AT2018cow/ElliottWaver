"""Historical intraday proof and independent all-component OHLC readback."""

import json
import resource
from pathlib import Path
from time import monotonic

from elliottwaver.brief import build_brief
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from scripts._wave_candidate import business, candidate_root, frozen_source
from scripts.verify_multi_index import isolated, require, sha


def verify_hours(hour, minutes):
    checked = 0
    short = 0
    for series in ("bars", "raw_bars"):
        children = getattr(minutes, series)
        for b in getattr(hour, series):
            parts = [x for x in children if b.start_at <= x.start_at and x.end_at <= b.end_at]
            if not parts or parts[0].start_at != b.start_at or parts[-1].end_at != b.end_at:
                continue
            require(
                all(x.end_at == y.start_at for x, y in zip(parts, parts[1:], strict=False)),
                b.start_at,
            )
            require(
                (b.open, b.high, b.low, b.close)
                == (
                    parts[0].open,
                    max(x.high for x in parts),
                    min(x.low for x in parts),
                    parts[-1].close,
                ),
                b.start_at,
            )
            short += int(len(parts) < 4)
            checked += 1
    require(checked and checked % 2 == 0 and short % 2 == 0, "no hourly evidence")
    return checked // 2, short // 2


def check_legs(args):
    run = args.run.resolve()
    data = json.loads((run / "inputs.json").read_bytes())
    seal = json.loads((run / "manifest.json").read_bytes())
    base = candidate_root(run) / "H3" / sha(Path(__file__))[:16]
    store = SnapshotStore(base / "cache")
    result = {}
    for key, meta in data["M3"].items():
        if args.case and args.case != key:
            continue
        started = monotonic()
        out = base / key
        file = out / "cell.json"
        req = AnalysisRequest.model_validate(meta["case"]["request"])
        settings = isolated(out)
        identity = digest([settings, req, meta])
        if not args.resume or not file.exists():
            bundle = frozen_source(run, meta["snapshot"])
            current = build_brief(req, bundle, settings)
            for item in [current.prepared, current.background_prepared]:
                store.save(item)
            folder = publish_brief(current, out / "reports", formats=())
            row = dict(
                identity=identity,
                folder=str(folder.relative_to(base)),
                archive=current.brief.brief_digest,
                signal=current.prepared.snapshot_id,
                hour=current.background_prepared.snapshot_id,
                manifest=sha(folder / "manifest.json"),
                elapsed=monotonic() - started,
                peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
        else:
            row = json.loads(file.read_bytes())
        folder = base / row["folder"]
        require(
            identity == row["identity"] and sha(folder / "manifest.json") == row["manifest"], key
        )
        b, _ = read_brief_report(folder, expected_digest=row["archive"])
        old = json.loads((run / "baseline/M3" / key / "size.json").read_bytes())
        original, _ = read_brief_report(run / old["folder"])
        require(business(b) == business(original), "original decision changed")
        child = store.load(row["signal"])
        parent = store.load(row["hour"])
        require(b.input_snapshot_id == child.snapshot_id and b.last_bar_id == old["signal"], key)
        require(
            [len(child.bars), len(missing_intervals(child))] == seal["policy"]["H3"][key][1:], key
        )
        require(parent.bars[-1].end_at <= child.bars[-1].end_at and b.as_of == req.as_of, key)
        aggregates = verify_hours(parent, child)
        legs = b.leg_review
        require(legs and parent.snapshot_id in legs.sources and legs.context == "INTRADAY", key)
        if not file.exists() or not args.resume:
            atomic_write(file, canonical_json(row))
        result[key] = dict(
            cell=sha(file),
            hours=aggregates,
            questions=[(c.status, c.reason, c.spent) for c in legs.checks],
        )
        print(key, result[key], flush=True)
    require(result, "no H3 case")
    if not args.case:
        require(len(result) == 3, "H3 denominator")
        atomic_write(base / "verified.json", canonical_json(result))
