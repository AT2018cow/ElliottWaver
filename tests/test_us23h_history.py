import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar, parse_as_of, session_date_at
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_history import import_us_history
from elliottwaver.data.us_index_series import qualified_archived_index
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    MarketDataBundle,
    NoTradeInterval,
    Provenance,
    USArchiveCalendar,
)
from elliottwaver.service import AnalysisService
from elliottwaver.settlement import SettlementStore
from elliottwaver.us_index_desk import publication_reading
from elliottwaver.visualization.brief_formatter import read_brief_report
from scripts.evaluate_us23h_history import HistoricalStudy, evaluate


@pytest.fixture
def manifest(tmp_path):
    path = tmp_path / "history.json"
    (tmp_path / "replay.yaml").write_text("{}")
    body = {
        "version": 1,
        "market_through": "2026-12-08T09:22:17Z",
        "baseline_revision": "abdf535",
        "snapshot_store": "historical-cache",
        "config": "replay.yaml",
        "rows": [
            {
                "id": "unavailable-spy",
                "group": "H1",
                "subject": "ETF",
                "instrument_id": "alpaca:spy",
                "symbol": "SPY",
                "timeframe": "1m",
                "snapshot_id": "a" * 64,
                "snapshot_manifest_sha256": "b" * 64,
                "feed": "sip",
                "adjustment": "provider_all",
                "price_coordinate": "test",
                "session_profile": "nyse-arca-23h-v1",
                "calendar_version": "nyse-arca-23h-v1/fixture",
                "market_cutoff": "2026-12-07T08:36:01Z",
                "bar_end_at": "2026-12-07T08:16:00Z",
            }
        ],
    }
    path.write_text(json.dumps(body))
    return path


def test_history_keeps_missing_snapshots_in_the_denominator(manifest, tmp_path):
    output = tmp_path / "results"
    summary = evaluate(manifest, output)

    assert summary["expected"] == 1
    assert summary["results"] == {"INPUT_MISSING": 1}
    assert summary["rows"][0]["id"] == "unavailable-spy"
    assert evaluate(manifest, output) == summary

    (tmp_path / "replay.yaml").write_text("analysis:\n  min_anchor_bars: 65\n")
    with pytest.raises(ValueError, match="inputs, configuration or implementation changed"):
        evaluate(manifest, output)


def test_history_rejects_cutoffs_past_the_frozen_market_end(manifest):
    body = json.loads(manifest.read_text())
    body["rows"][0]["market_cutoff"] = "2026-12-08T09:22:18Z"
    with pytest.raises(ValueError, match="cutoff falls outside"):
        HistoricalStudy.model_validate(body)


def test_venue_history_independently_anchors_an_overnight_session(tmp_path):
    day = date(2026, 11, 30)
    cutoff = datetime(2026, 11, 30, 6, 32, tzinfo=UTC)
    venue = USArchiveCalendar.model_validate(
        {
            "venue": "ATS-TEST",
            "regime": "night-2026",
            "kind": "TRADE_VENUE",
            "first_day": day,
            "last_day": date(2026, 12, 6),
            "sessions": [
                {
                    "day": day,
                    "windows": [
                        {
                            "start_at": "2026-11-29T21:30:00-05:00",
                            "end_at": "2026-11-29T23:00:00-05:00",
                        },
                        {
                            "start_at": "2026-11-30T00:00:00-05:00",
                            "end_at": "2026-11-30T01:30:00-05:00",
                        },
                    ],
                }
            ],
        }
    )
    instrument = route_symbol("SPY").model_copy(
        update={
            "identity_verified": True,
            "us_archive_calendar": venue,
        }
    )
    calendar = load_calendar(instrument, day, day)
    trading_day = calendar.session(day)
    slots = tuple(intraday_windows(trading_day, 1))
    assert len(slots) == 180
    assert session_date_at(instrument, slots[0][0]) == day
    assert parse_as_of(day.isoformat(), instrument, cutoff, 2) == cutoff
    assert not any(slot[0].hour == 4 for slot in slots)
    delay = timedelta(minutes=2)
    bars = tuple(
        Bar(
            start_at=opened,
            end_at=closed,
            session_date=day,
            available_at=closed + delay,
            observed_at=closed + delay,
            open=100 + (i % 11) * 0.1,
            close=100 + (i % 11) * 0.1,
            high=101 + (i % 11) * 0.1,
            low=99 + (i % 11) * 0.1,
            volume=50,
        )
        for i, (opened, closed) in enumerate(slots)
        if i != 3
    )
    opened, closed = slots[3]
    empty = NoTradeInterval(
        start_at=opened,
        end_at=closed,
        session_date=day,
        available_at=closed + delay,
        observed_at=closed + delay,
        receipt_sha256="c" * 64,
    )
    bundle = MarketDataBundle(
        instrument=instrument,
        timeframe="1m",
        as_of=cutoff,
        bars=bars,
        raw_bars=bars,
        sessions=(day,),
        expected_bar_starts=tuple(a for a, _ in slots),
        no_trade_intervals=(empty,),
        provenance=Provenance(
            provider="fixture_archive",
            feed="test-venue",
            adjustment="none",
            basis_date=day,
            price_coordinate_id="ats-native",
            session_profile=venue.profile,
            calendar_version=calendar.version,
            fetched_at=cutoff,
            requested_start=day,
            requested_end=day,
            nominal_session_delay_minutes=2,
            frozen_source=True,
        ),
    )
    data = tmp_path / "engine-input.json"
    data.write_text(bundle.model_dump_json())
    manifest_file = tmp_path / "venue.json"
    manifest_file.write_text(
        json.dumps(
            {
                "version": "us-history-v1",
                "symbol": "SPY",
                "asset_id": instrument.instrument_id,
                "provider": "fixture_archive",
                "feed": "test-venue",
                "series_id": "spy-ats-night",
                "session_profile": venue.profile,
                "adjustment": "none",
                "source_timeframe": "1m",
                "clock": "NOMINAL",
                "nominal_delay_minutes": 2,
                "market_cutoff": cutoff.isoformat(),
                "first_session": day.isoformat(),
                "last_session": day.isoformat(),
                "parts": [
                    {
                        "kind": "bundle",
                        "path": data.name,
                        "sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
                    }
                ],
            }
        )
    )
    root = tmp_path / "scratch"
    cache = SnapshotStore(root)
    source = import_us_history(manifest_file, cache, now=cutoff)
    coarse = import_us_history(manifest_file, cache, timeframe="15m", now=cutoff)
    assert len(coarse.bars) == 12
    assert coarse.raw_bars[0].volume == 14 * 50
    assert coarse.raw_bars[6].start_at == datetime(2026, 11, 30, 5, tzinfo=UTC)
    assert source.instrument.us_session_profile == venue.profile

    config = tmp_path / "replay.yaml"
    config.write_text(
        f"cache:\n  directory: {root}\noutput:\n  directory: {tmp_path / 'reports'}\n"
    )
    runner = CliRunner()
    brief = runner.invoke(
        app,
        [
            "brief",
            "SPY",
            "--offline",
            "--snapshot",
            source.snapshot_id,
            "--format",
            "json",
            "--config",
            str(config),
        ],
    )
    assert brief.exit_code == 0, (brief.output, brief.exception)
    hist = runner.invoke(
        app, ["history", "SPY", "--session", "archive", "--json", "--config", str(config)]
    )
    assert hist.exit_code == 0, (hist.output, hist.exception)
    (row,) = json.loads(hist.stdout)
    assert row["us_archive_series"] == "spy-ats-night"
    report = Path(row["path"])
    saved, _ = read_brief_report(report)
    assert saved.mode == "FROZEN_DATA_REPLAY" and saved.index_guidance is None
    regular = runner.invoke(app, ["history", "SPY", "--json", "--config", str(config)])
    assert regular.exit_code == 0 and not json.loads(regular.stdout)
    other = source.model_copy(
        update={
            "provenance": source.provenance.model_copy(
                update={
                    "us_history": source.provenance.us_history.model_copy(
                        update={"series_id": "other"}
                    ),
                }
            ),
        }
    )
    with pytest.raises(DataError, match="SETTLEMENT_SOURCE_MISMATCH"):
        SettlementStore(root).settle_brief(saved, report, other)

    third = day + timedelta(days=2)
    first_session = venue.sessions[0]
    next_session = first_session.model_copy(
        update={
            "day": third,
            "windows": tuple(
                w.model_copy(
                    update={
                        "start_at": w.start_at + timedelta(days=2),
                        "end_at": w.end_at + timedelta(days=2),
                    }
                )
                for w in first_session.windows
            ),
        }
    )
    unknown = day + timedelta(days=1)
    archive = venue.model_copy(
        update={"sessions": (first_session, next_session), "unverified_days": (unknown,)}
    )
    later_bars = tuple(
        bar.model_copy(
            update={
                "session_date": third,
                "start_at": bar.start_at + timedelta(days=2),
                "end_at": bar.end_at + timedelta(days=2),
                "available_at": bar.available_at + timedelta(days=2),
                "observed_at": bar.observed_at + timedelta(days=2),
            }
        )
        for bar in bars
    )
    later_empty = empty.model_copy(
        update={
            "session_date": third,
            "start_at": empty.start_at + timedelta(days=2),
            "end_at": empty.end_at + timedelta(days=2),
            "available_at": empty.available_at + timedelta(days=2),
            "observed_at": empty.observed_at + timedelta(days=2),
        }
    )
    joined = source.model_copy(
        update={
            "as_of": cutoff + timedelta(days=2),
            "instrument": instrument.model_copy(update={"us_archive_calendar": archive}),
            "bars": (*bars, *later_bars),
            "raw_bars": (*bars, *later_bars),
            "sessions": (day, unknown, third),
            "expected_bar_starts": (
                *source.expected_bar_starts,
                *(i + timedelta(days=2) for i in source.expected_bar_starts),
            ),
            "no_trade_intervals": (empty, later_empty),
        }
    )
    (gap,) = missing_intervals(joined)
    assert gap == datetime(2026, 12, 1, 5, tzinfo=UTC)
    assert not missing_intervals(joined, third)
    ask = AnalysisRequest(
        symbol="SPY", timeframe="1m", as_of=joined.as_of, mode="FROZEN_DATA_REPLAY"
    )
    analysis = AnalysisService(
        Settings(analysis={"engine_profile": "classical_v1"})
    ).analyze_bundle(ask, joined)
    assert analysis.status == "INSUFFICIENT_DATA"


def test_registered_alternate_remains_its_own_points_only_offline_series(tmp_path):
    day = date(2026, 11, 30)
    opened = datetime(2026, 11, 30, 14, 0, tzinfo=UTC)
    close = opened + timedelta(minutes=70)
    cutoff = close + timedelta(minutes=2)
    calendar_doc = tmp_path / "dated-calendar.txt"
    calendar_doc.write_text("Synthetic QMI publisher calendar for contract tests only.\n")
    doc_hash = hashlib.sha256(calendar_doc.read_bytes()).hexdigest()
    schedule = USArchiveCalendar.model_validate(
        {
            "venue": "NASDAQ",
            "regime": "unit-test",
            "kind": "INDEX_PUBLICATION",
            "first_day": day,
            "last_day": day + timedelta(days=1),
            "unverified_days": (day + timedelta(days=1),),
            "sessions": (
                {
                    "day": day,
                    "windows": ({"phase": "INDEX_GTH", "start_at": opened, "end_at": close},),
                },
            ),
            "index_definition": {
                "publisher_series_id": "QMI",
                "provider_symbol": "QMI",
                "close_rule": "POINTS_ONLY",
                "calendar_evidence_sha256": doc_hash,
            },
        }
    )
    instrument = route_symbol("NDX").model_copy(
        update={
            "identity_verified": True,
            "input_symbol": "QMI",
            "canonical_symbol": "QMI",
            "instrument_id": "US_INDEX_ARCHIVE:QMI",
            "provider_symbol": "QMI",
            "us_archive_calendar": schedule,
        }
    )
    step = timedelta(minutes=1)
    bars = tuple(
        Bar(
            start_at=opened + i * step,
            end_at=opened + (i + 1) * step,
            session_date=day,
            available_at=opened + (i + 1) * step,
            observed_at=(cutoff + step if i == 69 else opened + (i + 1) * step),
            open=100,
            high=100,
            low=100,
            close=100,
            volume=None,
            range_source="CLOSE_ONLY",
        )
        for i in range(70)
        if i != 64
    )
    source = MarketDataBundle(
        instrument=instrument,
        timeframe="1m",
        as_of=cutoff,
        bars=bars,
        raw_bars=bars,
        sessions=(day,),
        expected_bar_starts=tuple(opened + i * step for i in range(70)),
        provenance=Provenance(
            provider="publisher-archive",
            feed="publisher-archive:QMI",
            adjustment="none",
            basis_date=day,
            price_coordinate_id="QMI-fixture",
            session_profile=schedule.profile,
            calendar_version=load_calendar(instrument, day, day).version,
            fetched_at=cutoff + step,
            requested_start=day,
            requested_end=day,
            nominal_session_delay_minutes=0,
            frozen_source=True,
        ),
    )
    data = tmp_path / "points.json"
    data.write_text(source.model_dump_json())
    manifest_file = tmp_path / "qmi.json"
    payload = dict(
        version="us-history-v1",
        symbol="QMI",
        asset_id=instrument.instrument_id,
        provider="publisher-archive",
        feed="publisher-archive:QMI",
        series_id="QMI",
        session_profile=schedule.profile,
        adjustment="none",
        source_timeframe="1m",
        clock="RECORDED_RECEIPTS",
        receipt_cutoff=(cutoff + step).isoformat(),
        nominal_delay_minutes=0,
        market_cutoff=cutoff.isoformat(),
        first_session=day.isoformat(),
        last_session=day.isoformat(),
        parts=[
            dict(
                kind="bundle", path=data.name, sha256=hashlib.sha256(data.read_bytes()).hexdigest()
            )
        ],
        calendar_evidence=dict(path=calendar_doc.name, sha256=doc_hash),
    )
    manifest_file.write_text(json.dumps(payload))
    store = SnapshotStore(tmp_path / "cache")
    imported = import_us_history(manifest_file, store, now=cutoff + step)
    assert imported.instrument.asset_type == "INDEX"
    assert doc_hash in imported.provenance.us_history.input_sha256
    assert (
        qualified_archived_index(imported) is None
    )  # Publication points do not invent a session OHLC.
    coarse = import_us_history(manifest_file, store, timeframe="5m", now=cutoff + step)
    assert len(coarse.bars) == 13
    assert all(b.range_source != "OHLC" for b in coarse.raw_bars)
    assert (
        publication_reading(imported, market=opened + 65 * step, receipt=None, default_delay=20)[0]
        == "EXPECTED_PRICE_MISSING"
    )
    assert (
        publication_reading(imported, market=cutoff, receipt=None, default_delay=20)[0]
        == "OUTSIDE_PUBLICATION_WINDOW"
    )
    assert (
        publication_reading(
            imported, market=cutoff + timedelta(days=1), receipt=None, default_delay=20
        )[0]
        == "WINDOW_UNVERIFIED"
    )
    config = tmp_path / "run.yaml"
    config.write_text(
        f"cache:\n  directory: {store.root}\noutput:\n  directory: {tmp_path / 'reports'}\n"
    )
    cli = CliRunner()
    result = cli.invoke(
        app,
        [
            "brief",
            "QMI",
            "--snapshot",
            imported.snapshot_id,
            "--offline",
            "--format",
            "json",
            "--json",
            "--config",
            str(config),
        ],
    )
    assert result.exit_code in {0, 3}, (result.output, result.exception)
    brief = json.loads(result.output)
    assert brief["us_index_desk"]["native"]["series_id"] == "QMI"
    assert brief["us_index_desk"]["native"]["evidence"] == "CLOSE_ONLY"
    assert datetime.fromisoformat(brief["us_index_desk"]["native"]["available_at"]) == cutoff + step
    assert datetime.fromisoformat(brief["us_index_archive_receipt_cutoff"]) == cutoff + step
    assert brief["us_index_desk"]["native"]["observation_id"] == bars[-1].bar_id
    assert brief["index_guidance"] is None if "index_guidance" in brief else True
    changed = dict(payload, series_id="NDX")
    manifest_file.write_text(json.dumps(changed))
    with pytest.raises(DataError, match="NATIVE_REGISTRATION_MISMATCH"):
        import_us_history(manifest_file, store, now=cutoff + step)
    manifest_file.write_text(json.dumps(payload))
    calendar_doc.write_text("Changed calendar")
    with pytest.raises(DataError, match="CHECKSUM_MISMATCH"):
        import_us_history(manifest_file, store, now=cutoff + step)
