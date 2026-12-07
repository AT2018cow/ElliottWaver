"""Source- and receipt-bound U.S. equity evidence, distinct from price candles."""

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import Instrument, USOfficialClose
from elliottwaver.util import canonical_json, digest

_LISTING_SIP = {
    "AMEX": ("A", "B"),
    "ARCA": ("P", "B"),
    "NYSEARCA": ("P", "B"),
    "BATS": ("Z", "B"),
    "NYSE": ("N", "A"),
    "NASDAQ": ("Q", "C"),
}
CloseState = Literal["AVAILABLE", "CONFLICT", "UNVERIFIED"]


def listing_sip(instrument: Instrument) -> tuple[str, str]:
    venue = _LISTING_SIP.get(instrument.exchange)
    if (
        instrument.market != "US"
        or instrument.asset_type != "EQUITY"
        or not instrument.identity_verified
        or not instrument.instrument_id.startswith("alpaca:")
        or venue is None
    ):
        raise DataError("US_OFFICIAL_CLOSE_LISTING_UNVERIFIED: primary listing source is unknown")
    return venue


def sip_close_print(
    instrument: Instrument,
    day: date,
    core_close: datetime,
    row: dict,
    received_at: datetime,
) -> USOfficialClose | None:
    venue, tape = listing_sip(instrument)
    if row.get("x") != venue or row.get("z") != tape:
        return None
    conditions = row.get("c")
    if not isinstance(conditions, list) or not {"M", "9"}.intersection(
        condition for condition in conditions if isinstance(condition, str)
    ):
        return None
    try:
        if not all(isinstance(condition, str) for condition in conditions):
            raise ValueError("malformed sale conditions")
        # Do not admit a historical trade with conflicting extended, reference or
        # out-of-sequence flags as an official listing close. Keep a known close
        # correction explicit rather than treating ordinary closing trades as M.
        if set(conditions) - {"@", "M", "9"}:
            raise ValueError("unverified official close sale conditions")
        return USOfficialClose(
            symbol=instrument.canonical_symbol,
            asset_id=instrument.instrument_id,
            session_date=day,
            core_close_at=core_close,
            source_at=row["t"],
            observed_at=received_at,
            listing_exchange=instrument.exchange,
            venue=venue,
            tape=tape,
            condition="9" if "9" in conditions else "M",
            trade_id=row["i"],
            price=row["p"],
            receipt_sha256=digest(["alpaca-sip-listing-close-v1", instrument.instrument_id, row]),
        )
    except (ValueError, KeyError) as exc:
        raise SourceError("US_OFFICIAL_CLOSE_UNVERIFIED: malformed listing-market print") from exc


def select_official_close(
    rows: Iterable[USOfficialClose],
    day: date,
    as_of: datetime,
    *,
    observed_by: datetime,
) -> tuple[CloseState, USOfficialClose | None]:
    visible = tuple(
        row
        for row in rows
        if row.session_date == day and row.source_at <= as_of and row.observed_at <= observed_by
    )
    if not visible:
        return "UNVERIFIED", None
    corrections = [row for row in visible if row.condition == "9"]
    if corrections:
        # Only an explicit correction can supersede a different official price.
        newest = max(row.source_at for row in corrections)
        eligible = [row for row in corrections if row.source_at == newest]
    else:
        eligible = visible
    if len({row.price for row in eligible}) > 1:
        return "CONFLICT", None
    return "AVAILABLE", min(eligible, key=lambda row: (row.observed_at, row.evidence_id))


class USMarketEvidenceStore:
    """Deduplicate verified source messages without dropping first actual receipts."""

    def __init__(self, root: Path):
        self.path = root / "us-market-evidence.sqlite3"

    def save_closes(self, rows: Iterable[USOfficialClose]) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS official_closes (
                       evidence_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL,
                       session_date TEXT NOT NULL, source_at TEXT NOT NULL,
                       observed_at TEXT NOT NULL, payload TEXT NOT NULL
                   )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS official_closes_scope "
                "ON official_closes (asset_id, session_date, source_at, observed_at)"
            )
            before = db.total_changes
            db.executemany(
                """INSERT INTO official_closes VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(evidence_id) DO UPDATE SET
                     observed_at = excluded.observed_at, payload = excluded.payload
                   WHERE excluded.observed_at < official_closes.observed_at""",
                (
                    (
                        row.evidence_id,
                        row.asset_id,
                        row.session_date.isoformat(),
                        _clock_key(row.source_at),
                        _clock_key(row.observed_at),
                        canonical_json(row),
                    )
                    for row in rows
                ),
            )
            return db.total_changes - before

    def closes(
        self, instrument: Instrument, start: date, end: date, as_of: datetime
    ) -> tuple[USOfficialClose, ...]:
        if not self.path.is_file():
            return ()
        try:
            with closing(sqlite3.connect(self.path, timeout=5)) as db:
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='official_closes'"
                ).fetchone():
                    return ()
                rows = db.execute(
                    """SELECT evidence_id, source_at, observed_at, payload FROM official_closes
                       WHERE asset_id=? AND session_date BETWEEN ? AND ? AND source_at<=?
                       ORDER BY session_date, source_at, evidence_id""",
                    (
                        instrument.instrument_id,
                        start.isoformat(),
                        end.isoformat(),
                        _clock_key(as_of),
                    ),
                ).fetchall()
            closes = tuple(USOfficialClose.model_validate_json(row[3]) for row in rows)
            if any(
                row.evidence_id != expected
                or _clock_key(row.source_at) != source
                or _clock_key(row.observed_at) != observed
                or row.symbol != instrument.canonical_symbol
                or row.asset_id != instrument.instrument_id
                or row.listing_exchange != instrument.exchange
                or row.source_at > as_of
                or not start <= row.session_date <= end
                for row, (expected, source, observed, _) in zip(closes, rows, strict=True)
            ):
                raise DataError("US_OFFICIAL_CLOSE_MISMATCH: evidence does not match the series")
            return closes
        except (sqlite3.Error, ValidationError) as exc:
            raise DataError("US_OFFICIAL_CLOSE_UNREADABLE: unable to read close evidence") from exc


def _clock_key(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="microseconds")
