"""Append-only, receipt-versioned VIX minute, boundary and daily evidence."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal

from elliottwaver.data.calendar import Session
from elliottwaver.data.periods import intraday_windows
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import Bar, NativeIndexBoundaryPoint
from elliottwaver.util import canonical_json, digest

Lane = Literal["1m", "1d", "edge"]
Payload = Bar | NativeIndexBoundaryPoint


@dataclass(frozen=True)
class IndexObservation:
    lane: Lane
    day: date
    slot: datetime
    fingerprint: str
    value: Payload | None

    @property
    def key(self) -> tuple[Lane, datetime]:
        return self.lane, self.slot


def overlay(
    retained: dict[tuple[Lane, datetime], IndexObservation], incoming: tuple[IndexObservation, ...]
) -> tuple[IndexObservation, ...]:
    """Keep first receipts; only a row supplied by the source can revise its slot."""
    changed = []
    for row in incoming:
        prior = retained.get(row.key)
        if prior is None or prior.fingerprint != row.fingerprint:
            retained[row.key] = row
            changed.append(row)
    return tuple(changed)


def close_observations(
    minutes: dict[tuple[Lane, datetime], IndexObservation],
    sessions: tuple[Session, ...],
    *,
    through: datetime,
    delay: timedelta,
) -> tuple[IndexObservation, ...]:
    result = []
    for session in sessions:
        due = session.close_at + delay
        if due > through:
            continue
        slots = [minutes.get(("1m", start)) for start, _ in intraday_windows(session, 1)]
        bars = [row.value for row in slots if row is not None and isinstance(row.value, Bar)]
        if len(bars) != len(slots):
            result.append(IndexObservation("1d", session.date, session.open_at, "missing", None))
            continue
        fingerprint = digest([bar.bar_id for bar in bars])
        result.append(
            IndexObservation(
                "1d",
                session.date,
                session.open_at,
                fingerprint,
                Bar(
                    start_at=session.open_at,
                    end_at=session.close_at,
                    session_date=session.date,
                    open=bars[0].open,
                    high=max(bar.high for bar in bars),
                    low=min(bar.low for bar in bars),
                    close=bars[-1].close,
                    volume=None,
                    available_at=max(due, max(bar.usable_at for bar in bars)),
                    observed_at=max(bar.observed_at for bar in bars),
                    source_revision=fingerprint,
                ),
            )
        )
    return tuple(result)


class NativeIndexEvidence:
    def __init__(self, root: Path, identity: str):
        self.path = root / "native-index-evidence.sqlite3"
        self.identity = identity
        root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS native_index_observations (
                    receipt INTEGER PRIMARY KEY,
                    identity TEXT NOT NULL,
                    lane TEXT NOT NULL,
                    day TEXT NOT NULL,
                    slot TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    payload TEXT,
                    received_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS native_index_by_day
                ON native_index_observations(identity, lane, day, slot, receipt)
            """)

    def _read(self, db, lanes, start, end, known_by):
        placeholders = ",".join("?" for _ in lanes)
        rows = db.execute(
            f"""
            SELECT lane, day, slot, fingerprint, payload, received_at
            FROM native_index_observations
            WHERE receipt IN (
                SELECT MAX(receipt) FROM native_index_observations
                WHERE identity = ? AND lane IN ({placeholders}) AND day BETWEEN ? AND ?
                  AND (? IS NULL OR received_at <= ?)
                GROUP BY lane, day, slot
            )
            ORDER BY slot, lane
            """,
            (self.identity, *lanes, start.isoformat(), end.isoformat(), known_by, known_by),
        )
        records = {}
        for lane, day, slot, fingerprint, body, received in rows:
            model = NativeIndexBoundaryPoint if lane == "edge" else Bar
            row = IndexObservation(
                lane,
                date.fromisoformat(day),
                datetime.fromisoformat(slot),
                fingerprint,
                model.model_validate_json(body) if body is not None else None,
            )
            if row.value is None:
                consistent = row.fingerprint == "missing"
            else:
                point = isinstance(row.value, NativeIndexBoundaryPoint)
                observed_slot = row.value.source_at if point else row.value.start_at
                revision = row.value.row_sha256 if point else row.value.source_revision
                consistent = (
                    observed_slot == row.slot
                    and row.value.session_date == row.day
                    and revision == row.fingerprint
                    and row.value.observed_at <= datetime.fromisoformat(received)
                )
            if not consistent:
                raise DataError("NATIVE_INDEX_LEDGER_INVALID: payload does not match its receipt")
            records[row.key] = row
        return records

    def read(
        self, lanes: tuple[Lane, ...], start: date, end: date, *, known_by: datetime | None = None
    ) -> dict[tuple[Lane, datetime], IndexObservation]:
        with closing(sqlite3.connect(self.path)) as db:
            cutoff = known_by.astimezone(UTC).isoformat() if known_by is not None else None
            return self._read(db, lanes, start, end, cutoff)

    def record(
        self,
        observations: tuple[IndexObservation, ...],
        sessions: tuple[Session, ...],
        *,
        received_at: datetime,
        market_cutoff: datetime,
        delay: timedelta,
    ) -> None:
        if not observations:
            return
        days = {row.day for row in observations}
        stamp = received_at.astimezone(UTC).isoformat()
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute(
                "SELECT received_at FROM native_index_observations WHERE identity=? ORDER BY receipt DESC LIMIT 1",
                (self.identity,),
            ).fetchone()
            if last is not None and stamp < last[0]:
                raise ValueError("native index receipt clock moved backwards")
            old = self._read(db, ("1m", "edge", "1d"), min(days), max(days), None)
            changed = overlay(old, observations)
            # Even an unchanged final minute can make a day due on this scan.
            projected = close_observations(
                old,
                tuple(session for session in sessions if session.date in days),
                through=market_cutoff,
                delay=delay,
            )
            daily = overlay(
                old, tuple(row for row in projected if row.value is not None or row.key in old)
            )
            db.executemany(
                """
                INSERT INTO native_index_observations
                (identity, lane, day, slot, fingerprint, payload, received_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        self.identity,
                        row.lane,
                        row.day.isoformat(),
                        row.slot.isoformat(),
                        row.fingerprint,
                        canonical_json(row.value) if row.value is not None else None,
                        stamp,
                    )
                    for row in (*changed, *daily)
                ),
            )
