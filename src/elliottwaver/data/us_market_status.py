"""Capture and reconstruct SIP halt evidence without assuming continuous availability."""

import json
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from itertools import groupby
from pathlib import Path
from time import monotonic
from uuid import uuid4

from pydantic import ValidationError

from elliottwaver.config import DataConfig, alpaca_credentials
from elliottwaver.data.us_market_evidence import _clock_key, listing_sip
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import (
    US_SIP_STATUS_ACTIONS,
    Instrument,
    NoTradeInterval,
    USHaltInterval,
    USHaltUpdate,
    USStatusFeed,
)
from elliottwaver.util import canonical_json, digest


def decode_sip_status(
    instrument: Instrument,
    row: dict,
    observed: datetime,
    capture_id: str,
    *,
    feed: USStatusFeed = "sip",
) -> USHaltUpdate | None:
    _, tape = listing_sip(instrument)
    if row.get("T") != "s" or row.get("S") != instrument.provider_symbol or row.get("z") != tape:
        return None
    code = row.get("sc")
    action = US_SIP_STATUS_ACTIONS[tape].get(code) if isinstance(code, str) else None
    if action is None:
        return None
    try:
        return USHaltUpdate(
            symbol=instrument.canonical_symbol,
            asset_id=instrument.instrument_id,
            capture_id=capture_id,
            feed=feed,
            tape=tape,
            action=action,
            status_code=code,
            reason_code=row["rc"],
            # This source publishes only an action timestamp, not a separate schedule.
            announced_at=row["t"],
            effective_at=row["t"],
            observed_at=observed,
            receipt_sha256=digest(["alpaca-sip-status-v2", feed, row]),
        )
    except (ValidationError, KeyError) as exc:
        raise SourceError("US_SIP_STATUS_UNVERIFIED: malformed status message") from exc


def paired_halts(rows: Iterable[USHaltUpdate]) -> tuple[USHaltInterval, ...]:
    def scope(row):
        return row.asset_id, row.symbol, row.tape, row.feed, row.capture_id

    output = []
    ordered = sorted(rows, key=lambda row: (*scope(row), row.effective_at, row.observed_at))
    for _, capture in groupby(ordered, key=scope):
        opened = None
        for _, tied in groupby(capture, key=lambda row: row.effective_at):
            updates = tuple(tied)
            if len({row.action for row in updates}) > 1:
                # At a conflicting timestamp no unique close of an interval is proven.
                opened = None
                continue
            row = min(updates, key=lambda item: (item.observed_at, item.evidence_id))
            if row.action == "HALT":
                opened = opened or row
            elif row.action == "RESUME" and opened is not None:
                output.append(USHaltInterval(halt=opened, resume=row))
                opened = None
            # Quotation-only messages are intentionally not treated as a resumption.
    return tuple(sorted(output, key=lambda row: (row.halt.effective_at, row.evidence_id)))


def halt_minute_coverage(
    grid: dict[datetime, tuple[date, datetime]],
    priced_starts: set[datetime],
    halts: tuple[USHaltInterval, ...],
    delay: timedelta,
) -> tuple[NoTradeInterval, ...]:
    confirmed = tuple(halt for halt in halts if halt.halt.sip_wide_stop)
    if not confirmed:
        return ()
    rows = []
    for opened, (day, closed) in grid.items():
        candidates = [
            halt
            for halt in confirmed
            if halt.halt.effective_at <= opened < closed <= halt.resume.effective_at
        ]
        if not candidates:
            continue
        if opened in priced_starts:
            raise DataError(f"US_23H_HALT_PRICE_CONFLICT: SIP returned a priced minute at {opened}")
        proof = min(candidates, key=lambda halt: (halt.known_at, halt.evidence_id))
        rows.append(
            NoTradeInterval(
                start_at=opened,
                end_at=closed,
                session_date=day,
                available_at=closed + delay,
                observed_at=proof.known_at,
                receipt_sha256=proof.evidence_id,
                halt_evidence_ids=(proof.evidence_id,),
            )
        )
    return tuple(rows)


class USStatusStore:
    def __init__(self, root: Path):
        self.path = root / "us-status.sqlite3"

    def append(self, rows: Iterable[USHaltUpdate]) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS status_updates (
                       evidence_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL,
                       effective_at TEXT NOT NULL, observed_at TEXT NOT NULL, payload TEXT NOT NULL
                   )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS status_updates_scope "
                "ON status_updates (asset_id, effective_at, observed_at)"
            )
            before = db.total_changes
            db.executemany(
                "INSERT OR IGNORE INTO status_updates VALUES (?, ?, ?, ?, ?)",
                (
                    (
                        row.evidence_id,
                        row.asset_id,
                        _clock_key(row.effective_at),
                        _clock_key(row.observed_at),
                        canonical_json(row),
                    )
                    for row in rows
                ),
            )
            return db.total_changes - before

    def intervals(
        self,
        instrument: Instrument,
        start: datetime,
        as_of: datetime,
        *,
        observed_by: datetime,
    ) -> tuple[USHaltInterval, ...]:
        if not self.path.is_file():
            return ()
        try:
            with closing(sqlite3.connect(self.path, timeout=5)) as db:
                records = db.execute(
                    """SELECT evidence_id, effective_at, observed_at, payload FROM status_updates
                       WHERE asset_id=? AND effective_at<=? AND observed_at<=?""",
                    (instrument.instrument_id, _clock_key(as_of), _clock_key(observed_by)),
                ).fetchall()
            rows = tuple(USHaltUpdate.model_validate_json(record[3]) for record in records)
            if any(
                row.evidence_id != key
                or row.symbol != instrument.canonical_symbol
                or row.asset_id != instrument.instrument_id
                or _clock_key(row.effective_at) != effective
                or _clock_key(row.observed_at) != observed
                for row, (key, effective, observed, _) in zip(rows, records, strict=True)
            ):
                raise DataError("US_SIP_STATUS_MISMATCH: status evidence does not match its index")
            return tuple(row for row in paired_halts(rows) if row.resume.effective_at > start)
        except (sqlite3.Error, ValidationError) as exc:
            raise DataError(
                "US_SIP_STATUS_UNREADABLE: unable to read market status evidence"
            ) from exc


def capture_sip_status(
    instrument: Instrument,
    store: USStatusStore,
    config: DataConfig,
    *,
    seconds: int,
    feed: USStatusFeed = "sip",
    connect: Callable | None = None,
) -> dict:
    """Capture one symbol for a bounded interval, keeping receipts as messages arrive."""
    listing_sip(instrument)
    if not 1 <= seconds <= 3600:
        raise DataError("Status capture duration must be between one second and one hour")
    if feed not in {"sip", "delayed_sip"}:
        raise DataError("Status capture requires an explicit SIP feed")
    try:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect as open_socket
    except ImportError as exc:
        raise SourceError("Install the US dependencies to capture SIP status") from exc

    key, secret = alpaca_credentials()
    capture_id = uuid4().hex
    open_timeout = min(seconds, config.request_timeout_seconds)
    connect = connect or open_socket
    deadline = monotonic() + seconds
    subscribed = False
    added = 0

    def receive(ws):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        raw = ws.recv(timeout=remaining)
        observed = datetime.now(UTC)
        rows = json.loads(raw)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise SourceError("US_SIP_STATUS_UNVERIFIED: malformed stream frame")
        if error := next((row for row in rows if row.get("T") == "error"), None):
            code = error.get("code")
            label = str(code) if type(code) is int else "unknown"
            raise SourceError(f"US_SIP_STATUS_REFUSED: error {label}")
        return rows, observed

    try:
        with connect(
            f"wss://stream.data.alpaca.markets/v2/{feed}",
            open_timeout=open_timeout,
            close_timeout=2,
        ) as ws:
            hello, _ = receive(ws)
            if not any(
                row.get("T") == "success" and row.get("msg") == "connected" for row in hello
            ):
                raise SourceError("US_SIP_STATUS_UNVERIFIED: missing stream greeting")
            ws.send(
                json.dumps(
                    {
                        "action": "auth",
                        "key": key.get_secret_value(),
                        "secret": secret.get_secret_value(),
                    }
                )
            )
            auth, _ = receive(ws)
            if not any(
                row.get("T") == "success" and row.get("msg") == "authenticated" for row in auth
            ):
                raise SourceError("US_SIP_STATUS_REFUSED: missing authentication receipt")
            ws.send(json.dumps({"action": "subscribe", "statuses": [instrument.provider_symbol]}))
            while not subscribed:
                rows, received = receive(ws)
                subscribed = any(
                    row.get("T") == "subscription"
                    and isinstance(row.get("statuses"), list)
                    and instrument.provider_symbol in row["statuses"]
                    for row in rows
                )
            while True:
                batch = tuple(
                    event
                    for row in rows
                    if (
                        event := decode_sip_status(instrument, row, received, capture_id, feed=feed)
                    )
                    is not None
                )
                if batch:
                    added += store.append(batch)
                rows, received = receive(ws)
    except TimeoutError as exc:
        if not subscribed:
            raise SourceError("US_SIP_STATUS_TIMEOUT: subscription was not confirmed") from exc
        return {
            "capture_id": capture_id,
            "feed": feed,
            "subscription_confirmed": True,
            "updates": added,
        }
    except (WebSocketException, OSError, ValueError) as exc:
        raise SourceError(
            "US_SIP_STATUS_DISCONNECTED: previously archived updates remain readable"
        ) from exc
