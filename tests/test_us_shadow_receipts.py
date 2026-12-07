import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from elliottwaver.cli import main as cli
from elliottwaver.config import DataConfig, Settings
from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.http import HTTPClient, HTTPPacket
from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_book_receipts import SIPBookReceiptStore, capture_sip_book
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.index_research import evaluate_index_trading, seal_trading_protocol
from elliottwaver.evaluation.us_shadow import prepare_shadow_tape, quote_bin_coverage
from elliottwaver.evaluation.us_shadow_prices import read_shadow_prices
from elliottwaver.schemas.index_execution import (
    ExecutionPolicy,
    FeeSchedule,
    IssuanceSlot,
    USShadowArchive,
    USShadowClock,
    USShadowMapping,
    USShadowProtocol,
)
from elliottwaver.schemas.market import Bar, MarketDataBundle, Provenance
from elliottwaver.settlement import support_matrix

ET = ZoneInfo("America/New_York")
MONDAY = date(2026, 12, 7)
TUESDAY = date(2026, 12, 8)


def dt(day, hour, minute=0, second=0):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=ET)


def subject():
    return with_us_session(route_symbol("SPY"), Settings().data, "exchange-23h").model_copy(
        update={
            "instrument_id": "alpaca:spy-fixture",
            "exchange": "ARCA",
            "identity_verified": True,
        }
    )


def mapping():
    return USShadowMapping(
        relationship="SELF",
        signal_symbol="SPY",
        signal_instrument_id=subject().instrument_id,
        signal_profile="nyse-arca-23h-v1",
        signal_feed="sip",
        signal_adjustment="provider_all",
        tool_symbol="SPY",
        tool_instrument_id=subject().instrument_id,
        tool_profile="nyse-arca-23h-v1",
        tool_feed="sip",
    )


def packet(stamp, *, size=(125, 400), received=None, requested=None, status=200, **changes):
    received = received or stamp + timedelta(seconds=1)
    body = (
        json.dumps(
            {
                "symbol": "SPY",
                "currency": "USD",
                "quote": {
                    "t": stamp.isoformat(),
                    "bp": 100.12 if size[0] else 0,
                    "ap": 100.16 if size[1] else 0,
                    "bs": size[0],
                    "as": size[1],
                    "bx": "U",
                    "ax": "V",
                    "c": ["R"],
                    "z": "B",
                    **changes,
                },
            },
            indent=2,
        ).encode()
        + b"\n"
    )
    return HTTPPacket(status, requested or (stamp - timedelta(seconds=1)), received, body)


def collect(ledger, *packets):
    data = iter(packets)

    def retrieve(url, params):
        assert url == "https://data.alpaca.markets/v2/stocks/SPY/quotes/latest"
        assert params == {"feed": "sip", "currency": "USD"}
        return next(data)

    return capture_sip_book(subject(), ledger, retrieve, samples=len(packets), pause=lambda _: None)


def test_capture_cli_archives_original_http_response_and_definite_permission_denial(
    tmp_path, monkeypatch
):
    response = b'{"code":40310000,"message":"subscription does not permit this request"}\n'
    requested, received = dt(6, 21, 0, 2), dt(6, 21, 0, 3)

    class Response:
        content = response
        status_code = 403

    class Session:
        def get(self, url, **options):
            assert url.endswith("/SPY/quotes/latest")
            assert options["params"]["feed"] == "sip" and not options["allow_redirects"]
            return Response()

    class Provider:
        def __init__(self, config, *, feed):
            assert feed == "sip"
            self.http = HTTPClient(DataConfig(), session=Session())

        def verify_instrument(self, instrument):
            assert instrument.canonical_symbol == "SPY"
            return subject()

    class Frozen(datetime):
        ticks = iter((requested, received))

        @classmethod
        def now(cls, tz=None):
            return next(cls.ticks)

    monkeypatch.setattr(cli, "AlpacaProvider", Provider)
    monkeypatch.setattr("elliottwaver.data.http.datetime", Frozen)
    target = tmp_path / "quotes.sqlite3"
    result = CliRunner().invoke(
        cli.app, ["data", "capture-us-book", "SPY", "--ledger", str(target), "--samples", "5"]
    )
    assert result.exit_code == 0, result.stdout
    audit = json.loads(result.stdout)
    assert audit["dispositions"] == {"HTTP_403": 1}
    assert audit["receipts"][0]["payload_sha256"] == sha256(response).hexdigest()
    assert audit["receipts"][0]["received_at"] == received.isoformat()
    assert "subscription does not permit" not in result.stdout
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT body FROM sip_book_receipts").fetchall() == [(response,)]


def test_book_reconciles_seal_boundary_duplicates_bad_tapes_and_body_tampering(tmp_path):
    ledger = SIPBookReceiptStore(tmp_path / "quotes.sqlite3")
    before = packet(dt(6, 21, 0, 3), requested=dt(6, 21, 0, 1))
    late_old_price = packet(dt(6, 21, 0, 2), requested=dt(6, 21, 0, 4), received=dt(6, 21, 0, 5))
    valid = packet(dt(6, 21, 0, 6))
    duplicate = HTTPPacket(200, dt(6, 21, 0, 8), dt(6, 21, 0, 9), valid.content)
    wrong = packet(dt(6, 21, 0, 10), z="N")
    collect(ledger, before, late_old_price, valid, duplicate, wrong)
    start, end, seal = dt(6, 21), dt(6, 21, 1), dt(6, 21, 0, 2)
    captured = ledger.read(mapping(), start, end, sealed_at=seal)
    assert len(captured.receipt_ids) == 5
    assert captured.dispositions == {
        "REQUEST_BEFORE_OR_AT_SEAL": 1,
        "QUOTE_BEFORE_OR_AT_SEAL": 1,
        "DECODED": 1,
        "DUPLICATE_OBSERVATION": 1,
        "US_BOOK_IDENTITY_MISMATCH": 1,
    }
    assert len(captured.points) == 1 and captured.points[0].observed_at == valid.received_at
    with closing(sqlite3.connect(ledger.path)) as db, db:
        db.execute(
            "UPDATE sip_book_receipts SET body = ? WHERE receipt_id = ?",
            (b"{}", captured.receipt_ids[2]),
        )
    with pytest.raises(DataError, match="integrity"):
        ledger.read(mapping(), start, end, sealed_at=seal)


def _tool_archive(*, cutoff, capture_at=None, ids=(), points=()):
    return USShadowArchive(
        mapping=mapping(),
        evidence="RECEIVED",
        capture_started_at=capture_at or dt(7, 20),
        cutoff=cutoff,
        calendar_version=load_calendar(subject(), MONDAY, TUESDAY).version,
        bar_timeframe="15m",
        price_snapshot_ids=ids,
        book_observations=points,
    )


def _source(value, receipt_at, *, changed=False):
    calendar = load_calendar(subject(), MONDAY, TUESDAY)
    closed = dt(8, 20)
    bar = Bar(
        start_at=dt(8, 19, 45),
        end_at=closed,
        available_at=closed + timedelta(minutes=20),
        session_date=TUESDAY,
        observed_at=receipt_at,
        open=100,
        high=max(value, 100),
        low=min(value, 100),
        close=value,
        volume=45,
        source_revision="correction" if changed else "",
    )
    return MarketDataBundle(
        instrument=subject(),
        timeframe="15m",
        as_of=receipt_at,
        bars=(bar,),
        raw_bars=(bar,),
        sessions=calendar.dates,
        expected_bar_starts=(bar.start_at,),
        provenance=Provenance(
            provider="alpaca",
            feed="sip",
            adjustment="provider_all",
            price_coordinate_id="fixture-price",
            basis_date=TUESDAY,
            session_profile=subject().us_equity_calendar,
            calendar_version=calendar.version,
            parser_version=EXTENDED_MINUTE_PARSER_VERSION,
            fetched_at=receipt_at,
            requested_start=TUESDAY,
            requested_end=TUESDAY,
            provider_adjustment_generation="a" * 64,
        ),
    )


def test_raw_tool_prices_keep_first_receipt_and_disclose_later_revision(tmp_path):
    store = SnapshotStore(tmp_path / "snapshots")
    original = _source(100, dt(8, 20, 21))
    duplicate = _source(100, dt(8, 20, 22))
    correction = _source(101, dt(8, 20, 23), changed=True)
    ids = tuple(store.save(row) for row in (correction, duplicate, original))
    archive = _tool_archive(cutoff=dt(8, 20, 30), ids=ids)
    before = read_shadow_prices(archive, store, dt(7, 20), dt(8, 20, 22), sealed_at=dt(7, 19))
    after = read_shadow_prices(archive, store, dt(7, 20), archive.cutoff, sealed_at=dt(7, 19))
    assert before.bars == after.bars and before.revisions == 0 and after.revisions == 1
    assert (
        len(after.bars) == 1
        and after.bars[0].close == 100
        and after.bars[0].observed_at == dt(8, 20, 21)
    )
    changed = correction.model_copy(
        update={"instrument": subject().model_copy(update={"instrument_id": "alpaca:other"})}
    )
    with pytest.raises(InputError, match="does not match"):
        read_shadow_prices(
            _tool_archive(cutoff=archive.cutoff, ids=(store.save(changed),)),
            store,
            dt(7, 20),
            archive.cutoff,
            sealed_at=dt(7, 19),
        )


def test_phase_coverage_includes_empty_bins_and_counts_sides_under_receipt_time(tmp_path):
    ledger = SIPBookReceiptStore(tmp_path / "quotes.sqlite3")
    start, end = dt(7, 21, 0, 10), dt(7, 21, 3, 25)
    collect(
        ledger,
        packet(dt(7, 21, 0, 59), received=dt(7, 21, 1, 1), size=(125, 0)),
        packet(dt(7, 21, 1, 2), size=(0, 200)),
        packet(dt(7, 21, 2, 3), size=(125, 0)),
        packet(dt(7, 21, 3, 3)),
    )
    rows = ledger.read(mapping(), start, end, sealed_at=dt(7, 20)).points
    tape = prepare_shadow_tape(
        _tool_archive(cutoff=end, capture_at=start, points=rows),
        USShadowClock(allowed_phases=("OVERNIGHT",), max_quote_age_seconds=4),
        MONDAY,
        TUESDAY,
    )
    assert quote_bin_coverage(tape, start, end, 60) == {
        "OVERNIGHT": {"expected": 2, "bid": 2, "ask": 1, "both": 1}
    }


def test_shadow_forward_uses_raw_store_instead_of_received_label_and_keeps_empty_issuance_grid(
    tmp_path,
):
    ledger = SIPBookReceiptStore(tmp_path / "quotes.sqlite3")
    collect(ledger, packet(dt(7, 21, 1)), packet(dt(7, 21, 2), status=403))
    market = SnapshotStore(tmp_path / "snapshots")
    price_id = market.save(_source(100, dt(8, 20, 21)))
    archive = _tool_archive(cutoff=dt(8, 20, 30), ids=(price_id,))
    tool_path = tmp_path / "tool.json"
    tool_path.write_text(archive.model_dump_json())
    reports = tmp_path / "reports"
    reports.mkdir()
    protocol = USShadowProtocol(
        mode="FORWARD",
        mapping=mapping(),
        index_feed="sip",
        index_adjustment="provider_all",
        tool_first_session=MONDAY,
        tool_last_session=TUESDAY,
        tool_calendar_version=archive.calendar_version,
        clock=USShadowClock(allowed_phases=("OVERNIGHT",), max_quote_age_seconds=2),
        analysis_config_hash="a" * 64,
        guidance_policy_hash="b" * 64,
        settings=ExecutionPolicy(
            capital=1000,
            quantity=3,
            risk_budget=200,
            max_entry_price=101,
            stop_pct="0.1",
            target_pct="0.2",
            max_open_participation=1,
        ),
        rules=(
            FeeSchedule(
                version="fixture", effective_from=MONDAY, tick="0.01", lot=1, sell_lag_sessions=0
            ),
        ),
        grid=(
            IssuanceSlot(
                session=MONDAY,
                cutoff=dt(7, 20),
                issue_by=dt(7, 20, 5),
                label_by=dt(8, 20, 30),
                split="HOLDOUT",
            ),
        ),
        experiment_attempts=("fixture",),
    )
    protocol_file = tmp_path / "protocol.json"
    protocol_file.write_text(protocol.model_dump_json())
    sealed_at = dt(7, 19, 59)
    seal_trading_protocol(protocol_file, tmp_path / "seal", now=sealed_at)
    seal = tmp_path / "seal" / "seal.json"
    opts = dict(
        report_directory=reports,
        snapshot_directory=market.root,
        tool_archive_path=tool_path,
        seal_path=seal,
        now=dt(8, 20, 31),
    )
    claimed = ledger.read(
        mapping(), archive.capture_started_at, archive.cutoff, sealed_at=sealed_at
    ).points
    tool_path.write_text(
        archive.model_copy(update={"book_observations": claimed}).model_dump_json()
    )
    missing = evaluate_index_trading(protocol_file, tmp_path / "missing", **opts)
    assert missing["tool_receipt_audit"]["declared_book_points"] == 1
    assert missing["tool_receipt_audit"]["verified_book_points"] == 0
    assert "BOOK_SOURCE_ATTESTATION_PENDING" in missing["splits"]["HOLDOUT"]["reasons"]
    tool_path.write_text(archive.model_dump_json())
    resolved = evaluate_index_trading(
        protocol_file, tmp_path / "verified", quote_receipt_path=ledger.path, **opts
    )
    assert resolved["issuance_counts"] == {"MISSED": 1}
    assert resolved["tool_receipt_audit"]["verified_book_points"] == 1
    assert resolved["tool_receipt_audit"]["book_dispositions"] == {"DECODED": 1, "HTTP_403": 1}
    assert resolved["tool_receipt_audit"]["verified_price_bars"] == 1
    split = resolved["splits"]["HOLDOUT"]
    assert split["quote_phase_coverage"] == {
        "OVERNIGHT": {"expected": 420, "bid": 1, "ask": 1, "both": 1}
    }
    assert (
        "INCOMPLETE_ISSUANCE_OR_TOOL_EVIDENCE" in split["reasons"]
        and resolved["status"] == "INSUFFICIENT_EVIDENCE"
    )
    result_dir = tmp_path / "verified"
    matrix = support_matrix(at=opts["now"], us23h_shadow_result=result_dir, us23h_shadow_seal=seal)[
        "us23h"
    ]
    witness = matrix["research"]["execution_result"]
    assert matrix["account_and_forward"]["status"] == "NOT_LINKED"
    assert witness["scope"] == "OTHER_FORWARD_RESULT"
    assert witness["reported_result"] == "INSUFFICIENT_EVIDENCE"
    assert witness["receipt_audit"]["verified_book_points"] == 1
    assert witness["operational_approval"] == "NOT_GRANTED"
    with pytest.raises(InputError, match="original execution seal"):
        support_matrix(at=opts["now"], us23h_shadow_result=result_dir)
    readback = CliRunner().invoke(
        cli.app,
        [
            "support-matrix",
            "--json",
            "--at",
            opts["now"].isoformat(),
            "--us23h-shadow-result",
            str(result_dir),
            "--us23h-shadow-seal",
            str(seal),
        ],
    )
    assert readback.exit_code == 0
    assert json.loads(readback.stdout)["us23h"]["research"]["execution_result"] == witness
    path = result_dir / "books.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(InputError, match="digest differs for books.json"):
        support_matrix(at=opts["now"], us23h_shadow_result=result_dir, us23h_shadow_seal=seal)
    forged = claimed[0].model_copy(update={"ask_size": 1500})
    tool_path.write_text(
        archive.model_copy(update={"book_observations": (forged,)}).model_dump_json()
    )
    with pytest.raises(InputError, match="differs from the sealed raw receipt universe"):
        evaluate_index_trading(
            protocol_file, tmp_path / "forged", quote_receipt_path=ledger.path, **opts
        )
