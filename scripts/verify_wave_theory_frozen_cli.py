"""Publish one pre-registered physical market prefix with an installed candidate."""

import argparse
import hashlib
import json
import os
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from typer.testing import CliRunner
from verify_wave_theory_prefix import cut

import elliottwaver
from elliottwaver.cli import main as cli
from elliottwaver.config import DataConfig
from elliottwaver.data import yahoo_provider
from elliottwaver.data.periods import as_weekly
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.theory_grid import load_theory_grid, read_sealed_grid
from elliottwaver.visualization.brief_formatter import read_brief_report
from elliottwaver.visualization.brief_text import candidate_title, status_text

REPO = Path(__file__).resolve().parents[1]
PROTOCOLS = REPO / "docs/protocols"
REGISTRATION = PROTOCOLS / "elliott-wave-day-use-cases-v1.json"


def _registered_weekly_source(case, slot):
    received_at = datetime.fromisoformat(case["provider_response_received_at"])
    cutoff = datetime.fromisoformat(case["cutoff"])
    end = datetime.fromisoformat(slot["end"])
    if (
        slot["split"] == "holdout"
        or slot["timeframe"] != "1w"
        or datetime.fromisoformat(slot["cutoff"]) != cutoff
        or not end < cutoff < received_at
    ):
        raise ValueError("supplement must match an existing non-holdout weekly cutoff")
    raw = (REPO / case["provider_response"]).read_bytes()
    response_id = hashlib.sha256(raw).hexdigest()
    if response_id != case["provider_response_sha256"]:
        raise ValueError("registered provider response changed")
    payload = json.loads(raw)
    (result,) = payload["chart"]["result"]
    assert result["meta"]["instrumentType"] == "INDEX"
    assert result["meta"]["symbol"] == case["provider_symbol"]
    assert len(set(result["timestamp"])) == len(result["timestamp"])
    assert all(
        case["provider_period1"] <= t < case["provider_period2"] for t in result["timestamp"]
    )

    class ReceiptClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return received_at.astimezone(tz)

    def reply(method, url, *, params, **_):
        assert method == "GET" and url.endswith("/" + case["provider_symbol"])
        assert params == {
            "interval": "1d",
            "period1": case["provider_period1"],
            "period2": case["provider_period2"],
            "includePrePost": "false",
        }
        return payload

    start, through = (date.fromisoformat(case[key]) for key in ("start", "through"))
    with (
        patch.object(yahoo_provider, "request_json", reply),
        patch.object(yahoo_provider, "datetime", ReceiptClock),
    ):
        source = yahoo_provider.YahooIndexProvider(DataConfig(), feed=case["feed"]).fetch(
            route_symbol(case["symbol"]), start, through, cutoff
        )
    assert len(source.raw_bars) == case["expected_original_days"]
    assert source.raw_bars[0].session_date == start and source.raw_bars[-1].session_date == through
    assert all(bar.observed_at == received_at for bar in source.raw_bars)
    weekly = as_weekly(source)
    assert weekly.bars[-1].end_at == end
    assert len(weekly.bars) >= case["minimum_complete_weeks"]
    return source, cutoff, end, response_id


def verify(case_id: str, stage: Path, output: Path, registration_path: Path) -> None:
    stage_meta = json.loads((stage / "stage.json").read_text())
    assert (
        Path(elliottwaver.__file__).resolve().parent
        == Path(stage_meta["installed"]) / "elliottwaver"
    )
    assert version("elliottwaver") == stage_meta["package_version"]
    protocol = load_theory_grid(PROTOCOLS / "elliott-wave-history-v1.yaml")
    grid = read_sealed_grid(PROTOCOLS / "elliott-wave-history-grid-v1.json", protocol)
    registration_bytes = registration_path.read_bytes()
    registration = json.loads(registration_bytes)
    case = next(row for row in registration["cases"] if row["id"] == case_id)
    slot = None
    provider_response_id = None
    if case["scope"] == "supplement":
        slot = next(row for row in grid["slots"] if row["key"] == case["same_cutoff_as"])
        source, cutoff, end, provider_response_id = _registered_weekly_source(case, slot)
        symbol, timeframe = source.instrument.canonical_symbol, "1w"
        original, signal = source.snapshot_id, source.raw_bars[-1].bar_id
    elif case["scope"] == "gap":
        entry = json.loads((PROTOCOLS / case["registration"].split("#")[0]).read_text())[
            "natural_gap"
        ]
        symbol, timeframe = entry["symbol"], entry["timeframe"]
        assert symbol not in {item.symbol for item in protocol.samples}
        root, original = Path(entry["root"]), entry["snapshot_id"]
        source = SnapshotStore(REPO / root).load(original)
        original_signal = next(
            bar
            for bar in source.raw_bars
            if bar.start_at == datetime.fromisoformat(entry["signal_open"])
        )
        cutoff, end = original_signal.usable_at, original_signal.end_at
        signal = original_signal.bar_id
    else:
        slot = next(row for row in grid["slots"] if row["key"] == case["slot"])
        if slot["split"] == "holdout" or slot["status"] != "PRESENT":
            raise ValueError("use only registered, present non-holdout cases")
        sample = next(item for item in protocol.samples if item.key == slot["sample"])
        symbol, timeframe = sample.symbol, slot["timeframe"]
        original = sample.snapshot_id
        source = SnapshotStore(REPO / sample.root).load(original)
        cutoff, end = (datetime.fromisoformat(slot[field]) for field in ("cutoff", "end"))
        signal = slot["signal_bar_id"]
    prefix = cut(source, end, cutoff)
    assert prefix.raw_bars[-1].bar_id == signal
    assert len(prefix.raw_bars) < len(source.raw_bars) or case["scope"] in {"gap", "supplement"}
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    disk = SnapshotStore(output / ".cache/elliottwaver")
    snapshot = disk.save(prefix)
    config = output / "config.local.yaml"
    config.write_text("analysis:\n  engine_profile: classical_v1\n")
    original_cwd = Path.cwd()
    timings = {"snapshot_read": 0.0, "analysis": 0.0, "publication": 0.0}

    def measure(method, phase):
        def wrapped(*args, **kwargs):
            before = perf_counter()
            try:
                return method(*args, **kwargs)
            finally:
                timings[phase] += perf_counter() - before

        return wrapped

    try:
        os.chdir(output)
        with (
            patch.object(SnapshotStore, "load", measure(SnapshotStore.load, "snapshot_read")),
            patch.object(cli, "build_brief", measure(cli.build_brief, "analysis")),
            patch.object(cli, "publish_brief", measure(cli.publish_brief, "publication")),
        ):
            started = perf_counter()
            result = CliRunner().invoke(
                cli.app,
                [
                    "brief",
                    symbol,
                    "--offline",
                    "--snapshot",
                    snapshot,
                    "--as-of",
                    cutoff.isoformat(),
                    "--timeframe",
                    timeframe,
                ],
                env={"COLUMNS": "180", "NO_COLOR": "1"},
            )
            elapsed = perf_counter() - started
    finally:
        os.chdir(original_cwd)
    (output / "terminal.log").write_text(result.stdout)
    (output / "stderr.log").write_text(result.stderr)
    if result.exit_code not in (0, 3):
        raise ValueError(f"unexpected command result {result.exit_code}: {result.output}")
    (artifact,) = (output / "reports" / symbol / "archive" / "brief").glob("*/brief.json")
    folder = artifact.parent
    brief, note = read_brief_report(folder)
    assert brief.mode == "FROZEN_DATA_REPLAY" and brief.timeframe == timeframe
    assert brief.as_of == cutoff and brief.source_snapshot_id == snapshot
    assert brief.last_bar_end_at == end
    assert not (folder / "issuance.json").exists()
    assert not any(row.status == "APPROVED" for row in brief.forecasts)
    if timeframe != "1w":
        assert brief.last_bar_id == signal
    else:
        # Explicit weekly requests must preserve the original completed day as
        # well as the derived weekly identity bound into the analysis archive.
        weekly_input = disk.load(brief.input_snapshot_id)
        assert weekly_input.raw_daily_context[-1].bar_id == signal
        assert weekly_input.raw_bars[-1].bar_id == brief.last_bar_id
    views = [result.stdout, (folder / "report.md").read_text(), (folder / "index.html").read_text()]
    assert all(status_text(brief.status) in view for view in views)
    if brief.cards:
        assert all(candidate_title(brief.cards[0]) in view for view in views)
    if case["scope"] == "gap":
        assert result.exit_code == 3 and brief.status == "INSUFFICIENT_DATA"
        assert not brief.cards and any(item.code == "UNKNOWN_SESSION_GAPS" for item in brief.issues)
    record = {
        "case": case,
        "registration_sha256": hashlib.sha256(registration_bytes).hexdigest(),
        "wheel_sha256": stage_meta["wheel_sha256"],
        "mode": brief.mode,
        "timeframe": timeframe,
        "source_snapshot_id": original,
        "physical_prefix_id": snapshot,
        "signal_raw_bar_id": signal,
        "analysis_bar_id": brief.last_bar_id,
        "physical_prefix_bars": len(prefix.raw_bars),
        "status": brief.status,
        "exit_code": result.exit_code,
        "cards": len(brief.cards),
        "background_state": brief.background_state,
        "brief_digest": brief.brief_digest,
        "analysis_digest": note.result_digest,
        "engine": brief.engine_version,
        "config_hash": brief.config_hash,
        "issues": sorted({item.code for item in brief.issues}),
        "search_truncated": note.diagnostics.search_truncated,
        "truncation_reason": note.diagnostics.truncation_reason,
        "whole_command_seconds": elapsed,
        "phase_seconds": timings,
        "report": str(folder.relative_to(output)),
    }
    if provider_response_id is not None:
        record["provider_response_sha256"] = provider_response_id
        record["complete_weeks"] = len(as_weekly(prefix).bars)
    (output / "result.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    print(case_id, brief.status, len(brief.cards), brief.background_state, round(elapsed, 2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case")
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--registration", default=REGISTRATION, type=Path)
    args = parser.parse_args()
    verify(args.case, args.stage.resolve(), args.output, args.registration.resolve())
