import json
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import SecretStr, ValidationError

from elliottwaver.config import DataConfig, Settings
from elliottwaver.data import alpaca_provider, us_extended
from elliottwaver.data.alpaca_provider import AlpacaProvider
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_market_evidence import USMarketEvidenceStore, select_official_close
from elliottwaver.data.us_market_status import USStatusStore, capture_sip_status, decode_sip_status
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.errors import DataError, SourceError
from elliottwaver.evaluation.outcomes import intraday_outlook_window
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle, Provenance
from elliottwaver.schemas.outlook import OutlookPeriod
from elliottwaver.service import prepare_bundle

DAY = date(2026, 12, 24)
CORE = datetime(2026, 12, 24, 18, tzinfo=UTC)


def instrument():
    return route_symbol("SPY").model_copy(update={"us_equity_calendar": "nyse-arca-23h-v1"})


@pytest.fixture
def close_source(monkeypatch):
    class Clock(datetime):
        point = CORE + timedelta(minutes=25)

        @classmethod
        def now(cls, tz=None):
            return cls.point.astimezone(tz) if tz is not None else cls.point.replace(tzinfo=None)

    class HTTP:
        missing_final = False
        requests = 0

        def get_json(self, url, params=None):
            if params is None:
                assert url.endswith("/assets/SPY")
                return {"id": "spy", "symbol": "SPY", "exchange": "ARCA", "class": "us_equity"}
            self.requests += 1
            Clock.point += timedelta(seconds=1)
            assert url.endswith("/SPY/trades")
            assert params["feed"] == "sip"
            assert params["asof"] == "2026-12-24"
            assert params["start"] == "2026-12-24T18:00:00+00:00"
            assert params["end"] == "2026-12-24T18:02:00+00:00"
            first = {"i": 7, "x": "P", "c": ["M"], "z": "B", "p": 108, "t": CORE.isoformat()}
            if params.get("page_token") is None:
                return {
                    "symbol": "SPY",
                    "trades": [
                        {**first, "i": 5, "x": "N", "p": 160},
                        {**first, "i": 6, "c": ["6"], "p": 130},
                        first,
                        {**first, "i": 8, "p": 170, "t": params["end"]},
                    ],
                    "next_page_token": "more",
                }
            if self.missing_final:
                return {"symbol": "SPY", "trades": [], "next_page_token": "more"}
            return {
                "symbol": "SPY",
                "trades": [
                    first,
                    {
                        **first,
                        "i": 9,
                        "c": ["9"],
                        "p": 109,
                        "t": (CORE + timedelta(minutes=1)).isoformat(),
                    },
                ],
                "next_page_token": None,
            }

    monkeypatch.setattr(alpaca_provider, "datetime", Clock)
    http = HTTP()
    return AlpacaProvider(DataConfig(delayed_access_buffer_minutes=15), http=http), http, Clock


def test_official_close_uses_listing_correction_and_actual_page_receipt(close_source, tmp_path):
    provider, http, clock = close_source
    inst, (first, correction) = provider.fetch_official_closes(instrument(), DAY, clock.point)
    assert (http.requests, first.price, correction.price) == (2, 108, 109)
    assert first.core_close_at == CORE  # Half day, not the normal 21:00Z winter closing bell.
    assert (first.observed_at, correction.observed_at) == (
        CORE + timedelta(minutes=25, seconds=1),
        CORE + timedelta(minutes=25, seconds=2),
    )
    source = USMarketEvidenceStore(tmp_path)
    assert source.save_closes([first, correction]) == 2
    assert source.save_closes([first.model_copy(update={"observed_at": clock.point})]) == 0
    rows = source.closes(inst, DAY, DAY, clock.point)
    assert rows == (first, correction)
    assert select_official_close(rows, DAY, clock.point, observed_by=first.observed_at) == (
        "AVAILABLE",
        first,
    )
    assert select_official_close(rows, DAY, clock.point, observed_by=correction.observed_at) == (
        "AVAILABLE",
        correction,
    )
    assert select_official_close(rows, DAY, clock.point, observed_by=first.source_at) == (
        "UNVERIFIED",
        None,
    )
    conflict = first.model_copy(update={"price": 111, "trade_id": 11})
    assert select_official_close([first, conflict], DAY, clock.point, observed_by=clock.point) == (
        "CONFLICT",
        None,
    )


def test_official_close_does_not_accept_a_loop_or_preclose_request(close_source):
    provider, http, clock = close_source
    with pytest.raises(DataError, match="NOT_DUE"):
        provider.fetch_official_closes(instrument(), DAY, CORE + timedelta(minutes=14))
    assert http.requests == 0
    http.missing_final = True
    with pytest.raises(SourceError, match="pagination"):
        provider.fetch_official_closes(instrument(), DAY, clock.point)
    assert http.requests == 2


def test_snapshot_keeps_full_hours_price_independent_of_official_close(close_source, tmp_path):
    provider, _, clock = close_source
    inst, rows = provider.fetch_official_closes(instrument(), DAY, clock.point)
    close = CORE + timedelta(hours=4)
    bar = Bar(
        start_at=CORE - timedelta(hours=16),
        end_at=close,
        observed_at=close + timedelta(minutes=18),
        available_at=close + timedelta(minutes=15),
        session_date=DAY,
        open=99,
        high=110,
        low=97,
        close=99,
        volume=300,
    )
    bundle = MarketDataBundle(
        instrument=inst,
        timeframe="1d",
        as_of=bar.observed_at,
        bars=(bar,),
        raw_bars=(bar,),
        sessions=(DAY,),
        us_official_closes=rows,
        provenance=Provenance(
            provider="fixture",
            feed="sip",
            adjustment="none",
            price_coordinate_id="fixture",
            basis_date=DAY,
            session_profile="nyse-arca-23h-v1",
            calendar_version="nyse-arca-23h-v1/fixture",
            fetched_at=bar.observed_at,
            requested_start=DAY,
            requested_end=DAY,
        ),
    )
    store = SnapshotStore(tmp_path)
    frozen = store.load(store.save(bundle))
    request = AnalysisRequest(symbol="SPY", as_of=frozen.as_of, mode="FROZEN_DATA_REPLAY")
    prepared = prepare_bundle(request, frozen)
    assert prepared.bars[0].close == 99
    assert prepared.us_official_closes[-1].price == 109
    payload = bundle.model_dump()
    payload["us_official_closes"][0]["asset_id"] = "alpaca:not-spy"
    with pytest.raises(ValidationError, match="conflict"):
        MarketDataBundle.model_validate(payload)


def nasdaq_equity():
    return route_symbol("AAPL").model_copy(
        update={
            "us_equity_calendar": "nyse-arca-23h-v1",
            "exchange": "NASDAQ",
            "instrument_id": "alpaca:apple",
            "identity_verified": True,
        }
    )


def status_message(code, minute, reason="T5"):
    return {
        "T": "s",
        "S": "AAPL",
        "sc": code,
        "rc": reason,
        "z": "C",
        "t": datetime(2026, 12, 24, 2, minute, tzinfo=UTC).isoformat(),
    }


def test_status_capture_pairs_only_actual_resumption_on_same_connection(monkeypatch, tmp_path):
    inst = nasdaq_equity()
    be_here = datetime(2026, 12, 24, 3, 1, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return be_here.astimezone(tz) if tz else be_here.replace(tzinfo=None)

    class Socket:
        messages = []
        frames = iter(
            [
                [{"T": "success", "msg": "connected"}],
                [{"T": "success", "msg": "authenticated"}],
                [{"T": "subscription", "statuses": ["AAPL"]}],
                [status_message("H", 25), status_message("Q", 39), status_message("T", 49)],
            ]
        )

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def send(self, value):
            self.messages.append(json.loads(value)["action"])

        def recv(self, timeout):
            assert timeout > 0
            try:
                return json.dumps(next(self.frames))
            except StopIteration as exc:
                raise TimeoutError from exc

    from elliottwaver.data import us_market_status

    monkeypatch.setattr(us_market_status, "datetime", Clock)
    monkeypatch.setattr(
        us_market_status, "alpaca_credentials", lambda: (SecretStr("k"), SecretStr("s"))
    )
    socket = Socket()
    store = USStatusStore(tmp_path)
    result = capture_sip_status(
        inst, store, DataConfig(), seconds=10, connect=lambda *a, **k: socket
    )
    assert socket.messages == ["auth", "subscribe"]
    assert result["updates"] == 3
    assert result["subscription_confirmed"] is True
    assert (
        store.intervals(
            inst, CORE - timedelta(days=1), be_here, observed_by=be_here - timedelta(seconds=1)
        )
        == ()
    )
    (halt,) = store.intervals(inst, CORE - timedelta(days=1), be_here, observed_by=be_here)
    assert halt.halt.effective_at.minute == 25
    assert halt.resume.effective_at.minute == 49
    assert halt.halt.sip_wide_stop
    assert halt.known_at == be_here

    separate = USStatusStore(tmp_path / "separate")
    separate.append([halt.halt, halt.resume.model_copy(update={"capture_id": "a" * 32})])
    assert separate.intervals(inst, CORE - timedelta(days=1), be_here, observed_by=be_here) == ()
    assert decode_sip_status(inst, {**status_message("T", 49), "z": "B"}, be_here, "a" * 32) is None


def test_halt_receipt_grounds_frozen_slot_without_backdating_or_replacing_a_conflicting_bar(
    tmp_path,
):
    inst = nasdaq_equity()
    base = datetime(2026, 12, 24, 2, tzinfo=UTC)

    def at(minute):
        return base + timedelta(minutes=minute)

    observed = at(71)
    capture = "a" * 32
    updates = [
        decode_sip_status(inst, status_message(code, minute), observed, capture)
        for code, minute in [("H", 25), ("Q", 39), ("T", 49)]
    ]
    store = USStatusStore(tmp_path)
    store.append(updates)
    (halt,) = store.intervals(inst, base, at(80), observed_by=at(80))

    def bar(start, *, price):
        return Bar(
            start_at=at(start),
            end_at=at(start + 15),
            observed_at=at(start + 30),
            available_at=at(start + 30),
            session_date=DAY,
            open=price,
            high=price,
            low=price,
            close=price,
            volume=20,
        )

    period = OutlookPeriod(start_at=at(30), end_at=at(45), end_session=DAY, sessions=(DAY,))
    price = bar(0, price=100)
    bundle = MarketDataBundle(
        instrument=inst,
        timeframe="15m",
        as_of=at(80),
        bars=(price,),
        raw_bars=(price,),
        expected_bar_starts=(price.start_at,),
        us_halts=(halt,),
        sessions=(DAY,),
        provenance=Provenance(
            provider="fixture",
            feed="sip",
            adjustment="none",
            price_coordinate_id="fixture",
            basis_date=DAY,
            session_profile="nyse-arca-23h-v1",
            calendar_version="nyse-arca-23h-v1/fixture",
            fetched_at=at(80),
            requested_start=DAY,
            requested_end=DAY,
        ),
    )
    before = intraday_outlook_window(bundle, DAY, (period,), 1, outcome_as_of=at(70))
    assert not before.halt_receipts and before.missing_index(0).status == "RIGHT_CENSORED"
    witnessed = intraday_outlook_window(bundle, DAY, (period,), 1, outcome_as_of=at(71))
    assert witnessed.halt_receipts == (halt.evidence_id,)
    assert witnessed.period_starts == (period.start_at,)
    assert witnessed.missing_index(0).evidence == (
        "MARKET_HALT_CLOSE_UNAVAILABLE",
        halt.evidence_id,
    )

    conflict = bar(30, price=105)
    disagree = MarketDataBundle.model_validate(
        bundle.model_copy(
            update={
                "bars": (price, conflict),
                "raw_bars": (price, conflict),
                "expected_bar_starts": (price.start_at, conflict.start_at),
            }
        )
    )
    unresolved = intraday_outlook_window(disagree, DAY, (period,), 1, outcome_as_of=at(80))
    assert unresolved.bars == (None,)
    assert unresolved.missing_index(0).status == "INCOMPLETE_DATA"
    assert not unresolved.halt_receipts

    from elliottwaver.data.us_coverage import _stage_state
    from elliottwaver.evaluation.session_grid import SessionEvidence, SessionSlot
    from elliottwaver.schemas.market import NoTradeInterval

    def coverage(start):
        end = start + 15
        empty = NoTradeInterval(
            start_at=at(start),
            end_at=at(end),
            session_date=DAY,
            available_at=at(end + 15),
            observed_at=observed,
            receipt_sha256="a" * 64,
            halt_evidence_ids=(halt.evidence_id,),
        )
        source = bundle.model_copy(update={"no_trade_intervals": (empty,)})
        slot = SessionSlot(DAY, at(start), at(end), at(end + 15))
        return _stage_state(SessionEvidence(source), slot, at(80), observed)[0]

    assert coverage(15) == "NO_ELIGIBLE_PRICE"  # halt at minute 25 covers only five of 15
    assert coverage(30) == "HALTED"


@pytest.mark.parametrize("account", [None, "a" * 64])
def test_halt_covers_cached_missing_minutes_without_a_retroactive_aggregate(
    tmp_path, monkeypatch, account
):
    base = datetime(2026, 12, 24, 2, tzinfo=UTC)

    def at(minute):
        return base + timedelta(minutes=minute)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at(50).astimezone(tz) if tz else at(50).replace(tzinfo=None)

    class HTTP:
        bar_requests = 0
        contradictory = False

        def get_json(self, url, params=None):
            if params is None:
                return {"symbol": "AAPL", "id": "apple", "exchange": "NASDAQ", "class": "us_equity"}
            if url.endswith("/trades"):
                raise SourceError("no trade-slice permission")
            self.bar_requests += 1
            minutes = [0, 1, 2, 3, 4, 14]
            if self.contradictory:
                minutes.insert(-1, 7)
            return {
                "bars": {
                    "AAPL": [
                        {"t": at(m).isoformat(), "o": 100, "h": 101, "l": 99, "c": 100, "v": 4}
                        for m in minutes
                    ]
                }
            }

    monkeypatch.setattr(alpaca_provider, "datetime", Clock)
    monkeypatch.setattr(us_extended, "ARCA_23H_FIRST_SESSION", DAY)
    settings = Settings(cache={"directory": tmp_path}, data={"delayed_access_buffer_minutes": 15})
    http = HTTP()
    source = AlpacaProvider(settings.data, http=http)
    source.account_binding = account
    halt, resume = (
        decode_sip_status(nasdaq_equity(), status_message(code, m), at(34), "c" * 32)
        for code, m in [("H", 5), ("T", 14)]
    )
    scoped = us_extended.account_evidence_root(tmp_path, account)
    assert USStatusStore(scoped).append((halt, resume)) == 2
    if account:
        # An old unbound halt overlaps an actual price. It may not repair or
        # invalidate any slots of the authenticated series.
        unscoped = (
            decode_sip_status(nasdaq_equity(), status_message(code, m), at(35), "d" * 32)
            for code, m in [("H", 0), ("T", 14)]
        )
        assert USStatusStore(tmp_path).append(tuple(unscoped)) == 2

    def request(minute, timeframe="15m"):
        return AnalysisRequest(
            symbol="AAPL",
            session="exchange-23h",
            timeframe=timeframe,
            as_of=at(minute),
            mode="FROZEN_DATA_REPLAY",
            start=DAY,
        )

    with pytest.raises(DataError, match="no 15m bars"):
        fetch_bundle(request(30), settings, provider=source)
    assert http.bar_requests == 2
    after = fetch_bundle(request(40), settings, provider=source)
    (bar,) = after.bars
    assert (bar.end_at, bar.available_at, bar.volume) == (at(15), at(34), 24)
    assert http.bar_requests == 2  # The immutable raw prefix was reused.
    with pytest.raises(DataError, match="No completed available bars"):
        prepare_bundle(request(33), after)
    assert prepare_bundle(request(34), after).bars == (bar,)
    native = fetch_bundle(
        request(40, "1m").model_copy(update={"bar_end_at": at(15)}), settings, provider=source
    )
    assert len(native.no_trade_intervals) == 9
    assert all(
        row.halt_evidence_ids == (native.us_halts[0].evidence_id,)
        for row in native.no_trade_intervals
    )
    assert len(prepare_bundle(request(33, "1m"), native).no_trade_intervals) == 0
    payload = native.model_dump()
    payload["us_halts"] = ()
    with pytest.raises(ValidationError, match="matching regulatory halt proof"):
        MarketDataBundle.model_validate(payload)

    http.contradictory = True
    with pytest.raises(DataError, match="HALT_PRICE_CONFLICT"):
        fetch_bundle(request(40), settings, provider=source, refresh=True)
