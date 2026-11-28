"""Compare the candidate's bounded frozen input with physical prefixes (X03)."""

import argparse
import json
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.quality import proof_gap_times
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.theory_grid import load_theory_grid, read_sealed_grid
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.util import atomic_write, canonical_json
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

PROTOCOLS = Path("docs/protocols")


def cut(source: MarketDataBundle, end_at: datetime, as_of: datetime) -> MarketDataBundle:
    def pairs(analysis, raw):
        rows = tuple(
            (a, b)
            for a, b in zip(analysis, raw, strict=True)
            if max(a.end_at, b.end_at) <= end_at and max(a.usable_at, b.usable_at) <= as_of
        )
        return tuple(zip(*rows, strict=True)) if rows else ((), ())

    bars, raw = pairs(source.bars, source.raw_bars)
    if not raw:
        raise ValueError("registered prefix has no available original bars")
    daily, raw_daily = pairs(source.daily_context, source.raw_daily_context)
    return source.model_copy(
        update=dict(
            as_of=as_of,
            bars=bars,
            raw_bars=raw,
            daily_context=daily,
            raw_daily_context=raw_daily,
            auxiliary=tuple(
                b for b in source.auxiliary if b.end_at <= end_at and b.usable_at <= as_of
            ),
            factors=tuple(
                f
                for f in source.factors
                if f.effective_date <= raw[-1].session_date
                and (f.known_at is None or f.known_at <= as_of)
            ),
            expected_bar_starts=tuple(
                t for t in source.expected_bar_starts if t <= raw[-1].start_at
            ),
            provenance=source.provenance.model_copy(update={"basis_date": raw[-1].session_date}),
        )
    )


def compare(source, request, settings, output):
    physical = cut(source, request.bar_end_at, request.as_of)
    added_rows = len(source.raw_bars) - len(physical.raw_bars)
    if added_rows < 1:
        raise ValueError("no later bars to compare against the physical prefix")
    clipped = build_brief(request, physical, settings, check_windows=False)
    first = publish_brief(clipped, output / "physical", formats=("md", "html"))
    first_files = {p.name: sha256(p.read_bytes()).hexdigest() for p in first.iterdir()}
    full = build_brief(request, source, settings, check_windows=False)
    second = publish_brief(full, output / "with-later-bars", formats=("md", "html"))
    (b1, a1), (b2, a2) = read_brief_report(first), read_brief_report(second)
    if (
        a1.result_digest != a2.result_digest
        or clipped.prepared.snapshot_id != full.prepared.snapshot_id
    ):
        raise ValueError("the prepared input or analysis differs after appending later bars")
    origin = {"source_snapshot_id", "brief_digest", "generated_at"}
    left, right = (b.model_dump(mode="json", exclude=origin) for b in (b1, b2))
    if left != right:
        raise ValueError(
            f"brief semantics differ for: {[field for field in left if left[field] != right[field]]}"
        )
    if first_files != {p.name: sha256(p.read_bytes()).hexdigest() for p in first.iterdir()}:
        raise ValueError("the earlier published result changed")
    raw = full.prepared.raw_bars[-1]
    if raw.end_at != request.bar_end_at or b2.last_bar_end_at != request.bar_end_at:
        raise ValueError("analysis switched to another interval")
    return {
        "as_of": request.as_of,
        "signal_bar_end_at": raw.end_at,
        "signal_raw_bar_id": raw.bar_id,
        "final_source_bar_id": physical.raw_bars[-1].bar_id,
        "status": b2.status,
        "added_later_rows": added_rows,
        "cards": len(b2.cards),
        "missing": proof_gap_times(full.prepared),
        "issues": sorted({row.code for row in b2.issues}),
        "result_digest": a2.result_digest,
        "equivalent_summary": True,
        "physical_report": str(first),
        "appended_report": str(second),
        "physical_files": first_files,
    }


def run(case, registration, output):
    protocol = load_theory_grid(PROTOCOLS / "elliott-wave-history-v1.yaml")
    grid = read_sealed_grid(PROTOCOLS / "elliott-wave-history-grid-v1.json", protocol)
    settings = Settings(
        analysis=dict(engine_profile="classical_v1", max_analysis_bars=180, top_k=8),
        search=dict(max_expansions=14000, max_subwave_depth=1),
    )
    plan = json.loads(registration.read_text())
    if case == "natural-gap":
        entry = plan["natural_gap"]
        if entry["symbol"] in {sample.symbol for sample in protocol.samples}:
            raise ValueError("the independently gapped index must not use the holdout cohort")
        source = SnapshotStore(Path(entry["root"])).load(entry["snapshot_id"])
        gap, start = (
            datetime.fromisoformat(entry[name]) for name in ("missing_open", "signal_open")
        )
        if gap not in proof_gap_times(source):
            raise ValueError("the natural gap does not exist in the original snapshot")
        signal = next(bar for bar in source.raw_bars if bar.start_at == start)
        pairs = [(signal.end_at, signal.usable_at, signal.bar_id)]
        timeframe, symbol = entry["timeframe"], entry["symbol"]
        identity = entry["snapshot_id"], entry["feed"], symbol
    else:
        entry = plan["cases"][case]
        cells = [
            row for row in grid["slots"] if row["split"] != "holdout" and row["status"] == "PRESENT"
        ]
        (cell,) = (item for item in cells if item["key"] == entry["slot"])
        sample = next(s for s in protocol.samples if s.key == cell["sample"])
        source = SnapshotStore(sample.root).load(sample.snapshot_id)
        identity = sample.snapshot_id, sample.feed, sample.symbol
        # Give the candidate later non-holdout rows, not any held-out OHLC.
        through = max(
            datetime.fromisoformat(item["end"]) for item in cells if item["sample"] == sample.key
        )
        ready = max(
            datetime.fromisoformat(item["cutoff"]) for item in cells if item["sample"] == sample.key
        )
        source = cut(source, through, ready)
        finish, cutoff = (datetime.fromisoformat(cell[name]) for name in ("end", "cutoff"))
        i, signal = next((i, bar) for i, bar in enumerate(source.raw_bars) if bar.end_at == finish)
        pairs = [(finish, cutoff, cell["signal_bar_id"])]
        timeframe, symbol = cell["timeframe"], sample.symbol
        count = entry.get("consecutive", 1)
        if count > 1:
            if not timeframe.endswith("m") or i + 1 < count:
                raise ValueError("consecutive proof requires preceding intraday bars")
            for j in range(i + 1 - count, i):
                raw, analysis = source.raw_bars[j], source.bars[j]
                if (
                    raw.session_date != signal.session_date
                    or raw.end_at != source.raw_bars[j + 1].start_at
                ):
                    raise ValueError(
                        "registered consecutive bars do not form a single-session prefix"
                    )
                pairs.append((raw.end_at, max(raw.usable_at, analysis.usable_at), raw.bar_id))
        pairs.sort()
    if (source.instrument.canonical_symbol, source.provenance.feed) != (identity[2], identity[1]):
        raise ValueError("unexpected source identity")
    rows = []
    for end, cutoff, original_id in pairs:
        request = AnalysisRequest(
            symbol=symbol,
            timeframe=timeframe,
            as_of=cutoff,
            bar_end_at=end,
            mode="FROZEN_DATA_REPLAY",
        )
        row = compare(source, request, settings, output)
        if row["final_source_bar_id"] != original_id:
            raise ValueError("source interval does not match registration")
        if case == "natural-gap" and (
            gap not in row["missing"]
            or row["status"] != "INSUFFICIENT_DATA"
            or "UNKNOWN_SESSION_GAPS" not in row["issues"]
        ):
            raise ValueError("undisclosed gap or certifying a gapped decision")
        rows.append(row)
        print(case, end.isoformat(), row["status"], row["added_later_rows"], flush=True)
    payload = dict(
        case=case,
        registration_sha256=sha256(registration.read_bytes()).hexdigest(),
        grid_digest=grid["grid_digest"],
        entry=entry,
        identity=identity,
        settings=settings.model_dump(mode="json"),
        rows=rows,
    )
    atomic_write(output / f"{case}.json", canonical_json(payload) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case")
    parser.add_argument(
        "--registration", type=Path, default=PROTOCOLS / "elliott-wave-prefix-cases-v1.json"
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.case, args.registration, args.output)


if __name__ == "__main__":
    main()
