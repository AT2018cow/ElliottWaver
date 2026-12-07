import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from hashlib import sha256
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from elliottwaver.config import Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.data.us_shadow_quotes import decode_sip_latest_quote
from elliottwaver.errors import DataError, InputError, SourceError
from elliottwaver.evaluation.us_shadow import prepare_shadow_tape, replay_shadow_execution
from elliottwaver.schemas.index_execution import (
    ExecutionPolicy,
    ExecutionSignal,
    FeeSchedule,
    ToolAction,
    ToolQuote,
    USShadowArchive,
    USShadowClock,
    USShadowMapping,
    USShadowObservation,
)
from elliottwaver.schemas.market import USHaltInterval, USHaltUpdate

ET = ZoneInfo("America/New_York")


def dt(day, hour, minute=0, second=0):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=ET)


def mapping(**changes):
    values = dict(
        relationship="SELF",
        signal_symbol="SPY",
        signal_instrument_id="alpaca:spy",
        signal_profile="nyse-arca-23h-v1",
        signal_feed="sip",
        signal_adjustment="provider_all",
        tool_symbol="SPY",
        tool_instrument_id="alpaca:spy",
        tool_profile="nyse-arca-23h-v1",
        tool_feed="sip",
    )
    return USShadowMapping(**(values | changes))


def quote(key, opened, seconds=0, phase="OVERNIGHT", day=7, size=100, **changes):
    values = dict(
        observation_id=key,
        response_sha256="b" * 64,
        source_at=opened,
        observed_at=opened + timedelta(seconds=seconds),
        session=date(2026, 12, day),
        phase=phase,
        bid="100.10",
        ask="100.14",
        bid_size=size,
        ask_size=size,
        bid_venue="U",
        ask_venue="V",
    )
    return USShadowObservation(**(values | changes))


def archive(day, opened, closed, *, book=(), bars=(), end_day=None, **changes):
    tool = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h")
    calendar = load_calendar(tool, day, end_day or day)
    values = dict(
        mapping=mapping(),
        evidence="SYNTHETIC",
        capture_started_at=opened,
        cutoff=closed,
        calendar_version=calendar.version,
        bar_timeframe="15m",
        book_observations=book,
        price_bars=bars,
    )
    return USShadowArchive(**(values | changes))


def test_quote_tape_counts_actual_observation_and_rejects_ineligible_openings():
    rows = (
        quote("first", dt(6, 21), 1),
        quote("repeat", dt(6, 21), 2),
        quote("empty", dt(6, 21, 0, 3), size=0),
        quote("stale", dt(6, 21, 1), 3),
        quote("after", dt(7, 3, 59, 58), 2),
        quote("disabled", dt(7, 4, 0, 1), phase="PRE_MARKET"),
    )
    day = date(2026, 12, 7)
    source = archive(day, dt(6, 21), dt(7, 21), book=rows)
    tape = prepare_shadow_tape(
        source, USShadowClock(allowed_phases=("OVERNIGHT",), max_quote_age_seconds=2), day, day
    )
    assert tape.session_opens == ((day, dt(6, 21)),)
    assert tape.nav_slots == ((day, dt(7, 20)),)
    assert [(item.observation.observation_id, item.status) for item in tape.points] == [
        ("first", "OBSERVABLE_BOOK"),
        ("repeat", "DUPLICATE_BOOK"),
        ("empty", "ZERO_SIZE"),
        ("stale", "STALE_BOOK"),
        ("after", "RECEIVED_AFTER_PHASE"),
        ("disabled", "PHASE_DISABLED"),
    ]


def test_reference_and_self_execution_subjects_cannot_be_confused():
    assert mapping().relationship == "SELF"
    index = dict(
        relationship="INDEX_TO_ETF",
        signal_symbol="SPX",
        signal_instrument_id="us-index:spx",
        signal_profile="regular",
        signal_feed="yahoo-index",
        signal_adjustment="none",
    )
    assert mapping(**index).tool_symbol == "SPY"
    with pytest.raises(ValidationError, match="registered separate"):
        mapping(**index, tool_symbol="QQQ")
    with pytest.raises(ValidationError, match="same US equity"):
        mapping(signal_instrument_id="different-asset")


def test_early_close_mark_and_bar_evidence_are_independent_of_book_quotes():
    day = date(2026, 12, 24)
    row = ToolQuote(
        quote_id="range",
        session=day,
        start_at=dt(24, 16, 45),
        end_at=dt(24, 17),
        observed_at=dt(24, 17, 10),
        open="101",
        high="104",
        low="100",
        close="103",
    )
    source = archive(day, dt(23, 21), dt(24, 20), bars=(row,))
    clock = USShadowClock(
        allowed_phases=("POST_MARKET",), nav_mark="POST_MARKET", max_quote_age_seconds=2
    )
    assert prepare_shadow_tape(source, clock, day, day).nav_slots == ((day, dt(24, 17)),)
    assert not prepare_shadow_tape(source, clock, day, day).points
    with pytest.raises(ValidationError, match="cannot supply order-book evidence"):
        archive(
            day, dt(23, 21), dt(24, 20), bars=(row.model_copy(update={"bid": "101", "ask": "102"}),)
        )
    bad = row.model_copy(update={"start_at": dt(24, 16, 46)})
    with pytest.raises(InputError, match="full calendar interval"):
        prepare_shadow_tape(archive(day, dt(23, 21), dt(24, 20), bars=(bad,)), clock, day, day)


def test_maintenance_and_previous_natural_date_cannot_prove_execution():
    day = date(2026, 12, 7)
    clock = USShadowClock(allowed_phases=("OVERNIGHT",), max_quote_age_seconds=2)
    for row in (
        quote("maintenance", dt(7, 20, 5), phase="POST_MARKET"),
        quote("wrong-day", dt(6, 21), day=6),
    ):
        source = archive(day, dt(6, 21), dt(7, 21), book=(row,))
        with pytest.raises(InputError, match="invalid phase or trading day"):
            prepare_shadow_tape(source, clock, day, day)


def range_bar(key, day, ends, *, close=105, high=None, low=None, later=None):
    return ToolQuote(
        quote_id=key,
        session=date(2026, 12, day),
        start_at=ends - timedelta(minutes=15),
        end_at=ends,
        observed_at=later or ends,
        open=close,
        high=high or close,
        low=low or close,
        close=close,
    )


def trigger(key, at, **overrides):
    values = dict(
        key=key,
        origin_digest=f"report:{key}",
        evidence_id=f"bar:{key}",
        horizon="SHORT",
        available_at=at,
        due_at=dt(10, 20),
    )
    return ExecutionSignal(**(values | overrides))


CLOCK = USShadowClock(
    allowed_phases=("OVERNIGHT", "PRE_MARKET", "REGULAR", "POST_MARKET"), max_quote_age_seconds=4
)
POLICY = ExecutionPolicy(
    capital=1000,
    quantity=4,
    risk_budget=800,
    max_entry_price=150,
    stop_pct="0.1",
    target_pct="0.2",
    max_open_participation=1,
)
RULE = FeeSchedule(
    version="US-fixture", effective_from=date(2026, 1, 1), tick="0.01", lot=1, sell_lag_sessions=0
)


def shadow(source, *signals, day=7, through=7, policy=POLICY, clock=CLOCK, **settings):
    return replay_shadow_execution(
        source,
        clock,
        date(2026, 12, day),
        date(2026, 12, through),
        (RULE,),
        policy,
        signals,
        **settings,
    )


def fills(book):
    return [row for row in book["fills_and_actions"] if row["side"] in {"BUY", "SELL"}]


def test_shadow_uses_ask_then_bid_and_preserves_independent_size_on_the_same_point():
    points = (
        quote("buy-night", dt(6, 21, 1), 2, size=4),
        quote(
            "sell-and-buy",
            dt(7, 4, 0, 1),
            1,
            "PRE_MARKET",
            bid=102,
            ask=103,
            bid_size=4,
            ask_size=3,
        ),
    )
    source = archive(
        date(2026, 12, 7),
        dt(6, 21),
        dt(7, 20, 5),
        book=points,
        bars=(range_bar("day-mark", 7, dt(7, 20), later=dt(7, 20, 5)),),
    )
    book = shadow(
        source, trigger("first", dt(6, 21), cancel_at=dt(7, 4)), trigger("second", dt(7, 3, 59, 59))
    )
    assert [
        (row["side"], row["quantity"], row["price"], row["cash"], row["venue"])
        for row in fills(book)
    ] == [
        ("BUY", 4, D("100.14"), D("599.44"), "V"),
        ("SELL", 4, D(102), D("1007.44"), "U"),
        ("BUY", 3, D(103), D("698.44"), "V"),
    ]
    assert (
        fills(book)[0]["quote_source_at"] == points[0].source_at
        and fills(book)[0]["at"] == points[0].observed_at
    )
    assert all(row["price_evidence"] == "OBSERVED_BOOK" for row in fills(book))
    assert book["nav"][0]["quantity"] == 3 and book["nav"][0]["net_value"] == D("1013.44")
    assert book["trade_paths"][0]["net_pnl"] == D("7.44")
    assert book["signal_status"][1]["status"] == "PARTIALLY_FILLED"


def test_shadow_delay_skips_only_a_real_opportunity_on_each_side_across_phases():
    points = (
        quote("source-before-trigger", dt(6, 21, 0, 44), 2),
        quote("no-ask", dt(6, 21, 1), bid_size=10, ask_size=0, ask=None, ask_venue=None),
        quote("first-buy", dt(6, 21, 2)),
        quote("second-buy", dt(7, 4, 1), phase="PRE_MARKET"),
        quote("stamped-before-exit", dt(7, 4, 1, 59), 3, phase="PRE_MARKET"),
        quote("no-bid", dt(7, 4, 2, 3), phase="PRE_MARKET", bid_size=0, bid=None, bid_venue=None),
        quote("first-sell", dt(7, 4, 2, 5), phase="PRE_MARKET"),
        quote("second-sell", dt(7, 9, 30, 10), phase="REGULAR"),
    )
    source = archive(date(2026, 12, 7), dt(6, 21), dt(7, 20), book=points)
    signal = trigger("p", dt(6, 21, 0, 45), cancel_at=dt(7, 4, 2))
    base = shadow(source, signal)
    delayed = shadow(source, signal, execution_delay=1)
    assert [row["quote_id"] for row in fills(base)] == ["first-buy", "first-sell"]
    assert [row["quote_id"] for row in fills(delayed)] == ["second-buy", "second-sell"]
    assert [row["quote_id"] for row in delayed["orders"] if row["status"] == "DELAY_STRESS"] == [
        "first-buy",
        "first-sell",
    ]
    assert delayed["nav"][0]["status"] == "CASH_ONLY"


def test_shadow_holding_starts_at_fill_and_late_daily_mark_keeps_original_account():
    points = (
        quote("fill-day-two", dt(7, 21, 1), day=8, size=2),
        quote("still-active", dt(8, 19, 59), day=8, phase="POST_MARKET"),
        quote("exit-day-three", dt(8, 21, 1), day=9, size=2),
    )
    bars = (
        range_bar("first-close-late", 7, dt(7, 20), later=dt(7, 21, 2)),
        range_bar("unrelated-temporary", 8, dt(8, 4), close=100),
    )
    source = archive(
        date(2026, 12, 7), dt(6, 21), dt(9, 20), book=points, bars=bars, end_day=date(2026, 12, 9)
    )
    signal = trigger("clock", dt(7, 19, 55), due_at=dt(7, 20), holding_sessions=1)
    book = shadow(source, signal, through=9, policy=POLICY.model_copy(update={"entry_sessions": 2}))
    assert [(row["side"], row["quote_id"], row["reason"]) for row in fills(book)] == [
        ("BUY", "fill-day-two", "SIGNAL_ACTIVATION"),
        ("SELL", "exit-day-three", "HOLDING_DEADLINE"),
    ]
    assert [row["quantity"] for row in book["nav"]] == [0, 2, 0]
    assert book["nav"][0]["net_value"] == D(1000) and book["nav"][0]["at"] == dt(7, 21, 2)
    assert book["nav"][1]["net_value"] is None and book["nav"][1]["status"] == "PRICE_UNAVAILABLE"
    assert book["intraday_marks"][0]["quote_id"] == "unrelated-temporary"


def test_shadow_price_range_issues_stop_only_after_receipt_and_sell_continues_by_capacity():
    day = date(2026, 12, 7)
    points = (
        quote("entry", dt(6, 21, 1), size=4),
        quote("before-stop-receipt", dt(6, 21, 30, 58), seconds=4, bid=80, ask=82, size=4),
        quote("empty-bid", dt(6, 21, 31, 3), bid=None, bid_venue=None, bid_size=0),
        quote("first-part", dt(6, 21, 31, 5), bid=80, ask=82, size=2),
        quote("second-part", dt(6, 21, 31, 6), bid=81, ask=82, size=2),
    )
    source = archive(
        day,
        dt(6, 21),
        dt(7, 20),
        book=points,
        bars=(
            range_bar(
                "stop-range", 7, dt(6, 21, 30), close=100, high=101, low=80, later=dt(6, 21, 31)
            ),
        ),
    )
    result = shadow(source, trigger("paired-stop", dt(6, 21)))
    assert [(row["quote_id"], row["quantity"], row["reason"]) for row in fills(result)] == [
        ("entry", 4, "SIGNAL_ACTIVATION"),
        ("first-part", 2, "STOP"),
        ("second-part", 2, "STOP"),
    ]
    path = result["trade_paths"][0]
    assert path["net_pnl"] == D("-78.56")
    assert path["mae"] == 1 - D(80) / D("100.14")
    assert path["mae_observable_at"] == dt(6, 21, 31)


def test_shadow_chase_breach_cannot_become_a_later_cheaper_entry():
    day = date(2026, 12, 7)
    points = (
        quote("not-a-buy", dt(6, 21, 1), bid=160, ask=161, ask_size=0),
        quote("above-cap", dt(6, 21, 2), bid=160, ask=161),
        quote("lower-later", dt(7, 4, 1), phase="PRE_MARKET"),
    )
    source = archive(day, dt(6, 21), dt(7, 20), book=points)
    result = shadow(source, trigger("no-chase", dt(6, 21)))
    assert not fills(result)
    assert [(row["quote_id"], row["status"]) for row in result["orders"]] == [
        ("not-a-buy", "NO_VOLUME"),
        ("above-cap", "TOOL_CHASE_LIMIT"),
    ]


def test_shadow_action_entitlement_and_ohlc_proxy_keep_auditable_distinct_streams():
    day, end = date(2026, 12, 7), date(2026, 12, 8)
    actions = (
        ToolAction(
            action_id="split", kind="SPLIT", known_at=dt(7, 9), effective_at=dt(8, 9), amount=2
        ),
        ToolAction(
            action_id="div",
            kind="DIVIDEND",
            known_at=dt(7, 9),
            effective_at=dt(8, 9, 15),
            amount=1,
            pay_at=dt(8, 10),
        ),
    )
    source = archive(
        day,
        dt(6, 21),
        dt(8, 20),
        end_day=end,
        actions=actions,
        book=(
            quote("buy", dt(6, 21, 1), bid=99, ask=100, size=2),
            quote("sell", dt(8, 9, 31), phase="REGULAR", day=8, bid=52, ask=53, size=6),
        ),
    )
    signal = trigger("corp", dt(6, 21), cancel_at=dt(8, 9, 16))
    book = shadow(source, signal, through=8)
    assert [(row["side"], row.get("quantity")) for row in book["fills_and_actions"]] == [
        ("BUY", 2),
        ("SPLIT", 4),
        ("DIVIDEND_ENTITLEMENT", None),
        ("SELL", 4),
        ("DIVIDEND_PAYMENT", None),
    ]
    assert (
        book["trade_paths"][0]["entitled_dividends"] == 4
        and book["trade_paths"][0]["net_pnl"] == 12
    )
    assert book["final"]["cash"] == 1012 and book["final"]["receivables"] == 0
    only_ohlc = archive(
        day, dt(6, 21), dt(7, 20), bars=(range_bar("proxy", 7, dt(6, 21, 30), close=100),)
    )
    assert not fills(shadow(only_ohlc, signal))
    proxy = shadow(only_ohlc, signal, price_proxy=True)
    assert fills(proxy)[0]["price_evidence"] == proxy["opening_model"] == "SHADOW_OHLC_PROXY"
    with pytest.raises(InputError, match="separate non-received"):
        shadow(source, signal, through=8, price_proxy=True)


def test_shadow_does_not_backfill_halt_or_book_order():
    day = date(2026, 12, 7)
    halted_at, resumed_at = dt(7, 9, 31), dt(7, 9, 32)
    common = dict(
        symbol="SPY", asset_id="alpaca:spy", capture_id="a" * 32, tape="C", reason_code="T5"
    )
    halt = USHaltUpdate(
        **common,
        action="HALT",
        status_code="H",
        announced_at=halted_at,
        effective_at=halted_at,
        observed_at=halted_at + timedelta(seconds=2),
        receipt_sha256="d" * 64,
    )
    resume = USHaltUpdate(
        **common,
        action="RESUME",
        status_code="T",
        announced_at=resumed_at,
        effective_at=resumed_at,
        observed_at=resumed_at + timedelta(seconds=2),
        receipt_sha256="e" * 64,
    )
    observations = (
        quote("before-halt-received", dt(7, 9, 31, 1), phase="REGULAR"),
        quote("blocked", dt(7, 9, 31, 3), phase="REGULAR"),
        quote("resume-not-received", dt(7, 9, 32, 1), phase="REGULAR"),
        quote("old-in-packet", dt(7, 9, 32, 3), 1, phase="REGULAR"),
        quote("current-in-packet", dt(7, 9, 32, 4), phase="REGULAR"),
    )
    source = archive(
        day,
        dt(7, 9, 30),
        dt(7, 20),
        book=observations,
        halts=(USHaltInterval(halt=halt, resume=resume),),
    )
    tape = prepare_shadow_tape(source, CLOCK, day, day)
    assert [point.status for point in tape.points] == [
        "OBSERVABLE_BOOK",
        "MARKET_HALT",
        "MARKET_HALT",
        "SUPERSEDED_BOOK",
        "OBSERVABLE_BOOK",
    ]
    result = shadow(source, trigger("new", dt(7, 9, 31, 2)))
    assert fills(result)[0]["quote_id"] == "current-in-packet"


def test_sip_latest_quote_uses_reported_shares_and_binds_exact_packet_and_source():
    stock = with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h").model_copy(
        update={"instrument_id": "alpaca:spy", "identity_verified": True, "exchange": "ARCA"},
    )
    packet = {
        "symbol": "SPY",
        "currency": "USD",
        "quote": {
            "t": "2026-12-07T02:00:02.000000001Z",
            "bp": 100.1,
            "ap": 100.14,
            "bs": 125,
            "as": 400,
            "bx": "U",
            "ax": "V",
            "c": ["R"],
            "z": "B",
        },
    }
    receipt_at = dt(6, 21, 0, 3)
    raw = json.dumps(packet).encode()
    point = decode_sip_latest_quote(raw, stock, receipt_at, requested_feed="sip")
    assert point.source_at == datetime(2026, 12, 7, 2, 0, 2, 1, tzinfo=UTC)
    assert point.observed_at == receipt_at and point.phase == "OVERNIGHT"
    assert point.session == date(2026, 12, 7) and (point.bid_size, point.ask_size) == (125, 400)
    assert point.response_sha256 == sha256(raw).hexdigest()
    assert (
        decode_sip_latest_quote(b" " + raw, stock, receipt_at, requested_feed="sip").observation_id
        == point.observation_id
    )

    with pytest.raises(DataError, match="US_BOOK_SCOPE_UNVERIFIED"):
        decode_sip_latest_quote(raw, stock, receipt_at, requested_feed="boats")
    for override, message in (
        ({"z": "N"}, "IDENTITY_MISMATCH"),
        ({"bs": True}, "MALFORMED"),
        ({"c": ["L"]}, "CONDITION_UNVERIFIED"),
        ({"t": "2025-11-02T23:00:02Z"}, "SIZE_UNVERIFIED"),
        ({"t": "2026-12-08T01:05:00Z"}, "OFF_SESSION"),
        ({"t": "2026-12-07T02:00:04Z"}, "MALFORMED"),
    ):
        bad = json.dumps({**packet, "quote": {**packet["quote"], **override}}).encode()
        with pytest.raises(SourceError, match=message):
            decode_sip_latest_quote(bad, stock, receipt_at, requested_feed="sip")
