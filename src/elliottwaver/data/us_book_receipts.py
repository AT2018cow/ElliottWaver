"""Local append-only raw SIP quote receipts and deterministic evidence lookup."""

import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import sleep
from typing import Literal
from urllib.parse import quote
from uuid import uuid4

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from elliottwaver.data.http import HTTPPacket
from elliottwaver.data.us_market_evidence import _clock_key
from elliottwaver.data.us_shadow_quotes import SIP_LATEST_DECODER, decode_sip_latest_quote
from elliottwaver.errors import DataError, InputError, SourceError
from elliottwaver.schemas.index_execution import USShadowMapping, USShadowObservation
from elliottwaver.schemas.market import Contract, Instrument
from elliottwaver.util import canonical_json, digest


def _endpoint(symbol: str) -> str:
    return f"https://data.alpaca.markets/v2/stocks/{quote(symbol, safe='')}/quotes/latest"


class SIPBookReceipt(Contract):
    version: Literal["sip-book-receipt-v1"] = "sip-book-receipt-v1"
    decoder: Literal["alpaca-rest-sip-latest-shares-v1"] = SIP_LATEST_DECODER
    capture_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    ordinal: int = Field(ge=1)
    instrument: Instrument
    endpoint: str
    feed: Literal["sip"] = "sip"
    currency: Literal["USD"] = "USD"
    requested_at: AwareDatetime
    received_at: AwareDatetime
    status: int | None = Field(None, ge=100, le=599)
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def valid_request(self):
        if (
            not self.instrument.identity_verified
            or not self.instrument.us_equity_calendar
            or self.endpoint != _endpoint(self.instrument.provider_symbol)
            or self.requested_at > self.received_at
        ):
            raise ValueError("unverified SIP book request or receipt clock")
        return self


@dataclass(frozen=True, slots=True)
class CapturedBook:
    points: tuple[USShadowObservation, ...]
    receipt_ids: tuple[str, ...]
    dispositions: dict[str, int]


def _disposition(receipt: SIPBookReceipt, body: bytes) -> tuple[str, USShadowObservation | None]:
    if receipt.status is None:
        return "TRANSPORT_UNAVAILABLE", None
    if receipt.status != 200:
        return f"HTTP_{receipt.status}", None
    try:
        point = decode_sip_latest_quote(
            body,
            receipt.instrument,
            receipt.received_at,
            requested_feed=receipt.feed,
        )
    except (DataError, SourceError) as error:
        reason = str(error).partition(":")[0]
        return reason if reason.startswith("US_BOOK_") else "CALENDAR_OR_LISTING_UNVERIFIED", None
    return "DECODED", point


class SIPBookReceiptStore:
    def __init__(self, path: Path):
        self.path = path

    def save(self, receipt: SIPBookReceipt, content: bytes) -> str:
        receipt = SIPBookReceipt.model_validate(receipt)
        receipt_id = digest(receipt)
        if sha256(content).hexdigest() != receipt.content_sha256:
            raise DataError("Raw SIP quote packet differs from its receipt")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS sip_book_receipts (
                       receipt_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL,
                       received_at TEXT NOT NULL, envelope TEXT NOT NULL, body BLOB NOT NULL,
                       capture_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                       UNIQUE(capture_id, ordinal)
                   )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS sip_book_receipt_scope ON sip_book_receipts (asset_id, received_at)"
            )
            db.execute(
                """INSERT INTO sip_book_receipts
                   (receipt_id, asset_id, received_at, envelope, body, capture_id, ordinal)
                   VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(receipt_id) DO NOTHING""",
                (
                    receipt_id,
                    receipt.instrument.instrument_id,
                    _clock_key(receipt.received_at),
                    canonical_json(receipt),
                    content,
                    receipt.capture_id,
                    receipt.ordinal,
                ),
            )
        return receipt_id

    def read(
        self, mapping: USShadowMapping, start: datetime, cutoff: datetime, *, sealed_at: datetime
    ) -> CapturedBook:
        if not self.path.is_file():
            raise InputError(f"SIP book receipt store not found: {self.path}")
        if mapping.tool_feed != "sip":
            raise InputError("The verified exchange-hours tool book requires the sealed SIP feed")
        counts: Counter[str] = Counter()
        points = {}
        receipts = []
        try:
            uri = self.path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                rows = db.execute(
                    """SELECT receipt_id, received_at, envelope, body, capture_id, ordinal
                       FROM sip_book_receipts WHERE asset_id = ? AND received_at BETWEEN ? AND ?
                       ORDER BY received_at, receipt_id""",
                    (mapping.tool_instrument_id, _clock_key(start), _clock_key(cutoff)),
                )
                for receipt_id, received, envelope, body, capture_id, ordinal in rows:
                    receipt = SIPBookReceipt.model_validate_json(envelope)
                    if (
                        receipt_id != digest(receipt)
                        or receipt.content_sha256 != sha256(body).hexdigest()
                        or received != _clock_key(receipt.received_at)
                        or (capture_id, ordinal) != (receipt.capture_id, receipt.ordinal)
                        or receipt.instrument.instrument_id != mapping.tool_instrument_id
                        or receipt.instrument.canonical_symbol != mapping.tool_symbol
                        or receipt.instrument.us_equity_calendar != mapping.tool_profile
                    ):
                        raise DataError(
                            "SIP book receipt integrity or registered tool scope mismatch"
                        )
                    receipts.append(receipt_id)
                    if receipt.requested_at <= sealed_at:
                        counts["REQUEST_BEFORE_OR_AT_SEAL"] += 1
                        continue
                    status, point = _disposition(receipt, body)
                    if point is not None:
                        if point.source_at <= sealed_at:
                            status = "QUOTE_BEFORE_OR_AT_SEAL"
                        elif point.source_at < start:
                            status = "QUOTE_BEFORE_WINDOW"
                        elif point.observation_id in points:
                            status = "DUPLICATE_OBSERVATION"
                        else:
                            points[point.observation_id] = point
                    counts[status] += 1
        except (sqlite3.Error, TypeError, ValidationError) as exc:
            raise DataError("Cannot verify the SIP book receipt store") from exc
        return CapturedBook(
            tuple(
                sorted(
                    points.values(), key=lambda q: (q.observed_at, q.source_at, q.observation_id)
                )
            ),
            tuple(receipts),
            dict(counts),
        )


def capture_sip_book(
    instrument: Instrument,
    store: SIPBookReceiptStore,
    get_packet: Callable[..., HTTPPacket],
    *,
    samples: int = 1,
    every_seconds: float = 1,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    pause: Callable[[float], None] = sleep,
) -> dict:
    if (
        not 1 <= samples <= 60
        or not 0.25 <= every_seconds <= 30
        or (samples - 1) * every_seconds > 120
    ):
        raise InputError("Capture needs 1–60 samples within a 120-second polling span")
    if not instrument.identity_verified or not instrument.us_equity_calendar:
        raise InputError("Capture requires a verified US equity exchange-hours identity")
    capture_id, endpoint = uuid4().hex, _endpoint(instrument.provider_symbol)
    counts: Counter[str] = Counter()
    receipts = []
    for ordinal in range(1, samples + 1):
        started = clock()
        try:
            packet = get_packet(endpoint, {"feed": "sip", "currency": "USD"})
            requested, received, status, body = (
                packet.requested_at,
                packet.received_at,
                packet.status,
                packet.content,
            )
        except SourceError:
            requested, received, status, body = started, clock(), None, b""
        receipt = SIPBookReceipt(
            capture_id=capture_id,
            ordinal=ordinal,
            instrument=instrument,
            endpoint=endpoint,
            requested_at=requested,
            received_at=received,
            status=status,
            content_sha256=sha256(body).hexdigest(),
        )
        receipt_id = store.save(receipt, body)
        disposition, observation = _disposition(receipt, body)
        counts[disposition] += 1
        receipts.append(
            {
                "receipt_id": receipt_id,
                "payload_sha256": receipt.content_sha256,
                "requested_at": requested,
                "received_at": received,
                "http_status": status,
                "disposition": disposition,
                "source_at": observation.source_at if observation else None,
                "phase": observation.phase if observation else None,
            }
        )
        # A definite denial is already a useful permission receipt. No fallback feed.
        if status in {401, 403} or status is None:
            break
        if ordinal < samples:
            pause(every_seconds)
    return {
        "capture_id": capture_id,
        "requested_samples": samples,
        "responses": len(receipts),
        "dispositions": dict(counts),
        "receipts": receipts,
    }
