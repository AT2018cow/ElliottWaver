"""Durable decision inputs for comparison and settlement after normal report expiry."""

import json
import sqlite3
import zlib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from elliottwaver.errors import DataError
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import Contract, Instrument
from elliottwaver.schemas.outlook import OutlookDirection
from elliottwaver.schemas.wave import LevelCondition, PriceZone, WaveScenario
from elliottwaver.util import canonical_json, digest
from elliottwaver.visualization.brief_formatter import (
    ISSUANCE_FILE,
    read_brief_report,
    read_issuance,
)


class SettlementTerms(Contract):
    scenario_id: str
    conditions: tuple[LevelCondition, ...]
    target_zones: tuple[PriceZone, ...]
    next_leg_bias: OutlookDirection


@dataclass(frozen=True)
class ComparisonInput:
    """Only the first scenario is consulted by the structure comparison."""

    instrument: Instrument
    scenarios: tuple[WaveScenario | SettlementTerms, ...]


@dataclass(frozen=True)
class DecisionRecord:
    brief: Brief
    comparison: ComparisonInput
    readable_at: datetime | None


def register_expiry(history, folder: Path):
    """Persist the signed business fields, not presentation files or analysis exports."""
    folder = folder.resolve()
    b, result = read_brief_report(folder)
    visible = read_issuance(folder, b)
    record = json.loads((folder / "brief.json").read_bytes())
    record.pop("generated_at", None)
    record.pop("brief_digest")
    primary = next(
        (r for r in result.scenarios if b.cards and r.scenario_id == b.cards[0].scenario_id), None
    )
    additional = [
        SettlementTerms(
            scenario_id=r.scenario_id,
            conditions=r.conditions,
            target_zones=r.target_zones,
            next_leg_bias=r.next_leg_bias,
        )
        for r in result.scenarios
        if r is not primary and any(card.scenario_id == r.scenario_id for card in b.cards)
    ]
    payload = dict(
        decision=record,
        generated=b.generated_at,
        primary=primary,
        instrument=result.instrument,
        additional=additional,
        receipt=(json.loads((folder / ISSUANCE_FILE).read_bytes()) if visible else None),
    )
    encoded = canonical_json(payload)
    with history.publication_transaction() as db:
        owner = db.execute(
            "SELECT report_path FROM briefs WHERE brief_digest=?", (b.brief_digest,)
        ).fetchone()
        if not owner:
            raise DataError("当前历史库未登记该简报")
        if Path(owner[0]) != folder:
            # A verified presentation has the same original receipt, not a new issuance.
            manifest = json.loads((folder / "manifest.json").read_bytes())
            if (
                "issued_manifest" not in manifest
                or not visible
                or (business_receipt(history.root, Path(owner[0]), b) != visible)
            ):
                raise DataError("简报路径与当前历史库登记不符")
        db.execute("""CREATE TABLE IF NOT EXISTS expired_decisions (
            report_path TEXT PRIMARY KEY, brief_digest TEXT NOT NULL, payload BLOB NOT NULL,
            checksum TEXT NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS retired_digest ON expired_decisions(brief_digest)")
        db.execute(
            "INSERT OR IGNORE INTO expired_decisions VALUES (?,?,?,?)",
            (str(folder), b.brief_digest, zlib.compress(encoded.encode(), 6), digest(encoded)),
        )
        saved = _read(db, folder, b.brief_digest)
        if not saved or saved.brief != b or saved.readable_at != visible:
            raise DataError("retained decision did not reproduce the original terms")
    return b.brief_digest


def _read(db, folder, identity):
    row = db.execute(
        "SELECT brief_digest,payload,checksum FROM expired_decisions WHERE report_path=?",
        (str(folder.resolve()),),
    ).fetchone()
    if not row:
        return None
    try:
        key, blob, checksum = row
        encoded = zlib.decompress(blob).decode()
        payload = json.loads(encoded)
        obj = payload["decision"]
        if digest(encoded) != checksum or digest(obj) != key or (identity and identity != key):
            raise ValueError("expired decision mismatch")
        brief = Brief.model_validate(dict(obj, brief_digest=key, generated_at=payload["generated"]))
        receipt = payload["receipt"]
        visible = None
        if receipt:
            check = receipt.pop("receipt_sha256")
            if digest(receipt) != check or receipt["brief_digest"] != key or brief.mode != "LIVE":
                raise ValueError("expired decision receipt mismatch")
            visible = datetime.fromisoformat(receipt["readable_at"])
            if visible.utcoffset() is None:
                raise ValueError("invalid receipt clock")
        elif brief.issuance_required:
            raise ValueError("missing original receipt")
        rows = (WaveScenario.model_validate(payload["primary"]),) if payload["primary"] else ()
        if rows and rows[0].scenario_id != brief.cards[0].scenario_id:
            raise ValueError("wrong comparison input")
        rows += tuple(SettlementTerms.model_validate(t) for t in payload["additional"])
        return DecisionRecord(
            brief, ComparisonInput(Instrument.model_validate(payload["instrument"]), rows), visible
        )
    except (TypeError, ValueError, KeyError, zlib.error, IndexError) as e:
        raise DataError("已到期的分析记录无法校验") from e


def expired_record(root, folder, identity=None):
    if folder.exists():
        return None
    history = root / "history.sqlite3"
    if not history.exists():
        return None
    with closing(sqlite3.connect(history.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='expired_decisions'"
        ).fetchone():
            return None
        return _read(db, folder, identity)


def business_receipt(root, path, brief):
    record = expired_record(root, path, brief.brief_digest)
    return record.readable_at if record else read_issuance(path, brief)


def business_report(root, path, *, expected_digest=None):
    record = expired_record(root, path, expected_digest)
    if record:
        return record.brief, record.comparison
    return read_brief_report(path, expected_digest=expected_digest)
