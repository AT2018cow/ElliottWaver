import json
from datetime import UTC, date, datetime, timedelta

import pytest
from typer.testing import CliRunner

from elliottwaver.brief import build_brief
from elliottwaver.cli import main
from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data import us_extended
from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_market_evidence import USMarketEvidenceStore, sip_close_print
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    MarketDataBundle,
    NoTradeInterval,
    Provenance,
)
from elliottwaver.visualization.brief_formatter import brief_html, brief_markdown


class HistoricalMinutes:
    def __init__(self):
        self.calls = []
        self.fail_until = {}
        self.repriced = False

    def fetch(self, instrument, start, end, as_of, *, timeframe):
        assert timeframe == "1m"
        self.calls.append((start, end, as_of))
        if self.fail_until.get(end, 0):
            self.fail_until[end] -= 1
            raise SourceError("test provider interrupted after saving a preceding batch")
        instrument = instrument.model_copy(
            update={"instrument_id": "alpaca:spy", "identity_verified": True, "exchange": "ARCA"}
        )
        calendar = load_calendar(instrument, start, end)
        observed = datetime(2026, 12, 21, tzinfo=UTC) + timedelta(seconds=len(self.calls))
        raw = tuple(
            Bar(
                start_at=opened,
                end_at=closed,
                session_date=session.date,
                available_at=closed + timedelta(minutes=15),
                observed_at=observed,
                open=100 + session.date.day,
                high=105 + session.date.day,
                low=99 + session.date.day,
                close=104 + session.date.day,
                volume=2,
            )
            for session in calendar.sessions
            if start <= session.date <= end
            for opened, closed in intraday_windows(session, 1)
            if closed + timedelta(minutes=15) <= as_of
        )
        bars = tuple(
            row.model_copy(
                update={key: getattr(row, key) / 2 for key in ("open", "high", "low", "close")}
            )
            if self.repriced and row.session_date <= date(2026, 12, 10)
            else row
            for row in raw
        )
        return MarketDataBundle(
            instrument=instrument,
            timeframe="1m",
            as_of=as_of,
            bars=bars,
            raw_bars=raw,
            expected_bar_starts=tuple(row.start_at for row in raw),
            sessions=calendar.dates,
            provenance=Provenance(
                provider="alpaca",
                feed="sip",
                adjustment="provider_all",
                price_coordinate_id="test",
                basis_date=raw[-1].session_date,
                requested_start=start,
                requested_end=end,
                session_profile="nyse-arca-23h-v1",
                calendar_version=calendar.version,
                parser_version=EXTENDED_MINUTE_PARSER_VERSION,
                source_timeframe="1m",
                fetched_at=observed,
            ),
        )


def daily_through(day: int, timeframe="1d"):
    return AnalysisRequest(
        symbol="SPY",
        timeframe=timeframe,
        session="exchange-23h",
        as_of=datetime(2026, 12, day, 2, tzinfo=UTC),
        mode="FROZEN_DATA_REPLAY",
    )


def test_empty_tail_is_independent_of_backfill_chunk_boundary(tmp_path, monkeypatch):
    class EmptyTail(HistoricalMinutes):
        def __init__(self, drop_last=False):
            super().__init__()
            self.drop_last = drop_last

        def fetch(self, *args, **kwargs):
            data = super().fetch(*args, **kwargs)
            prices = tuple(b for b in data.bars if b.session_date < date(2026, 12, 11))
            empty = tuple(
                NoTradeInterval(
                    start_at=b.start_at,
                    end_at=b.end_at,
                    session_date=b.session_date,
                    observed_at=b.observed_at,
                    available_at=b.usable_at,
                    receipt_sha256="a" * 64,
                )
                for b in data.bars[len(prices) :]
            )
            return MarketDataBundle.model_validate(
                data.model_copy(
                    update={
                        "bars": prices,
                        "raw_bars": prices,
                        "no_trade_intervals": empty[:-1] if self.drop_last else empty,
                        "expected_bar_starts": data.expected_bar_starts[:-1]
                        if self.drop_last and empty
                        else data.expected_bar_starts,
                        "provenance": data.provenance.model_copy(
                            update={"basis_date": prices[-1].session_date}
                        ),
                    }
                )
            )

    request = daily_through(11, "15m").model_copy(
        update={
            "as_of": datetime(2026, 12, 11, 2, 46, tzinfo=UTC),
        }
    )
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    feed = EmptyTail()
    separate = fetch_bundle(request, settings, provider=feed)
    assert len(separate.bars) == 368
    assert [
        row.start_at.hour * 60 + row.start_at.minute for row in separate.no_trade_intervals
    ] == [120, 135]
    before = len(feed.calls)
    assert fetch_bundle(request, settings, provider=feed) == separate
    assert len(feed.calls) == before
    with monkeypatch.context() as patch:
        patch.setattr(us_extended, "CHUNK_SESSIONS", 5)
        together = fetch_bundle(request, settings, provider=feed)
    # Retain existing per-reducer evidence identities for old archives.
    assert separate.expected_bar_starts == together.expected_bar_starts
    assert separate.no_trade_intervals == together.no_trade_intervals
    for left, right in zip(
        (*separate.bars, *separate.raw_bars), (*together.bars, *together.raw_bars), strict=True
    ):
        assert left.model_dump(exclude={"source_revision"}) == right.model_dump(
            exclude={"source_revision"}
        )
    incomplete = settings.model_copy(
        update={"cache": settings.cache.model_copy(update={"directory": tmp_path / "missing"})}
    )
    with pytest.raises(DataError, match="INCOMPLETE_BAR"):
        fetch_bundle(request, incomplete, provider=EmptyTail(drop_last=True))


def test_backfill_restarts_at_unfinished_chunk_then_reuses_daily_for_weekly(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    feed = HistoricalMinutes()
    feed.fail_until[date(2026, 12, 16)] = 1
    request = daily_through(17)
    with pytest.raises(SourceError, match="interrupted"):
        fetch_bundle(request, settings, provider=feed)
    daily = fetch_bundle(request, settings, provider=feed)
    assert [(first.day, end.day) for first, end, _ in feed.calls] == [(7, 10), (10, 16), (10, 16)]
    assert [bar.session_date.day for bar in daily.bars] == [7, 8, 9, 10, 11, 14, 15, 16]
    assert [bar.volume for bar in daily.bars] == [2760] * 8
    assert daily.raw_bars[4].observed_at > daily.raw_bars[3].observed_at
    assert SnapshotStore(tmp_path).load(daily.snapshot_id) == daily
    assert fetch_bundle(request, settings, provider=feed) == daily

    weekly = fetch_bundle(daily_through(17, "1w"), settings, provider=feed)
    (bar,) = weekly.bars
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (107, 116, 106, 115, 13800)
    assert bar.session_date == date(2026, 12, 11)
    assert len(feed.calls) == 3


def test_adjustment_change_rebuilds_in_a_separate_restartable_generation(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    feed = HistoricalMinutes()
    earlier = fetch_bundle(daily_through(11), settings, provider=feed)
    assert earlier.bars[-1].close == 114
    feed.repriced = True
    # The old generation detects the changed seam before the fresh generation
    # is interrupted on its second chunk.
    acquire = feed.fetch
    attempts = 0

    def interrupt_rebuild(*args, **kwargs):
        nonlocal attempts
        if args[2] == date(2026, 12, 16):
            attempts += 1
            if attempts == 2:
                raise SourceError("test interruption in the replacement generation")
        return acquire(*args, **kwargs)

    feed.fetch = interrupt_rebuild
    with pytest.raises(SourceError, match="replacement generation"):
        fetch_bundle(daily_through(17), settings, provider=feed)
    old = SnapshotStore(tmp_path).load(earlier.snapshot_id)
    assert old == earlier
    earlier_requests = sum(end == date(2026, 12, 10) for _, end, _ in feed.calls)
    result = fetch_bundle(daily_through(17), settings, provider=feed)
    assert sum(end == date(2026, 12, 10) for _, end, _ in feed.calls) == earlier_requests
    assert result.bars[3].close == 57
    assert result.raw_bars[3].close == 114
    assert result.bars[4].close == 115
    assert result.provenance.price_coordinate_id != earlier.provenance.price_coordinate_id


def test_isolated_cached_days_need_a_joining_basis_receipt(tmp_path, monkeypatch):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    monkeypatch.setattr(us_extended, "DEFAULT_INTRADAY_DAYS", 0)
    feed = HistoricalMinutes()
    for day in (7, 8):
        request = daily_through(day + 1, "1m").model_copy(update={"end": date(2026, 12, day)})
        fetched = fetch_bundle(request, settings, provider=feed)
        assert len(fetched.bars) == 1380
    assert [(first.day, end.day) for first, end, _ in feed.calls] == [(7, 7), (8, 8)]
    request = daily_through(9)
    combined = fetch_bundle(request, settings, provider=feed)
    assert [row.close for row in combined.bars] == [111, 112]
    assert [(first.day, end.day) for first, end, _ in feed.calls] == [(7, 7), (8, 8), (7, 8)]
    assert fetch_bundle(request, settings, provider=feed) == combined
    assert len(feed.calls) == 3


def test_each_extended_timeframe_uses_the_frozen_aggregation_through_normal_cli(
    tmp_path, monkeypatch
):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            now = datetime(2026, 12, 21, 6, tzinfo=UTC)
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "datetime", Clock)
    (tmp_path / "config.local.yaml").write_text(
        "data:\n  delayed_access_buffer_minutes: 15\nanalysis:\n  max_analysis_bars: 60\n"
    )
    feed = HistoricalMinutes()
    monkeypatch.setattr(us_extended, "AlpacaProvider", lambda *args, **kwargs: feed)
    cli = CliRunner()
    store = SnapshotStore(Settings().cache.directory)
    # Four phases span 420, 330, 390 and 240 minutes. At 60m only the
    # second and third phases have 30-minute tails. Every raw minute has volume 2.
    expected = {"1m": 6900, "5m": 1380, "15m": 460, "30m": 230, "60m": 120, "1d": 5, "1w": 1}
    for timeframe, bars in expected.items():
        fetched = cli.invoke(
            app,
            [
                "data",
                "fetch",
                "SPY",
                "--session",
                "exchange-23h",
                "--timeframe",
                timeframe,
                "--as-of",
                "2026-12-12T01:20:00Z",
            ],
        )
        assert fetched.exit_code == 0, (timeframe, fetched.output)
        stored = store.load(json.loads(fetched.output)["snapshot_id"])
        assert len(stored.bars) == bars, timeframe
        assert sum(bar.volume for bar in stored.bars) == 13_800
        assert {bar.start_at for bar in stored.bars} == {bar.start_at for bar in stored.raw_bars}
        if timeframe == "60m":
            friday = [row for row in stored.bars if row.session_date == date(2026, 12, 11)]
            assert [
                (row.end_at.hour, row.end_at.minute, row.volume)
                for row in friday
                if row.volume == 60
            ] == [(14, 30, 60), (21, 0, 60)]
        analysis = cli.invoke(
            app,
            [
                "analyze",
                "SPY",
                "--offline",
                "--format",
                "json",
                "--json",
                "--snapshot",
                stored.snapshot_id,
            ],
        )
        if timeframe in {"1d", "1w"}:
            assert analysis.exit_code == 3, (timeframe, analysis.output, analysis.exception)
            assert f"At least 60 completed bars are required, received {bars}" in analysis.output
            continue
        assert analysis.exit_code == 0, (timeframe, analysis.output, analysis.exception)
        report = json.loads(analysis.output)
        assert report["timeframe"] == timeframe
        assert report["instrument"]["us_equity_calendar"] == "nyse-arca-23h-v1"
        assert report["last_bar_end_at"] == "2026-12-12T01:00:00Z"
    assert [(first.day, end.day) for first, end, _ in feed.calls] == [(7, 10), (10, 11)]


def test_short_provider_response_preserves_first_receipts_without_issuing_target(tmp_path):
    class LateTail(HistoricalMinutes):
        def fetch_extended_minutes(
            self, instrument, start, end, as_of, *, prior_empty, require_terminal
        ):
            assert not prior_empty
            assert not require_terminal
            late = not self.calls
            source = self.fetch(
                instrument,
                start,
                end,
                as_of - timedelta(minutes=1) if late else as_of,
                timeframe="1m",
            )
            return source.model_copy(update={"as_of": as_of})

    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    feed = LateTail()
    request = daily_through(7, "1m").model_copy(
        update={"as_of": datetime(2026, 12, 7, 2, 20, tzinfo=UTC)}
    )
    with pytest.raises(DataError, match="STALE_INTRADAY"):
        fetch_bundle(request, settings, provider=feed)
    assert not (tmp_path / "snapshots").exists()
    complete = fetch_bundle(request, settings, provider=feed)
    assert len(complete.bars) == 5
    assert complete.bars[3].observed_at == datetime(2026, 12, 21, 0, 0, 1, tzinfo=UTC)
    assert complete.bars[4].observed_at == datetime(2026, 12, 21, 0, 0, 2, tzinfo=UTC)
    assert len(feed.calls) == 2


def test_captured_close_reaches_normal_brief_without_replacing_full_session_price(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    feed = HistoricalMinutes()
    request = daily_through(8, "15m")
    before = fetch_bundle(request, settings, provider=feed)
    core = datetime(2026, 12, 7, 21, tzinfo=UTC)
    record = sip_close_print(
        before.instrument,
        core.date(),
        core,
        {"x": "P", "z": "B", "c": ["M"], "t": core.isoformat(), "i": 15, "p": 108},
        core + timedelta(minutes=17),
    )
    assert record is not None
    assert USMarketEvidenceStore(tmp_path).save_closes((record,)) == 1
    after = fetch_bundle(request, settings, provider=feed)
    assert len(feed.calls) == 1
    assert before.snapshot_id != after.snapshot_id
    assert before.raw_bars == after.raw_bars
    assert SnapshotStore(tmp_path).load(before.snapshot_id).us_official_closes == ()
    assert SnapshotStore(tmp_path).load(after.snapshot_id).us_official_closes == (record,)
    brief = build_brief(request, after, settings).brief
    assert brief.latest_price == 111
    assert brief.us_core_close.evidence == record
    for rendered in (brief_markdown(brief), brief_html(brief)):
        assert "正式收盘（原始价） 108" in rendered
        assert "分析价格 111" in rendered
    early = request.model_copy(update={"as_of": core + timedelta(minutes=16)})
    old_brief = build_brief(early, after, settings).brief
    assert old_brief.us_core_close.state == "UNVERIFIED"
