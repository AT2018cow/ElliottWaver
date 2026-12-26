"""Bounded candidate runs with per-input checks against the release."""

import json
import resource
from pathlib import Path
from time import monotonic

import yaml

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from scripts._wave_oracle import first_hits
from scripts.verify_multi_index import require, sha


def candidate_root(run):
    key = digest([package_source_digest(), sha(run / "baseline-seal.json"), sha(Path(__file__))])
    return run / "candidates" / key


def frozen_source(run, sid):
    return SnapshotStore.read_archive(run / "cache/snapshots" / sid, sid)


def assert_paths(rows, bundle):
    """Linear raw-bar oracle for complete, unadjusted H1 and H2 inputs."""
    raw = bundle.raw_bars
    indexes = {b.bar_id: i for i, b in enumerate(raw)}
    for row in rows:
        if not row.endpoint or row.has_gap:
            continue
        start = indexes[row.endpoint.extreme] + 1
        for item in row.levels:
            c = item.condition
            expected = first_hits(raw[start:], {"boundary": (c.side, c.op, c.price)})
            require(
                (item.hit.raw_id if item.hit else None) == (expected[1] if expected else None),
                (row.rank, item.level_id, expected),
            )


def business(brief):
    return brief.model_dump(
        mode="json",
        exclude={"evolution", "leg_review", "wave_evidence", "generated_at", "brief_digest"},
    )


def h1_cell(run, directory, seal, key, limit, depth, resume):
    started = monotonic()
    ref = run / "baseline" / f"{key}-{limit}" / "cell.json"
    baseline = json.loads(ref.read_bytes())
    case = seal["fixed"][key]["case"]
    settings = yaml.safe_load((run / "replay.yaml").read_bytes())
    settings["search"]["classical_max_candidates"] = limit
    settings["cache"]["directory"] = str(directory / "cache")
    settings["output"]["directory"] = str(directory / "reports")
    cfg = Settings(**settings)
    request = AnalysisRequest.model_validate({**case["request"], "top_k": depth})
    source = frozen_source(run, case["source"]["snapshot_id"])
    out = directory / f"{key}-{limit}-{depth}"
    cell = out / "cell.json"
    identity = digest([request, sha(ref), cfg, package_source_digest(), sha(Path(__file__))])
    if not cell.exists() or not resume:
        current = build_brief(request, source, cfg)
        b = current.brief
        Brief.model_validate_json(b.model_dump_json())
        require(len(current.assessments) == len(baseline["rows"]) == b.wave_evidence.pool, key)
        for row, old in zip(current.assessments, baseline["rows"], strict=True):
            require(
                (row.rank, row.scenario_id, row.weight) == (old["rank"], old["id"], old["weight"]),
                row.rank,
            )
        assert_paths(current.assessments, current.prepared)
        path = publish_brief(current, out)
        atomic_write(out / "pool.json", canonical_json(current.assessments))
        data = dict(
            identity=identity,
            path=str(path.relative_to(out)),
            archive=b.brief_digest,
            pool=sha(out / "pool.json"),
            digest=digest(current.qualified),
            elapsed=monotonic() - started,
            peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        )
        atomic_write(cell, canonical_json(data))
    data = json.loads(cell.read_bytes())
    require(data["identity"] == identity and data["pool"] == sha(out / "pool.json"), cell)
    b, _ = read_brief_report(out / data["path"], expected_digest=data["archive"])
    if depth == 3:
        prior, _ = read_brief_report(run / baseline["paths"]["default"]["folder"])
        require(data["digest"] == baseline["pool_digest"], "full pool changed")
        require(
            business(prior) == business(b),
            (
                "original brief changed",
                [k for k in business(prior) if business(prior)[k] != business(b).get(k)],
            ),
        )
    ev = b.wave_evidence
    require(b.last_bar_id == case["signal_bar_id"] and ev.pool == len(baseline["rows"]), cell)
    if key == "cn-000688-retention" and limit == 6000:
        for i, when in enumerate(["2026-04-15", "2026-05-06", "2026-05-06"]):
            row = ev.counts[i]
            require(
                row.tier == "ENDED"
                and any(x.hit and str(x.hit.end_at.date()) == when for x in row.levels),
                (key, row.rank),
            )
    print(key, limit, depth, ev.tiers, "RSS KiB", data["peak"], flush=True)
    return data["pool"], digest(ev)


def run_current(args):
    run = args.run.resolve()
    seal = json.loads((run / "manifest.json").read_bytes())
    out = candidate_root(run)
    print("candidate", out, flush=True)
    result = {}
    for key in seal["policy"]["H1"]:
        if args.case and args.case != key:
            continue
        for limit in seal["policy"]["limits"]:
            if args.limit and limit != args.limit:
                continue
            for depth in (3, 1, 10) if limit == 6000 and not args.case else (3,):
                pair = h1_cell(run, out, seal, key, limit, depth, args.resume)
                require(result.setdefault(f"{key}-{limit}", pair) == pair, "display changed pool")
    require(result, "no registered cases")
    if not args.limit and not args.case:
        atomic_write(out / "H1.json", canonical_json(result))
