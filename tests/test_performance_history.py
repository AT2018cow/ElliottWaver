"""History, source and exchange boundaries of the day-use shortcuts."""

import sqlite3
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from elliottwaver.cli import leg_inputs
from elliottwaver.data.calendar import Session, load_calendar, sessions_payload
from elliottwaver.data.router import route_symbol
from elliottwaver.history import HistoryStore
from elliottwaver.util import digest

NOW = datetime(2026, 9, 1, 7, tzinfo=UTC)


@pytest.mark.parametrize("size", [52, 101, 300])
@pytest.mark.parametrize("limit", [50, 100])
def test_visible_history_keeps_limits_and_order(tmp_path, monkeypatch, size, limit):
    h = HistoryStore(tmp_path)
    with sqlite3.connect(h.path) as db:
        for i in range(size):
            db.execute(
                """INSERT INTO briefs(brief_digest,lineage_key,symbol,market_asof,
            as_of,observed_at,source_snapshot_id,report_path,mode)
            VALUES(?, 'L','SPX','2026-08-31',?,?, 's','p','LIVE')""",
                (f"{size - i:03}", NOW.isoformat(), NOW.isoformat()),
            )
    calls = []

    def visible(row, cutoff):
        assert cutoff == NOW
        rank = size - int(row["brief_digest"])
        calls.append(rank)
        return None if rank in {0, 3} else SimpleNamespace(rank=rank)

    monkeypatch.setattr(h, "_visible_live", visible)
    stream = h.iter_visible("SPX", visible_by=NOW, limit=limit)
    first, verified = next(stream)
    if size <= 101:
        assert calls == [0, 1]
        assert verified.rank == 1
    with sqlite3.connect(h.path, timeout=0) as db:
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        db.execute("DELETE FROM briefs")
    actual = [size - int(r["brief_digest"]) for r in [first, *(r for r, _ in stream)]]
    assert actual == [i for i in range(size) if i not in {0, 3}][:limit]


@pytest.mark.parametrize(
    ("feed", "version", "loaded"),
    [
        ("tencent-cn-index", "1.4", False),
        ("sina-index", "1.4", True),
        ("tencent-cn-index", "1.3", True),
        ("unknown-alias", "1.4", True),
    ],
)
def test_prior_snapshot_reads_only_after_receipt(tmp_path, monkeypatch, feed, version, loaded):
    b = SimpleNamespace(
        symbol="000688.SH",
        mode="LIVE",
        schema_version="1.4",
        feed="sina-index",
        adjustment="none",
        retrospective=False,
    )
    prior = SimpleNamespace(
        **(
            vars(b)
            | dict(
                feed=feed,
                schema_version=version,
                as_of=NOW,
                evidence_as_of=NOW,
                input_snapshot_id="old",
            )
        )
    )
    called = []
    history = SimpleNamespace(path=tmp_path, load=lambda r: prior)
    child = SimpleNamespace(timeframe="15m", instrument=SimpleNamespace(canonical_symbol=b.symbol))
    store = SimpleNamespace(load=lambda key: called.append(key) or child)
    monkeypatch.setattr(leg_inputs, "read_issuance_from_row", lambda r, p: r["time"])
    rows = ({"time": NOW + timedelta(seconds=1)}, {"time": NOW})
    values = list(leg_inputs.prior_inputs(b, history, store, "15m", NOW, rows))
    assert called == (["old"] if loaded else [])
    assert values == ([(prior, NOW, child)] if loaded else [])


@pytest.mark.parametrize(
    ("symbol", "start", "end"),
    [
        ("SPX", date(2025, 3, 3), date(2025, 11, 28)),
        ("000688.SH", date(2025, 1, 3), date(2025, 10, 10)),
    ],
)
def test_calendar_matches_scalar_exchange_api(symbol, start, end):
    import exchange_calendars as xc
    import pandas as pd

    instrument = route_symbol(symbol)
    calendar = load_calendar(instrument, start, end)
    exchange = xc.get_calendar(
        "XNYS" if symbol == "SPX" else "XSHG",
        start=start - timedelta(days=50),
        end=end + timedelta(days=21),
    )
    labels = exchange.sessions_in_range(start - timedelta(days=40), end + timedelta(days=14))

    def timestamp(t):
        return t.to_pydatetime() if pd.notna(t) else None

    rows = tuple(
        Session(
            x.date(),
            timestamp(exchange.session_open(x)),
            timestamp(exchange.session_close(x)),
            timestamp(exchange.session_break_start(x)),
            timestamp(exchange.session_break_end(x)),
        )
        for x in labels
    )
    assert calendar.sessions == rows
    assert calendar.version.endswith(digest(sessions_payload(rows))[:16])
    assert calendar.verified_through == end + timedelta(days=14)
