"""Exercise an installed candidate with simulated market clocks and provider inputs."""

import argparse
import hashlib
import json
import os
from datetime import UTC, date, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from zoneinfo import ZoneInfo

from typer.testing import CliRunner

import elliottwaver
from elliottwaver import brief as briefing
from elliottwaver.cli import daily
from elliottwaver.cli import main as cli
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.router import route_symbol
from elliottwaver.errors import SourceError
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.util import digest
from elliottwaver.visualization import brief_formatter, brief_text

_OLD_CONFIG = """default_index: SPX
analysis:
  engine_profile: hierarchical_v1
data:
  us_index_feed: massive-index
cache:
  directory: existing-cache
output:
  directory: existing-output
  formats: [html, md, png]
"""


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture(request: AnalysisRequest, feed: str) -> MarketDataBundle:
    """Populate real session slots with synthetic prices and explicit mock receipts."""
    base = demo_bundle(request.symbol, timeframe=request.timeframe)
    instrument = route_symbol(request.symbol)
    last = date(2026, 11, 28)
    calendar = load_calendar(instrument, last - timedelta(days=680), last)
    sessions = tuple(s for s in calendar.sessions if s.date <= last)
    if request.timeframe == "1d":
        windows = tuple((s.date, *bar_window(s, instrument.market)) for s in sessions)[-410:]
    else:
        buffer = timedelta(minutes=20 if instrument.market == "US" else 0)
        windows = tuple(
            (s.date, opened, closed, closed + buffer)
            for s in sessions[-38:]
            for opened, closed in intraday_windows(s, 15)
        )[-510:]
    prices = (base.bars[0],) * max(0, len(windows) - len(base.bars)) + base.bars
    bars = tuple(
        bar.model_copy(
            update=dict(
                session_date=day,
                start_at=opened,
                end_at=closed,
                available_at=nominal,
                observed_at=nominal,
            )
        )
        for bar, (day, opened, closed, nominal) in zip(
            prices[-len(windows) :], windows, strict=True
        )
        if nominal <= request.as_of
    )
    return MarketDataBundle(
        timeframe=request.timeframe,
        instrument=instrument,
        as_of=request.as_of,
        bars=bars,
        raw_bars=bars,
        sessions=tuple(s.date for s in calendar.sessions),
        provenance=base.provenance.model_copy(
            update=dict(
                feed=feed,
                price_coordinate_id=digest(["simulated-day-use", request.symbol]),
                basis_date=bars[-1].session_date,
                requested_start=bars[0].session_date,
                requested_end=request.as_of.astimezone(ZoneInfo(instrument.timezone)).date(),
                calendar_version=calendar.version,
            )
        ),
        expected_bar_starts=tuple(bar.start_at for bar in bars)
        if request.timeframe == "15m"
        else (),
    )


def _assert_outputs(path, brief, analysis, terminal):
    assert brief.engine_version == analysis.engine_version
    assert (
        brief.config_hash == analysis.config_hash and brief.result_digest == analysis.result_digest
    )
    assert (path / "daily.html").is_file()
    md = (path / "report.md").read_text()
    html = (path / "index.html").read_text()
    assert "核对依据" in md and "核对依据" in html
    assert not list(path.glob("*.png"))
    outcome = brief_text.status_text(brief.status)
    assert all(outcome in body for body in (terminal, md, html))
    if not brief.cards:
        return None
    card = brief.cards[0]
    matching = next(item for item in analysis.scenarios if item.scenario_id == card.scenario_id)
    assert card.conditions == matching.conditions
    assert card.structure == matching.structure
    name = brief_text.candidate_title(card)
    assert all(name in body for body in (terminal, md, html))
    structure = card.structure
    if structure:
        assert f"子浪已验证 {structure.verified_depth} 层" in md
        assert f"子浪已验证 {structure.verified_depth} 层" in html
    graph = (path / "daily.html").read_text()
    marker = "Plotly.newPlot("
    payload = graph[graph.rindex(marker) + len(marker) :].lstrip()
    decoder = json.JSONDecoder()
    _, next_field = decoder.raw_decode(payload)
    data, layout_start = decoder.raw_decode(payload[next_field:].lstrip()[1:].lstrip())
    layout, _ = decoder.raw_decode(
        payload[next_field:].lstrip()[1:].lstrip()[layout_start:].lstrip()[1:].lstrip()
    )
    plotted = next(trace for trace in data if trace.get("mode") == "lines+markers+text")
    wave_points = tuple(wave.pivot for wave in matching.completed_waves)
    assert name in plotted["name"]
    assert plotted["x"] == [point.index for point in wave_points]
    assert plotted["y"] == [point.price for point in wave_points]
    assert plotted["customdata"] == [
        [str(point.extreme_at), str(point.confirmed_at)] for point in wave_points
    ]
    invalid = next((cond for cond in card.conditions if cond.kind == "INVALIDATION"), None)
    if invalid is not None:
        line = brief_text.condition_price_text(invalid)
        # The brief header and first screen may show the operational plan's
        # own condition, so the exact scenario price is checked in both details.
        assert line in md and line in html
        assert any(
            shape["type"] == "line"
            and shape["y0"] == shape["y1"] == invalid.price
            and shape["line"]["color"] == "#ce5362"
            for shape in layout["shapes"]
        )
        if not (brief.index_guidance and any(track.plan for track in brief.index_guidance.tracks)):
            assert line in terminal
    return {
        "direction": matching.pattern_direction,
        "scenario_id": matching.scenario_id,
        "structure_id": structure.root_id if structure else None,
        "verified_depth": structure.verified_depth if structure else None,
        "status": brief.status,
        "invalidation": invalid.model_dump(mode="json") if invalid else None,
    }


def run(stage: Path, out: Path):
    manifest = json.loads((stage / "stage.json").read_text())
    wheel = Path(manifest["wheel"])
    installed = Path(manifest["installed"]).resolve()
    assert _sha(wheel) == manifest["wheel_sha256"]
    assert Path(elliottwaver.__file__).resolve().parent == installed / "elliottwaver"
    assert version("elliottwaver") == elliottwaver.__version__ == manifest["package_version"]
    assert daily.DAILY_INDEX_ENGINE_PROFILE == "classical_v1"
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    original = Path.cwd()
    runner = CliRunner()
    now = datetime(2026, 11, 24, tzinfo=UTC)
    calls: list[tuple[str, str, str]] = []
    failed_minutes = False
    outcomes = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    def fetch(request, settings, **_):
        assert request.mode == "LIVE" and settings.analysis.engine_profile == "classical_v1"
        minutes = request.timeframe == "15m"
        feed = (
            (settings.data.cn_index_intraday_feed if minutes else "sina-index")
            if request.symbol.endswith(".SH")
            else settings.data.us_index_feed
        )
        calls.append((request.symbol, request.timeframe, feed))
        if minutes and failed_minutes:
            raise SourceError("模拟盘中源断开")
        return _fixture(request, feed)

    def invoke(args, log):
        start = perf_counter()
        result = runner.invoke(cli.app, args, env={"COLUMNS": "180", "NO_COLOR": "1"})
        elapsed = perf_counter() - start
        (out / f"{log}.stdout").write_text(result.stdout)
        (out / f"{log}.stderr").write_text(result.stderr)
        if result.exit_code != 0:
            if result.exception and not isinstance(result.exception, SystemExit):
                raise result.exception
            raise ValueError(f"{args} exited with {result.exit_code}: {result.output}")
        return result, elapsed

    def one(label, local, periods, message, *, symbol="000688.SH", output=Path("reports")):
        nonlocal now
        zone = ZoneInfo(route_symbol(symbol).timezone)
        now = datetime.fromisoformat(local).replace(tzinfo=zone).astimezone(UTC)
        calls.clear()
        result, elapsed = invoke([symbol], label)
        assert [row[1] for row in calls] == periods
        assert message in result.stdout
        case = dict(label=label, at=now.isoformat(), elapsed_seconds=elapsed, calls=list(calls))
        if symbol == "SPX":
            assert "日用指数分析采用当前经典规则" in result.stderr
            assert all(row[2] == "massive-index" for row in calls)
        else:
            assert "日用指数分析采用当前经典规则" not in result.stderr
        assert (output / symbol / "index.html").is_file()
        folders = sorted((output / symbol / "archive" / "brief").glob("*/brief.json"))
        for relative in folders:
            path = relative.parent
            brief, analysis = brief_formatter.read_brief_report(path)
            delivered = brief_formatter.read_issuance(path, brief)
            if delivered != now:
                continue
            assert "classical-rules-v1" in brief.engine_version
            assert brief.mode == "LIVE" and brief.evidence_as_of == now
            if brief.timeframe == "15m":
                assert brief.background_state == "AVAILABLE", brief.issues
            assert not any(item.status == "APPROVED" for item in brief.forecasts)
            card = _assert_outputs(path, brief, analysis, result.stdout)
            case.setdefault("published", []).append(
                dict(
                    path=str(path.relative_to(out)) if path.is_absolute() else str(path),
                    timeframe=brief.timeframe,
                    archive=brief.brief_digest,
                    signal=brief.last_bar_id,
                    weekly=brief.weekly is not None,
                    background=brief.background_state,
                    status=brief.status,
                    issue_codes=[item.code for item in brief.issues],
                    card=card,
                )
            )
        assert sorted(row["timeframe"] for row in case["published"]) == sorted(
            [period for period in periods if not (failed_minutes and period == "15m")]
        )
        if "当前为非交易时段" in message:
            assert "周线背景" in (Path(case["published"][0]["path"]) / "report.md").read_text()
            assert case["published"][0]["weekly"] is True
        outcomes.append(case)
        print(label, periods, round(elapsed, 2), flush=True)
        return result.stdout

    try:
        os.chdir(out)
        with (
            patch.object(cli, "datetime", Clock),
            patch.object(briefing, "datetime", Clock),
            patch.object(cli, "fetch_bundle", fetch),
            patch.object(
                cli,
                "publish_brief",
                lambda *args: brief_formatter.publish_brief(*args, clock=lambda: now),
            ),
        ):
            invoke(["init", "000688.SH", "--yes"], "setup")
            config = Path("config.local.yaml")
            initial = config.read_bytes()
            first = one("premarket", "2026-11-24T09:20:00", ["1d"], "当前为非交易时段")
            assert "与上次相比" not in first
            one("first-bar-pending", "2026-11-24T09:35:00", ["1d"], "盘中行情待更新")
            opened = one("in-session", "2026-11-24T10:30:00", ["1d", "15m"], "60 分钟背景")
            assert "与上次相比" in opened
            one("lunch", "2026-11-24T11:45:00", ["1d"], "当前为非交易时段")
            failed_minutes = True
            one("failed-provider", "2026-11-24T13:30:00", ["1d", "15m"], "模拟盘中源断开")
            failed_minutes = False
            one("after-close", "2026-11-24T15:30:00", ["1d"], "当前为非交易时段")
            one("weekend", "2026-11-28T10:00:00", ["1d"], "当前为非交易时段")
            history, _ = invoke(["history", "--json"], "history")
            rows = json.loads(history.stdout)
            assert {row["timeframe"] for row in rows} == {"1d", "15m"}
            assert config.read_bytes() == initial

            config.write_text(_OLD_CONFIG)
            one(
                "old-config",
                "2026-11-24T08:30:00",
                ["1d"],
                "当前为非交易时段",
                symbol="SPX",
                output=Path("existing-output"),
            )
            assert config.read_text() == _OLD_CONFIG
            assert not Path("reports/SPX").exists()
            assert Path("existing-cache").is_dir()
    finally:
        os.chdir(original)
        (out / "matrix.json").write_text(
            json.dumps(
                dict(
                    mode="SIMULATED_MARKET_AND_RECEIPT_CLOCKS",
                    installed_origin=elliottwaver.__file__,
                    wheel_sha256=manifest["wheel_sha256"],
                    expected_cases=8,
                    completed_cases=len(outcomes),
                    cases=outcomes,
                ),
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.stage.resolve(), args.output)
