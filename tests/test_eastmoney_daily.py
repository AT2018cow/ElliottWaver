from datetime import UTC, date, datetime, timedelta

import pytest

from elliottwaver.config import DataConfig
from elliottwaver.data import eastmoney_daily
from elliottwaver.data.daily_readiness import DailyBarUnavailable
from elliottwaver.data.eastmoney_daily import EastmoneyDailyProvider
from elliottwaver.data.router import route_symbol
from elliottwaver.errors import DataError

START = date(2024, 4, 12)
END = date(2024, 4, 15)
CUTOFF = datetime(2024, 4, 15, 7, 20, tzinfo=UTC)
ROW = "2024-04-15,100.03,101.10,101.21,98.87,20200,40400"


class Response:
    def __init__(self, **data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return {"data": self.data}


@pytest.fixture
def fetch(monkeypatch):
    tick = [CUTOFF]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return tick[0].astimezone(tz)

    monkeypatch.setattr(eastmoney_daily, "datetime", Clock)

    def run(**data):
        def get(url, *, params, timeout):
            assert url == eastmoney_daily.URL
            assert params["secid"] == "1.000688"
            assert params["fqt"] == "0" and params["klt"] == "101"
            assert params["end"] == "20240415" and params["lmt"] == "2"
            assert timeout == 20
            tick[0] = CUTOFF + timedelta(seconds=2)
            return Response(
                **{
                    "code": "000688",
                    "market": 1,
                    "name": "科创50",
                    "decimal": 2,
                    "klines": [ROW.replace("04-15", "04-12"), ROW],
                    **data,
                }
            )

        return EastmoneyDailyProvider(DataConfig(), get=get).fetch(
            route_symbol("000688.SH"), START, END, CUTOFF
        )

    return run


def test_native_prices_and_original_receipt_are_preserved(fetch):
    bundle = fetch(klines=[ROW, ROW.replace("04-15", "04-12")])
    assert bundle.provenance.feed == "eastmoney-index"
    assert bundle.provenance.adjustment == "none" and bundle.provenance.asset_id == "1.000688"
    assert bundle.bars == bundle.raw_bars and bundle.instrument.identity_verified
    assert bundle.provenance.warnings == ("EASTMONEY_NATIVE_DECIMALS:2",)
    assert [bar.session_date for bar in bundle.bars] == [START, END]
    assert (bundle.bars[-1].open, bundle.bars[-1].close) == (100.03, 101.10)
    assert bundle.as_of == CUTOFF
    assert bundle.bars[-1].usable_at == CUTOFF
    assert bundle.bars[-1].observed_at == CUTOFF + timedelta(seconds=2)


@pytest.mark.parametrize(
    "request_timeout,deadline,expected", [(1, 120, 1), (45, 3, 3), (40, 90, 40)]
)
def test_http_timeout_respects_request_and_total_limits(request_timeout, deadline, expected):
    def get(_url, *, params, timeout):
        assert params["secid"] == "1.000688"
        assert timeout == expected
        return Response(code="000688", market=1, name="科创50", decimal=2, klines=[ROW])

    config = DataConfig(
        request_timeout_seconds=request_timeout, total_fetch_deadline_seconds=deadline
    )
    assert (
        EastmoneyDailyProvider(config, get=get)
        .fetch(route_symbol("000688.SH"), START, END, CUTOFF)
        .raw_bars[-1]
        .session_date
        == END
    )


@pytest.mark.parametrize("metadata", [{"code": "000698"}, {"market": 0}, {"market": True}])
def test_foreign_index_or_exchange_is_rejected(fetch, metadata):
    with pytest.raises(DataError, match="identifies a different security"):
        fetch(**metadata)


@pytest.mark.parametrize(
    "row",
    [
        ROW.replace("04-15", "04-14"),
        ROW.replace("100.03", "100.031"),
        ROW.replace("101.21", "NaN"),
        ROW.replace("101.21", "100.08"),
        "2024-04-15,101.10",
    ],
)
def test_non_session_incomplete_or_false_range_is_not_native_daily(fetch, row):
    with pytest.raises(DataError, match="valid native OHLC"):
        fetch(klines=[row])


def test_historical_tail_cannot_claim_current_day(fetch):
    with pytest.raises(DailyBarUnavailable, match="候选源响应缺少") as error:
        fetch(klines=[ROW.replace("04-15", "04-12")])
    assert error.value.readiness.latest_session == START
    assert error.value.readiness.expected_session == END
    assert error.value.partial.raw_bars[-1].session_date == START
    assert error.value.partial.provenance.fetched_at == error.value.readiness.observed_at
