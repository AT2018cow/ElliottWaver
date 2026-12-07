from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

import pytest

from elliottwaver.brief import build_brief
from elliottwaver.cli.daily import intraday_availability
from elliottwaver.config import Settings
from elliottwaver.data.calendar import NEW_YORK, load_calendar, parse_as_of
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly, intraday_windows, resample_bundle
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.errors import DataError, InputError
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle
from elliottwaver.settlement import SettlementStore
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.report_index import write_report_index

MONDAY = date(2026, 11, 30)
FRIDAY = date(2026, 12, 4)


def moment(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), NEW_YORK)


@pytest.fixture
def config(tmp_path):
    return Settings(
        data={"us_index_feed": "yahoo-index", "delayed_access_buffer_minutes": 20},
        cache={"directory": tmp_path},
    )


def scoped(settings):
    return with_us_session(route_symbol("VIX"), settings.data, "native")


def source_rows(*, missing=(), correction=False, end=FRIDAY, first=MONDAY):
    rows = {}
    for i in range((end - first).days + 1):
        day = first + timedelta(days=i)
        if day.weekday() >= 5:
            continue
        for begin, finish in (((3, 15), (9, 25)), ((9, 31), (16, 15))):
            opened, closed = moment(day, *begin), moment(day, *finish)
            for j in range((closed - opened) // timedelta(minutes=1)):
                at = opened + timedelta(minutes=j)
                rows[at] = (20, 22, 18, 21) if at not in missing else (None,) * 4
            rows[closed] = (900, 999, 800, 901)
        rows[moment(day, 9, 30)] = (None,) * 4
    if correction:
        rows[moment(first, 3, 15)] = (20, 24, 18, 21)
    ordered = sorted(rows)
    payload = {
        "timestamp": [int(at.timestamp()) for at in ordered],
        "indicators": {
            "quote": [
                {
                    name: [rows[at][i] for at in ordered]
                    for i, name in enumerate(("open", "high", "low", "close"))
                }
            ]
        },
    }
    return SimpleNamespace(native_vix_chart=lambda instrument: payload)


def request(frame, as_of=None, *, mode="FROZEN_DATA_REPLAY", allow_stale=False):
    return AnalysisRequest(
        symbol="VIX",
        session="native",
        as_of=as_of or moment(FRIDAY, 17),
        timeframe=frame,
        mode=mode,
        allow_stale=allow_stale,
    )


def test_spot_calendar_uses_dissemination_not_option_grid(config):
    instrument = scoped(config)
    calendar = load_calendar(instrument, MONDAY, FRIDAY)
    row = calendar.session(FRIDAY)
    assert row.trading_segments == (
        (moment(FRIDAY, 3, 15), moment(FRIDAY, 9, 25)),
        (moment(FRIDAY, 9, 31), moment(FRIDAY, 16, 15)),
    )
    assert len(tuple(intraday_windows(row, 1))) == 370 + 404
    assert calendar.session_at(moment(FRIDAY, 9, 30)) is None
    assert len(tuple(intraday_windows(row, 15))) == 25 + 27
    assert intraday_availability(instrument, moment(FRIDAY, 0, 20), 20) == "CLOSED"
    assert intraday_availability(instrument, moment(FRIDAY, 3, 35), 20) == "AWAITING_BAR"
    assert intraday_availability(instrument, moment(FRIDAY, 3, 50), 20) == "AVAILABLE"
    assert intraday_availability(instrument, moment(FRIDAY, 9, 30), 20) == "CLOSED"
    assert parse_as_of(str(FRIDAY), instrument, moment(FRIDAY, 17)) == moment(FRIDAY, 16, 35)
    unknown = date(2026, 12, 24)
    assert unknown in load_calendar(instrument, unknown, unknown).dates
    with pytest.raises(DataError, match="NATIVE_INDEX_WINDOW_UNVERIFIED"):
        intraday_availability(instrument, moment(unknown, 11), 20)
    summer = load_calendar(instrument, date(2026, 3, 6), date(2026, 3, 9))
    assert summer.session(date(2026, 3, 6)).open_at.hour == 8
    assert summer.session(date(2026, 3, 9)).open_at.hour == 7


def test_vix_minutes_aggregate_without_fabricating_a_boundary_range(config):
    bundle = fetch_bundle(request("1m"), config, provider=source_rows())
    assert bundle.instrument.us_native_index_calendar == "cboe-vix-spot-v6"
    assert bundle.bars == bundle.raw_bars
    assert len(bundle.bars) == 5 * 774 and not missing_intervals(bundle)
    assert all(bar.volume is None for bar in bundle.bars)
    assert len(bundle.native_index_boundary_points) == 10
    assert bundle.native_index_boundary_points[0].price == 901
    assert {p.source_at for p in bundle.native_index_boundary_points}.isdisjoint(
        {b.start_at for b in bundle.bars}
    )
    for frame, expected in (("5m", 155), ("15m", 52), ("30m", 27), ("60m", 14)):
        derived = resample_bundle(bundle, frame, buffer_minutes=20)
        assert len(derived.bars) == 5 * expected
        assert all(bar.high == 22 and bar.low == 18 and bar.close == 21 for bar in derived.bars)
        assert any(bar.start_at == moment(FRIDAY, 9, 31) for bar in derived.bars)
    daily = resample_bundle(bundle, "1d", buffer_minutes=20)
    assert len(daily.bars) == 5 and len(as_weekly(daily).bars) == 1
    final = daily.bars[-1]
    assert (final.open, final.high, final.low, final.close) == (20, 22, 18, 21)
    assert (final.start_at, final.end_at, final.available_at) == (
        moment(FRIDAY, 3, 15),
        moment(FRIDAY, 16, 15),
        moment(FRIDAY, 16, 35),
    )
    assert SnapshotStore(config.cache.directory).load(bundle.snapshot_id) == bundle
    with pytest.raises(InputError, match="SNAPSHOT_SESSION_MISMATCH"):
        prepare_bundle(request("1m").model_copy(update={"session": "regular"}), bundle)


def test_vix_real_grid_gap_does_not_form_a_full_day_or_week(config):
    missing = moment(MONDAY + timedelta(days=1), 9, 31)
    provider = source_rows(missing=(missing,))
    minute = fetch_bundle(request("1m"), config, provider=provider)
    assert missing in missing_intervals(minute)
    fifteen = resample_bundle(minute, "15m", buffer_minutes=20)
    assert missing in missing_intervals(fifteen)
    daily = resample_bundle(minute, "1d", buffer_minutes=20)
    assert len(daily.bars) == 4
    with pytest.raises(DataError, match="No complete weeks"):
        as_weekly(daily)
    with pytest.raises(DataError, match="STALE_DATA"):
        fetch_bundle(request("1m"), config, provider=source_rows(missing=(moment(FRIDAY, 16, 14),)))


def test_vix_live_unchanged_receipts_stay_fixed_but_revisions_do_not(config, monkeypatch):
    now = moment(FRIDAY, 17).astimezone(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr("elliottwaver.data.us_native_index.datetime", Clock)
    first_req = request("1m", now, mode="LIVE")
    first = fetch_bundle(first_req, config, provider=source_rows())
    observed = first.bars[0].observed_at
    now += timedelta(minutes=1)
    revised = fetch_bundle(
        request("1m", now, mode="LIVE"), config, provider=source_rows(correction=True)
    )
    assert revised.bars[0].observed_at == now
    assert revised.bars[1].observed_at == observed
    assert revised.native_index_boundary_points[0].observed_at == observed
    offline = prepare_bundle(first_req.model_copy(update={"session": "native"}), first)
    assert offline.bars[0].high == 22
    causal = prepare_bundle(first_req.model_copy(update={"evidence_as_of": observed}), revised)
    assert causal.bars[0].start_at > first.bars[0].start_at


def test_same_vix_symbol_and_feed_still_keep_native_history_and_settlement_separate(
    config, tmp_path
):
    req = request("60m")
    native = fetch_bundle(req, config, provider=source_rows())
    regular = demo_bundle("VIX", timeframe="60m")
    regular = regular.model_copy(
        update={
            "provenance": regular.provenance.model_copy(
                update={"feed": "yahoo-index", "adjustment": "none"}
            )
        }
    )
    history = HistoryStore(config.cache.directory)
    root = tmp_path / "reports"
    archives = []
    for source, mode in ((native, "native"), (regular, "regular")):
        run = build_brief(
            req.model_copy(update={"session": mode, "as_of": source.as_of}),
            source,
            config,
            include_weekly=False,
            check_windows=False,
        )
        saved = publish_brief(run, root, formats=())
        history.register(run.brief, saved)
        reread, result = read_brief_report(saved)
        assert reread.us_native_index_calendar == result.instrument.us_native_index_calendar
        archives.append((reread, saved))
    assert [r["brief_digest"] for r in history.query("VIX", session="native")] == [
        archives[0][0].brief_digest
    ]
    assert [r["brief_digest"] for r in history.query("VIX", session="regular")] == [
        archives[1][0].brief_digest
    ]
    assert "原生 VIX 发布时段" in write_report_index(root / "VIX").read_text()
    settlement = SettlementStore(config.cache.directory)
    with pytest.raises(DataError, match="SETTLEMENT_SOURCE_MISMATCH"):
        settlement.settle_brief(*archives[0], regular)
    with pytest.raises(DataError, match="SETTLEMENT_SOURCE_MISMATCH"):
        settlement.settle_brief(*archives[1], native)


def test_native_receipts_outlive_vendor_window_and_withdrawals_are_versioned(config, monkeypatch):
    now = moment(FRIDAY, 17).astimezone(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr("elliottwaver.data.us_native_index.datetime", Clock)
    first = fetch_bundle(request("1d", now, mode="LIVE"), config, provider=source_rows())
    first_receipt = now
    mon2, fri2 = MONDAY + timedelta(days=7), FRIDAY + timedelta(days=7)
    now = moment(fri2, 17).astimezone(UTC)
    newest_only = source_rows(first=mon2, end=fri2)
    two_weeks = fetch_bundle(request("1w", now, mode="LIVE"), config, provider=newest_only)
    assert len(two_weeks.bars) == 2 and len(two_weeks.daily_context) == 10
    assert two_weeks.bars[0].observed_at == first_receipt
    withdrawn = moment(FRIDAY, 10, 0)
    now += timedelta(minutes=1)
    incoming = source_rows(first=FRIDAY, end=FRIDAY, missing=(withdrawn,))
    frozen = fetch_bundle(request("1w", now), config, provider=incoming)
    assert frozen.provenance.frozen_source and len(frozen.bars) == 1
    again = fetch_bundle(request("1w", now, mode="LIVE"), config, provider=newest_only)
    assert len(again.bars) == 2  # A retrospective fetch never edits the live ledger.
    revised = fetch_bundle(request("1w", now, mode="LIVE"), config, provider=incoming)
    assert [bar.session_date for bar in revised.bars] == [fri2]
    assert FRIDAY not in {bar.session_date for bar in revised.daily_context}
    assert SnapshotStore(config.cache.directory).load(first.snapshot_id) == first

    # A market cutoff and a receipt cutoff are independent. Before the
    # withdrawal was observed, the old complete day remains the witness.
    prior = request("1w", now, mode="LIVE").model_copy(
        update={"evidence_as_of": now - timedelta(minutes=1)}
    )
    old_view = fetch_bundle(prior, config, provider=newest_only)
    assert old_view.bars == two_weeks.bars
    now += timedelta(minutes=1)
    restored = fetch_bundle(
        request("1w", now, mode="LIVE"), config, provider=source_rows(first=FRIDAY, end=FRIDAY)
    )
    assert len(restored.bars) == 2 and restored.bars[0].observed_at == now
