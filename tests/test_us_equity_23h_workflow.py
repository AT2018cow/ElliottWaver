import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from elliottwaver.cli import main
from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data import us_extended
from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import expected_starts
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.events import EventSpec
from elliottwaver.evaluation.outcomes import evaluate_outlook_event, intraday_outlook_window
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import (
    AnalysisRequest,
    Bar,
    MarketDataBundle,
    NoTradeInterval,
    Provenance,
)
from elliottwaver.schemas.outlook import OutlookCase, OutlookCondition, OutlookPeriod
from elliottwaver.schemas.wave import LevelCondition
from elliottwaver.service import prepare_bundle
from elliottwaver.settlement import SettlementStore
from elliottwaver.visualization.brief_text import us_scoped_phase_text


def utc(hour, minute):
    return datetime(2026, 12, 7, hour, minute, tzinfo=UTC)


class NightMinuteFeed:
    def __init__(self):
        self.calls = []

    def fetch(self, instrument, start, end, as_of, *, timeframe):
        assert timeframe == "1m"
        self.calls.append((start, end, as_of))
        instrument = instrument.model_copy(
            update={"instrument_id": "alpaca:spy", "identity_verified": True}
        )
        calendar = load_calendar(instrument, start, end)
        window = expected_starts(
            calendar, instrument, as_of, timeframe, buffer_minutes=15, through=end, since=start
        )
        received = utc(5, len(self.calls))
        bars = tuple(
            Bar(
                start_at=stamp,
                end_at=stamp + timedelta(minutes=1),
                session_date=end,
                available_at=stamp + timedelta(minutes=16),
                observed_at=received,
                open=price,
                high=price + 1,
                low=price - 1,
                close=price,
                volume=10,
            )
            for n, stamp in enumerate(window)
            for price in [100 + abs(10 - n % 20)]
        )
        return MarketDataBundle(
            instrument=instrument,
            timeframe=timeframe,
            as_of=as_of,
            bars=bars,
            raw_bars=tuple(
                bar.model_copy(update={"observed_at": received - timedelta(seconds=1)})
                for bar in bars
            ),
            sessions=calendar.dates,
            expected_bar_starts=window,
            provenance=Provenance(
                provider="alpaca",
                feed="sip",
                adjustment="provider_all",
                price_coordinate_id="test",
                basis_date=end,
                session_profile="nyse-arca-23h-v1",
                calendar_version=calendar.version,
                parser_version=EXTENDED_MINUTE_PARSER_VERSION,
                source_timeframe="1m",
                aggregation="none",
                fetched_at=received,
                requested_start=start,
                requested_end=end,
            ),
        )


class SparseNightFeed(NightMinuteFeed):
    def __init__(self, empty, unverified=()):
        super().__init__()
        self.empty = set(empty)
        self.unverified = set(unverified)

    def fetch(self, *args, **kwargs):
        full = super().fetch(*args, **kwargs)
        dropped = self.empty | self.unverified
        return MarketDataBundle.model_validate(
            full.model_copy(
                update={
                    "bars": tuple(b for i, b in enumerate(full.bars) if i not in dropped),
                    "raw_bars": tuple(b for i, b in enumerate(full.raw_bars) if i not in dropped),
                    "no_trade_intervals": tuple(
                        NoTradeInterval(
                            start_at=b.start_at,
                            end_at=b.end_at,
                            session_date=b.session_date,
                            available_at=b.usable_at,
                            observed_at=utc(5, 3),
                            receipt_sha256="a" * 64,
                        )
                        for i, b in enumerate(full.bars)
                        if i in self.empty
                    ),
                }
            )
        )


def test_empty_minutes_cover_a_range_without_creating_a_price(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    request = AnalysisRequest(
        symbol="SPY",
        session="exchange-23h",
        timeframe="15m",
        as_of=utc(2, 46),
        mode="FROZEN_DATA_REPLAY",
    )
    feed = SparseNightFeed({2, *range(15, 30)})
    source = fetch_bundle(request, settings, provider=feed)
    (bar,) = source.bars
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (110, 111, 99, 104, 140)
    assert bar.observed_at == utc(5, 3)
    (proof,) = source.no_trade_intervals
    assert (proof.start_at, proof.end_at) == (utc(2, 15), utc(2, 30))
    assert source.expected_bar_starts == (utc(2, 0), utc(2, 15))
    assert not missing_intervals(source)
    assert fetch_bundle(request, settings, provider=feed) == source
    assert len(feed.calls) == 1
    assert SnapshotStore(tmp_path).load(source.snapshot_id) == source
    assert prepare_bundle(request, source).no_trade_intervals == (proof,)


def test_no_trade_receipt_proves_a_wick_window_only_when_received(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    request = AnalysisRequest(
        symbol="SPY", session="exchange-23h", timeframe="1m", as_of=utc(2, 18)
    )
    source = fetch_bundle(request, settings, provider=SparseNightFeed({1}))
    day = source.bars[0].session_date
    periods = tuple(
        OutlookPeriod(
            start_at=utc(2, minute), end_at=utc(2, minute + 1), sessions=(day,), end_session=day
        )
        for minute in (1, 2)
    )
    spec = EventSpec(
        "ADVANCE_FIRST_1M_TEST", "1m", 2, "BARS", "CARD", "advance_first", "CONFIRMED_FIRST", "YES"
    )
    levels = tuple(
        OutlookCondition(
            role=role,
            condition=LevelCondition(
                kind=kind,
                side=side,
                op=op,
                price=price,
                active_from=utc(2, 1),
                reason="test",
                coordinate_id=source.provenance.price_coordinate_id,
            ),
        )
        for role, kind, side, op, price in (
            ("ADVANCE", "CONFIRMATION", "HIGH", ">=", 109),
            ("INVALIDATION", "INVALIDATION", "LOW", "<=", 80),
        )
    )
    case = OutlookCase(
        scenario_id="scenario",
        structure_key="structure",
        slot="PRIMARY",
        condition_audit_version="typed-v1",
        conditions=levels,
    )
    before = intraday_outlook_window(
        source, day, periods, 2, outcome_as_of=utc(5, 2), require_actual_receipt=True
    )
    assert evaluate_outlook_event(spec, case, before).status == "INCOMPLETE_DATA"
    after = intraday_outlook_window(
        source, day, periods, 2, outcome_as_of=utc(5, 4), require_actual_receipt=True
    )
    advanced = evaluate_outlook_event(spec, case, after)
    assert advanced.status == "CONFIRMED_FIRST"
    assert advanced.condition_audit.no_trade_receipts == ("a" * 64, None)
    assert advanced.condition_audit.first_touches[0].observable_at == utc(5, 3)
    close = levels[0].model_copy(
        update={"condition": levels[0].condition.model_copy(update={"side": "CLOSE"})}
    )
    close_case = case.model_copy(update={"conditions": (close, levels[1])})
    result = evaluate_outlook_event(spec, close_case, after)
    assert result.status == "INCOMPLETE_DATA"
    assert result.evidence[0] == "NO_TRADE_CLOSE_UNAVAILABLE"


def test_extended_fetch_uses_trade_date_cache_and_actual_first_receipts(tmp_path):
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    feed = NightMinuteFeed()
    request = AnalysisRequest(
        symbol="SPY", session="exchange-23h", timeframe="15m", as_of=utc(2, 32)
    )
    first = fetch_bundle(request, settings, provider=feed)
    assert first.bars[0].start_at == utc(2, 0)
    assert first.bars[-1].end_at == utc(2, 15)
    assert first.bars[-1].session_date.isoformat() == "2026-12-07"
    assert first.as_of == utc(2, 32)
    assert feed.calls[-1][2] == utc(2, 30)
    assert fetch_bundle(request, settings, provider=feed) == first
    assert len(feed.calls) == 1
    extended = fetch_bundle(
        request.model_copy(update={"as_of": utc(2, 46)}), settings, provider=feed
    )
    assert [bar.end_at for bar in extended.bars] == [utc(2, 15), utc(2, 30)]
    assert [bar.observed_at for bar in extended.bars] == [utc(5, 1), utc(5, 2)]
    assert feed.calls[-1][2] == utc(2, 45)
    assert SnapshotStore(tmp_path).load(extended.snapshot_id) == extended

    frozen = request.model_copy(update={"session": "regular", "as_of": extended.as_of})
    with pytest.raises(InputError, match="SNAPSHOT_SESSION_MISMATCH"):
        prepare_bundle(frozen, extended)
    with pytest.raises(InputError, match="US_23H_FEED_UNAVAILABLE"):
        fetch_bundle(request.model_copy(update={"feed": "iex"}), settings, provider=feed)


def test_credential_rotation_does_not_borrow_other_accounts_first_receipts(tmp_path):
    class ScopedFeed(NightMinuteFeed):
        def __init__(self, binding):
            super().__init__()
            self.account_binding = binding

        def fetch(self, *args, **kwargs):
            bundle = super().fetch(*args, **kwargs)
            return bundle.model_copy(
                update={
                    "provenance": bundle.provenance.model_copy(
                        update={"alpaca_account_binding": self.account_binding}
                    )
                }
            )

    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    request = AnalysisRequest(
        symbol="SPY", session="exchange-23h", timeframe="15m", as_of=utc(2, 32)
    )
    feed_a, feed_b = ScopedFeed("a" * 64), ScopedFeed("b" * 64)
    first = fetch_bundle(request, settings, provider=feed_a)
    second = fetch_bundle(request, settings, provider=feed_b)
    assert len(feed_a.calls) == len(feed_b.calls) == 1
    assert first.provenance.alpaca_account_binding != second.provenance.alpaca_account_binding
    assert (
        first.provenance.provider_adjustment_generation
        != second.provenance.provider_adjustment_generation
    )
    assert fetch_bundle(request, settings, provider=feed_a) == first
    assert len(feed_a.calls) == 1


def test_normal_cli_fetch_analyze_and_replay_use_frozen_session(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            observed = utc(5, 10)
            return observed.astimezone(tz) if tz is not None else observed.replace(tzinfo=None)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "datetime", Clock)
    feed = NightMinuteFeed()
    monkeypatch.setattr(us_extended, "AlpacaProvider", lambda *args, **kwargs: feed)
    (tmp_path / "config.local.yaml").write_text("data:\n  delayed_access_buffer_minutes: 15\n")
    cli = CliRunner()
    got = cli.invoke(
        app,
        [
            "data",
            "fetch",
            "SPY",
            "--session",
            "exchange-23h",
            "--timeframe",
            "1m",
            "--as-of",
            "2026-12-07T03:20:00Z",
        ],
    )
    assert got.exit_code == 0, got.output
    data = json.loads(got.output)
    assert data["bars"] == 65
    assert data["session_profile"] == "nyse-arca-23h-v1"
    identity = data["snapshot_id"]
    args = ["analyze", "SPY", "--snapshot", identity, "--offline", "--json", "--format", "json"]
    result = cli.invoke(app, args)
    assert result.exit_code == 0, result.output
    analysis = json.loads(result.output)
    assert analysis["instrument"]["us_equity_calendar"] == "nyse-arca-23h-v1"
    assert analysis["last_bar_end_at"] == "2026-12-07T03:05:00Z"
    conflict = cli.invoke(app, [*args, "--session", "regular"])
    assert conflict.exit_code == 2
    assert "SNAPSHOT_SESSION_MISMATCH" in conflict.output
    wrong_date = cli.invoke(app, [*args, "--as-of", "2026-12-07"])
    assert wrong_date.exit_code == 2
    assert "requested session is not complete yet" in wrong_date.output
    replayed = cli.invoke(app, ["replay", identity, "--step", "5", "--output", "night.jsonl"])
    assert replayed.exit_code == 0, replayed.output
    assert json.loads(replayed.output)["reports"] == 2
    assert len(feed.calls) == 1

    store = SnapshotStore(Settings().cache.directory)
    regular = demo_bundle("SPY", timeframe="1m")
    regular = regular.model_copy(
        update={
            "provenance": regular.provenance.model_copy(
                update={"feed": "sip", "adjustment": "provider_all"}
            )
        }
    )
    regular_id = store.save(regular)
    summary = cli.invoke(
        app, ["analyze", "SPY", "--offline", "--format", "json", "--json", "--snapshot", regular_id]
    )
    assert summary.exit_code == 0, summary.output
    pointers = sorted((tmp_path / "reports" / "SPY").rglob("latest_1m_*_sip*.json"))
    assert len(pointers) == 2
    assert sum("nyse-arca-23h-v1" in pointer.name for pointer in pointers) == 1
    base = ["brief", "SPY", "--offline", "--json", "--format", "json", "--snapshot"]
    for snapshot in (regular_id, identity):
        published = cli.invoke(app, [*base, snapshot])
        assert published.exit_code == 0, published.output
    for scope, expected in (("regular", None), ("exchange-23h", "nyse-arca-23h-v1")):
        outcome = cli.invoke(app, ["history", "SPY", "--session", scope, "--json"])
        assert outcome.exit_code == 0, outcome.output
        records = json.loads(outcome.output)
        assert len(records) == 1
        assert records[0].get("us_equity_calendar") == expected
    history = HistoryStore(Settings().cache.directory)
    extended_row = history.query("SPY", session="exchange-23h")[0]
    brief = history.load(extended_row)
    assert history.previous(brief) is None
    retry = cli.invoke(
        app,
        [
            "brief",
            "SPY",
            "--offline",
            "--json",
            "--details",
            "--format",
            "md",
            "--snapshot",
            identity,
        ],
    )
    assert retry.exit_code == 0, retry.output
    assert json.loads(retry.output)["brief_digest"] == brief.brief_digest
    assert [row["brief_digest"] for row in history.query("SPY", session="exchange-23h")] == [
        brief.brief_digest
    ]
    reports = tuple((tmp_path / "reports" / "SPY" / "archive" / "brief").glob("*/report.md"))
    assert len(reports) == 1
    assert not (reports[0].parent / "issuance.json").exists()
    assert "决策时点 夜盘 · 信号栏 夜盘" in reports[0].read_text()
    assert (
        us_scoped_phase_text(brief.model_copy(update={"as_of": utc(9, 21)}))
        == "交易阶段 · 决策时点 盘前 · 信号栏 夜盘"
    )
    anchor = store.load(identity).raw_bars[1].start_at.isoformat()
    changed = cli.invoke(app, [*base, identity, "--anchor", anchor])
    assert changed.exit_code == 0, changed.output
    changed_data = json.loads(changed.output)
    assert changed_data["brief_digest"] != brief.brief_digest
    assert changed_data["previous"]["previous_digest"] == brief.brief_digest
    assert len(history.query("SPY", session="exchange-23h")) == 2
    with pytest.raises(DataError, match="SETTLEMENT_SOURCE_MISMATCH"):
        SettlementStore(Settings().cache.directory).settle_brief(
            brief, Path(extended_row["report_path"]), regular
        )


def test_regular_archive_cannot_be_relabelled_as_extended(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = demo_bundle("SPY", timeframe="15m")
    identity = SnapshotStore(Settings().cache.directory).save(source)
    cli = CliRunner()
    result = cli.invoke(
        app, ["analyze", "SPY", "--snapshot", identity, "--offline", "--session", "exchange-23h"]
    )
    assert result.exit_code == 2
    assert "SNAPSHOT_SESSION_MISMATCH" in result.output
