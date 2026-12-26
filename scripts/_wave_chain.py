"""Continuous dual-path history replay on the fixed H2 dates."""

import json
import resource
from datetime import datetime
from pathlib import Path
from time import monotonic

from elliottwaver.brief import attach_previous, build_brief
from elliottwaver.config import Settings
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from scripts._wave_candidate import assert_paths, business, candidate_root, frozen_source
from scripts.verify_index_decision_usability import (
    audit_watch_rows,
    physical_prefix,
    reading_signature,
)
from scripts.verify_multi_index import require, sha


def replay_day(request, source, settings, prior, root):
    run = build_brief(request, source, settings)
    previous, previous_result, previous_source = prior or (None, None, None)
    run = attach_previous(
        run,
        previous,
        previous_result=previous_result,
        previous_source=previous_source,
        current_source=source,
    )
    assert_paths(run.assessments, run.prepared)
    path = publish_brief(run, root, formats=())
    report = read_brief_report(path, expected_digest=run.brief.brief_digest)
    return report + (source,), dict(
        folder=str(path.relative_to(root)),
        archive=run.brief.brief_digest,
        pool=digest(run.assessments),
        manifest=sha(path / "manifest.json"),
    )


def evolution_signature(brief):
    changes = [
        v.model_dump(exclude={"origin", "lineage", "prior", "watch_id"})
        for v in brief.evolution.changes
    ]
    watches = [
        (
            w.terms.model_dump(exclude={"origin_snapshot"}),
            w.short_state,
            w.state,
            w.touches,
            w.checked_through,
            w.first_gap_reason,
        )
        for w in brief.evolution.additional
    ]
    return digest([changes, watches, brief.leg_review])


def validate_day(current, clipped, reference, old_digest):
    b, _, source = current
    other = clipped[0]
    require(
        reading_signature(b) == reading_signature(other), "prefix changed original observations"
    )
    require(b.wave_evidence == other.wave_evidence, "prefix changed evidence")
    require(evolution_signature(b) == evolution_signature(other), "prefix changed evolution")
    fields = business(b)
    if old_digest:
        fields["previous"]["previous_digest"] = old_digest
    require(
        digest(fields) == reference["digest"],
        (b.symbol, b.market_asof, "original terms changed", digest(fields), reference["digest"]),
    )
    pairs = {b.session_date: (b, r) for b, r in zip(source.bars, source.raw_bars, strict=True)}
    require(audit_watch_rows(b, source, pairs) == reference["watches"], "watch oracle")
    extended = b.index_decision.model_copy(update={"watches": b.evolution.additional})
    audit_watch_rows(b.model_copy(update={"index_decision": extended}), source, pairs)
    require(b.wave_evidence.reviewed == reference["qualified"], "missing candidate")


def run_chain(args):
    run = args.run.resolve()
    seal = json.loads((run / "manifest.json").read_bytes())
    base = candidate_root(run) / "H2" / sha(Path(__file__))[:16]
    allrows = []
    for symbol in seal["policy"]["H2"]:
        settings = Settings(
            analysis={"engine_profile": "classical_v1"},
            cache={"directory": base / "cache"},
            output={"directory": base / "reports"},
        )
        grid = [r for r in seal["H2"] if r["symbol"] == symbol]
        refs = json.loads((run / "baseline/H2" / (symbol + ".json")).read_bytes())["rows"]
        source = frozen_source(run, grid[0]["snapshot"])
        prior = {}
        previous_digest = None
        upstream = sha(run / "baseline-seal.json")
        for slot, ref in zip(grid, refs, strict=True):
            started = monotonic()
            day = slot["day"]
            as_of = datetime.fromisoformat(slot["as_of"])
            request = AnalysisRequest(
                symbol=symbol,
                as_of=as_of,
                bar_end_at=datetime.fromisoformat(slot["bar_end_at"]),
                mode="FROZEN_DATA_REPLAY",
            )
            current = {}
            folder = base / symbol / day
            record = folder / "cell.json"
            key = digest([slot, request, upstream])
            reuse = args.resume and record.exists()
            data = json.loads(record.read_bytes()) if reuse else {"key": key}
            require(data["key"] == key, record)
            for label, bundle in [("whole", source), ("prefix", physical_prefix(source, as_of))]:
                root = folder / label
                if reuse:
                    report = data[label]
                    path = root / report["folder"]
                    require(sha(path / "manifest.json") == report["manifest"], path)
                    current[label] = read_brief_report(path, expected_digest=report["archive"]) + (
                        bundle,
                    )
                else:
                    current[label], data[label] = replay_day(
                        request, bundle, settings, prior.get(label), root
                    )
            require(data["whole"]["pool"] == data["prefix"]["pool"], record)
            validate_day(current["whole"], current["prefix"], ref, previous_digest)
            previous_digest = ref["digest"]
            if not reuse:
                data.update(
                    elapsed=monotonic() - started,
                    peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                )
                atomic_write(record, canonical_json(data))
            upstream = sha(record)
            prior = current
            allrows.append(
                dict(symbol=symbol, day=day, path=str(record.relative_to(base)), sha=upstream)
            )
            print("H2", symbol, day, "verified", flush=True)
            if args.batch == "E" and args.limit == len(allrows):
                return
    require(len(allrows) == 20, "H2 incomplete")
    atomic_write(base / "verified.json", canonical_json(allrows))
