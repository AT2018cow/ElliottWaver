from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.eastmoney_daily import FEED, PARSER
from elliottwaver.data.index_daily_evidence import PRIMARY_FEED, compare_daily_basis
from elliottwaver.data.router import route_symbol
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Bar, MarketDataBundle, Provenance

START = date(2024, 4, 8)
END = date(2024, 4, 19)
REQUEST_AT = datetime(2024, 4, 19, 7, 20, tzinfo=UTC)
RECEIVED_AT = REQUEST_AT + timedelta(seconds=5)


@pytest.fixture
def pair():
    instrument = route_symbol("000688.SH").model_copy(update={"identity_verified": True})
    calendar = load_calendar(instrument, START, END)

    def native(feed, move):
        rows = []
        for session in calendar.sessions:
            if START <= session.date <= END:
                opened, closed, available = bar_window(session, "CN")
                rows.append(
                    Bar(
                        start_at=opened,
                        end_at=closed,
                        available_at=available,
                        observed_at=RECEIVED_AT,
                        session_date=session.date,
                        open=100 + move,
                        high=102 + move,
                        low=99 + move,
                        close=101 + move,
                        volume=1_000,
                    )
                )
        return MarketDataBundle(
            instrument=instrument,
            bars=tuple(rows),
            raw_bars=tuple(rows),
            sessions=calendar.dates,
            as_of=REQUEST_AT,
            provenance=Provenance(
                provider=feed,
                feed=feed,
                adjustment="none",
                price_coordinate_id=feed,
                basis_date=END,
                session_profile="cn_exchange_session",
                calendar_version=calendar.version,
                parser_version=PARSER if feed == FEED else "sina-test",
                source_timeframe="1d",
                aggregation="none",
                asset_id="1.000688" if feed == FEED else "",
                warnings=("EASTMONEY_NATIVE_DECIMALS:2",) if feed == FEED else (),
                fetched_at=RECEIVED_AT,
                requested_start=START,
                requested_end=END,
            ),
        )

    return native(PRIMARY_FEED, 0.005), native(FEED, 0)


def check(primary, candidate, *, end=END, receipt_cutoff=RECEIVED_AT):
    return compare_daily_basis(
        primary,
        candidate,
        route_symbol("000688.SH"),
        start=START,
        end=end,
        receipt_cutoff=receipt_cutoff,
        buffer_minutes=20,
    )


def test_pair_compares_all_ohlc_at_the_registered_rounding_boundary(pair):
    evidence = check(*pair)
    assert len(evidence.sessions) == 10 and evidence.sessions[-1] == END
    assert evidence.max_delta == Decimal("0.005")
    primary, candidate = pair
    # Even the same close is insufficient when the wick is not comparable.
    bar = candidate.bars[-1].model_copy(update={"high": 103})
    changed = (*candidate.bars[:-1], bar)
    with pytest.raises(DataError, match="INDEX_DAILY_PRICE_CONFLICT"):
        check(primary, candidate.model_copy(update={"bars": changed, "raw_bars": changed}))


def test_pair_rejects_coverage_holes_and_receipts_after_evidence_cutoff(pair):
    primary, candidate = pair
    with pytest.raises(DataError, match="missing a required daily session"):
        check(
            primary,
            candidate.model_copy(
                update={
                    "bars": candidate.bars[:5] + candidate.bars[6:],
                    "raw_bars": candidate.raw_bars[:5] + candidate.raw_bars[6:],
                }
            ),
        )
    with pytest.raises(DataError, match="too few overlapping"):
        check(primary, candidate, end=END - timedelta(days=1))
    with pytest.raises(DataError, match="identity, or cutoff"):
        check(primary, candidate, receipt_cutoff=REQUEST_AT)


def test_pair_rejects_unobserved_or_different_analysis_range(pair):
    primary, candidate = pair
    bar = candidate.bars[-1].model_copy(update={"high": 103})
    with pytest.raises(DataError, match="native and analysis prices disagree"):
        check(primary, candidate.model_copy(update={"bars": (*candidate.bars[:-1], bar)}))
    provisional = candidate.bars[-1].model_copy(update={"is_final": False})
    with pytest.raises(DataError, match="incomplete or unobserved OHLC"):
        check(primary, candidate.model_copy(update={"bars": (*candidate.bars[:-1], provisional)}))
