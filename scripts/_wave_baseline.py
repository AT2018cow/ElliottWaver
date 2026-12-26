"""Run one registered cell with imports resolved against the release tree."""

import json
import resource
import sys
from pathlib import Path
from time import monotonic

import yaml

import elliottwaver
from elliottwaver.brief import build_brief
from elliottwaver.brief_reading import observation_references
from elliottwaver.config import Settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report


def measure(root, key, limit):
    start = monotonic()
    if not Path(elliottwaver.__file__).is_relative_to(root / "origin"):
        raise ValueError("release import")
    seal = json.loads((root / "manifest.json").read_bytes())
    cell = seal["fixed"][key]
    sid = cell["case"]["source"]["snapshot_id"]
    source = SnapshotStore.read_archive(root / "cache/snapshots" / sid, sid)
    cfg = yaml.safe_load((root / "replay.yaml").read_bytes())
    cfg["search"]["classical_max_candidates"] = limit
    settings = Settings(**cfg)
    request = AnalysisRequest.model_validate(cell["case"]["request"])
    prepared = prepare_bundle(request, source)
    ctx = AnalysisService(settings).analyze_with_context(request, prepared)
    run = build_brief(request, source, settings)
    pool = ctx.qualified
    if digest(pool) != digest(run.qualified):
        raise ValueError("analyze/brief pool mismatch")
    refs = observation_references(
        request,
        ctx.result,
        prepared,
        source,
        settings.data.delayed_access_buffer_minutes,
        pool,
        ctx.projections,
    )
    rows = []
    for rank, c in enumerate(pool, 1):
        end = c.completed_waves[-1].pivot
        rows.append(
            dict(
                rank=rank,
                id=c.scenario_id,
                weight=c.relative_weight,
                endpoint=(end.extreme_bar_id, end.confirmed_bar_id),
                score=c.score,
                refs=[r for r in refs if r.scenario_id == c.scenario_id],
            )
        )
    out = root / "baseline" / f"{key}-{limit}"
    paths = {}
    for name, formats in [("default", ("html", "md")), ("json", ())]:
        path = publish_brief(run, out, formats)
        read_brief_report(path, expected_digest=run.brief.brief_digest)
        paths[name] = dict(
            folder=str(path.relative_to(root)),
            sizes={p.name: p.stat().st_size for p in path.iterdir()},
        )
    counts = dict(
        pool=len(pool),
        pairs=len({r["endpoint"] for r in rows}),
        references=sum(bool(r["refs"]) for r in rows),
        advance=sum(any(x.advances_stage for x in r["refs"]) for r in rows),
    )
    atomic_write(
        out / "cell.json",
        canonical_json(
            dict(
                counts=counts,
                rows=rows,
                paths=paths,
                signal=prepared.raw_bars[-1].bar_id,
                pool_digest=digest(pool),
                elapsed=monotonic() - start,
                rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
        ),
    )
    print(key, limit, counts)


def minutes(root, key):
    from scripts.verify_multi_index import isolated, minute_history, source

    data = json.loads((root / "inputs.json").read_bytes())
    for row in data["M3"].values():
        row["root"] = str(root / "cache")
    base = root / "baseline/M3"
    if key == "dual":
        minute_history(base, data)
        return
    meta = data["M3"][key]
    bundle, _ = source(root / "cache", meta["snapshot"])
    request = AnalysisRequest.model_validate(meta["case"]["request"])
    out = base / key
    result = build_brief(request, bundle, isolated(out))
    path = publish_brief(result, out / "reports")
    b, _ = read_brief_report(path)
    atomic_write(
        out / "size.json",
        canonical_json(
            dict(
                folder=str(path.relative_to(root)),
                signal=b.last_bar_id,
                sizes={f.name: f.stat().st_size for f in path.iterdir()},
            )
        ),
    )


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    if sys.argv[2] == "minutes":
        minutes(root, sys.argv[3])
    else:
        measure(root, sys.argv[2], int(sys.argv[3]))
