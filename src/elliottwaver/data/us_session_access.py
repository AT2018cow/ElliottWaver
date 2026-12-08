"""Local, account-scoped authorization of automatic US exchange-hours selection."""

import fcntl
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from hmac import new as keyed_hash
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import AwareDatetime, Field, SecretStr, StrictInt, model_validator

from elliottwaver.data.router import route_symbol, with_us_session
from elliottwaver.errors import DataError, InputError
from elliottwaver.schemas.market import (
    Contract,
    Instrument,
    MarketDataBundle,
    USSessionMode,
    USSIPAccess,
    USSIPClock,
)
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest

if TYPE_CHECKING:
    from elliottwaver.config import Settings

PROFILE = "nyse-arca-23h-v1"
_HASH = r"^[a-f0-9]{64}$"


def alpaca_account_binding(key: SecretStr, secret: SecretStr) -> str:
    """Bind to the credentials that actually authenticated the transport, never store them."""
    return keyed_hash(
        secret.get_secret_value().encode(),
        b"elliottwaver-us23h-market-data-account-v1\0" + key.get_secret_value().encode(),
        sha256,
    ).hexdigest()


def current_alpaca_account() -> str | None:
    from elliottwaver.config import alpaca_credentials

    try:
        return alpaca_account_binding(*alpaca_credentials())
    except InputError:
        return None


def account_evidence_root(root: Path, binding: str | None) -> Path:
    return root / "alpaca-accounts" / binding if binding is not None else root


class USSessionQualification(Contract):
    symbol: str
    instrument_id: str = Field(min_length=1)
    profile: Literal["nyse-arca-23h-v1"] = PROFILE
    feed: Literal["sip"] = "sip"
    adjustment: Literal["provider_all"] = "provider_all"
    account_binding: str = Field(pattern=_HASH)
    nominal_delay_minutes: StrictInt = Field(ge=0, le=120)
    access: USSIPAccess
    verified_day: date
    day_close_at: AwareDatetime
    sealed_at: AwareDatetime
    audited_at: AwareDatetime
    seal_id: str = Field(pattern=_HASH)
    audit_digest: str = Field(pattern=_HASH)
    package_sha256: str = Field(pattern=_HASH)
    witness_snapshot_ids: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def causal_proof(self):
        if not self.sealed_at < self.day_close_at <= self.audited_at or (
            (self.access == "DELAYED_SIP") != (self.nominal_delay_minutes >= 15)
        ):
            raise ValueError("invalid source qualification clock")
        if (
            _symbol(self.symbol) != self.symbol
            or len(self.witness_snapshot_ids) != len(set(self.witness_snapshot_ids))
            or any(
                len(identity) != 64 or any(char not in "0123456789abcdef" for char in identity)
                for identity in self.witness_snapshot_ids
            )
        ):
            raise ValueError(
                "source qualification does not identify its symbol and original snapshots"
            )
        return self

    @property
    def clock(self) -> USSIPClock:
        return USSIPClock(access=self.access, nominal_delay_minutes=self.nominal_delay_minutes)


class AccessChange(Contract):
    action: Literal["QUALIFIED", "ADOPTED", "WITHDRAWN"]
    at: AwareDatetime
    evidence: USSessionQualification | None = None
    reason: str | None = Field(None, max_length=240)

    @model_validator(mode="after")
    def evidence_matches_action(self):
        if (
            (self.action == "QUALIFIED") != (self.evidence is not None)
            or (self.evidence is not None and self.evidence.audited_at > self.at)
            or (self.action == "WITHDRAWN" and not (self.reason or "").strip())
        ):
            raise ValueError("invalid access lifecycle action")
        return self


class AccessLedger(Contract):
    schema_version: Literal["us23h-access-v1"] = "us23h-access-v1"
    symbol: str
    changes: tuple[AccessChange, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def ordered_changes(self):
        when = None
        revoked = None
        current = None
        for item in self.changes:
            if when is not None and item.at < when:
                raise ValueError("access lifecycle out of order")
            when = item.at
            if item.evidence:
                if item.evidence.symbol != self.symbol or (
                    revoked is not None and item.evidence.sealed_at <= revoked
                ):
                    raise ValueError("restoration requires new evidence after withdrawal")
                current = item.evidence
                revoked = None
            elif item.action == "ADOPTED" and (current is None or revoked is not None):
                raise ValueError("cannot adopt a series without current qualification")
            elif item.action == "WITHDRAWN":
                revoked = item.at
        return self

    @property
    def qualification(self) -> USSessionQualification | None:
        return next((item.evidence for item in reversed(self.changes) if item.evidence), None)

    @property
    def withdrawn(self) -> datetime | None:
        last = next(item for item in reversed(self.changes) if item.action != "ADOPTED")
        return last.at if last.action == "WITHDRAWN" else None

    @property
    def adopted(self) -> bool:
        return any(item.action == "ADOPTED" for item in self.changes)


def _symbol(symbol: str) -> str:
    instrument = route_symbol(symbol)
    if instrument.market != "US" or instrument.asset_type != "EQUITY":
        raise InputError("US_23H_UNSUPPORTED: 时段资格只适用于美股或 ETF")
    return instrument.canonical_symbol


def _paths(root: Path, symbol: str) -> tuple[Path, Path]:
    directory = root / "us23h-access"
    name = digest(["us23h-access-v1", _symbol(symbol)])
    return directory / f"{name}.json", directory / f"{name}.lock"


def access_ledger(root: Path, symbol: str) -> AccessLedger | None:
    path, _ = _paths(root, symbol)
    try:
        value = json.loads(path.read_bytes())
        ledger = AccessLedger.model_validate(value["ledger"])
        if ledger.symbol != _symbol(symbol) or value["digest"] != digest(ledger):
            raise ValueError("invalid access digest")
        return ledger
    except FileNotFoundError:
        return None
    except (OSError, KeyError, AttributeError, TypeError, ValueError) as exc:
        raise DataError("US_23H_ACCESS_UNVERIFIED: 无法核验本地时段资格记录") from exc


@contextmanager
def _locked(root: Path, symbol: str) -> Iterator[None]:
    _, lock = _paths(root, symbol)
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        handle = lock.open("a+")
    except OSError as exc:
        raise DataError("US_23H_ACCESS_UNVERIFIED: 无法锁定本地时段资格") from exc
    with handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _append(
    root: Path, symbol: str, ledger: AccessLedger | None, change: AccessChange
) -> AccessLedger:
    path, _ = _paths(root, symbol)
    next_ledger = AccessLedger(
        symbol=symbol, changes=(*ledger.changes, change) if ledger else (change,)
    )
    atomic_write(
        path, canonical_json({"ledger": next_ledger, "digest": digest(next_ledger)}) + "\n"
    )
    return next_ledger


def install_qualification(
    root: Path, proof: USSessionQualification, *, now: datetime
) -> AccessLedger:
    with _locked(root, proof.symbol):
        ledger = access_ledger(root, proof.symbol)
        if ledger and ledger.withdrawn and proof.sealed_at <= ledger.withdrawn:
            raise InputError("重新启用需要在撤回后另行封存并取得新的行情证据")
        if ledger and ledger.qualification == proof:
            return ledger
        if ledger and ledger.qualification and proof.audited_at < ledger.qualification.audited_at:
            raise InputError("不能用更早的验收覆盖新资格")
        return _append(
            root, proof.symbol, ledger, AccessChange(action="QUALIFIED", at=now, evidence=proof)
        )


def withdraw_series(root: Path, symbol: str, reason: str, *, now: datetime) -> AccessLedger:
    canonical = _symbol(symbol)
    with _locked(root, canonical):
        return _append(
            root,
            canonical,
            access_ledger(root, canonical),
            AccessChange(action="WITHDRAWN", at=now, reason=reason.strip()),
        )


def _proof_applies(
    proof: USSessionQualification | None, settings: "Settings", now: datetime, feed: str | None
) -> bool:
    return bool(
        proof
        and proof.audited_at <= now
        and settings.data.us_equity_feed == "alpaca"
        and (feed or settings.data.us_feed) == proof.feed
        and settings.data.sip_clock(proof.access) == proof.clock
        and current_alpaca_account() == proof.account_binding
        and package_source_digest() == proof.package_sha256
    )


def adopt_series(settings: "Settings", symbol: str, *, now: datetime) -> AccessLedger:
    canonical = _symbol(symbol)
    root = settings.cache.directory
    with _locked(root, canonical):
        ledger = access_ledger(root, canonical)
        if (
            not ledger
            or ledger.withdrawn
            or not _proof_applies(ledger.qualification, settings, now, None)
        ):
            raise InputError("当前候选、标的、行情时钟及账户没有可用的全时段资格")
        return (
            ledger
            if ledger.adopted
            else _append(root, canonical, ledger, AccessChange(action="ADOPTED", at=now))
        )


def _existing_history(settings: "Settings", symbol: str) -> bool:
    # Older releases and prepared output directories remain read-only during selection.
    path = settings.cache.directory / "history.sqlite3"
    if path.exists():
        try:
            with closing(
                sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=0)
            ) as db:
                if db.execute("SELECT 1 FROM briefs WHERE symbol=? LIMIT 1", (symbol,)).fetchone():
                    return True
        except (OSError, sqlite3.Error):
            return True
    directory = settings.output.directory / symbol / "archive"
    try:
        return any(directory.rglob("manifest.json"))
    except FileNotFoundError:
        return False
    except OSError:
        return True


@dataclass(frozen=True, slots=True)
class USSessionSelection:
    instrument: Instrument
    automatic: bool = False
    first_adoption: bool = False
    qualification: USSessionQualification | None = None


def select_us_session(
    instrument: Instrument,
    settings: "Settings",
    mode: USSessionMode | None,
    feed: str | None,
    *,
    now: datetime,
    purpose: Literal["issue", "capture", "history", "replay"] = "issue",
) -> USSessionSelection:
    effective = mode or settings.data.us_session
    is_equity = instrument.market == "US" and instrument.asset_type == "EQUITY"
    if not is_equity or effective not in {"auto", "exchange-23h"} or purpose == "replay":
        return USSessionSelection(with_us_session(instrument, settings.data, mode, feed))
    root = settings.cache.directory
    canonical = instrument.canonical_symbol
    if effective == "exchange-23h" and purpose == "history":
        return USSessionSelection(with_us_session(instrument, settings.data, effective, feed))
    ledger = access_ledger(root, canonical)
    if ledger and ledger.withdrawn:
        # Explicit reads of original or newly received delayed data remain available.
        if effective == "exchange-23h" and purpose == "capture":
            return USSessionSelection(with_us_session(instrument, settings.data, effective, feed))
        if purpose == "history" and ledger.adopted:
            return USSessionSelection(instrument.model_copy(update={"us_equity_calendar": PROFILE}))
        if effective == "exchange-23h" or ledger.adopted:
            raise DataError("US_23H_SOURCE_WITHDRAWN: 已暂停全时段新发行，既有观察窗保留")
        return USSessionSelection(instrument)
    if effective == "exchange-23h":
        scoped = with_us_session(instrument, settings.data, effective, feed)
        proof = ledger.qualification if ledger else None
        if proof and proof.access == "REALTIME_SIP" and _proof_applies(proof, settings, now, feed):
            scoped = scoped.model_copy(
                update={"instrument_id": proof.instrument_id, "identity_verified": True}
            )
            return USSessionSelection(scoped, qualification=proof)
        return USSessionSelection(scoped)
    if purpose == "history":
        return USSessionSelection(
            instrument.model_copy(update={"us_equity_calendar": PROFILE})
            if ledger and ledger.adopted
            else instrument
        )
    proof = ledger.qualification if ledger else None
    if not _proof_applies(proof, settings, now, feed):
        if ledger and ledger.adopted:
            raise DataError("US_23H_SERIES_PAUSED: 当前凭证、版本或行情时钟未核，不回退到常规盘")
        return USSessionSelection(instrument)
    assert proof is not None and ledger is not None
    if not ledger.adopted and _existing_history(settings, canonical):
        return USSessionSelection(instrument)
    return USSessionSelection(
        instrument.model_copy(
            update={
                "instrument_id": proof.instrument_id,
                "us_equity_calendar": PROFILE,
                "identity_verified": True,
            }
        ),
        automatic=True,
        first_adoption=not ledger.adopted,
        qualification=proof,
    )


@contextmanager
def protect_us_publication(
    settings: "Settings", source: MarketDataBundle, *, live: bool, automatic: bool, now: datetime
):
    instrument = source.instrument
    if not live or instrument.us_equity_calendar is None:
        yield
        return
    root = settings.cache.directory
    symbol = instrument.canonical_symbol
    with _locked(root, symbol):
        ledger = access_ledger(root, symbol)
        if ledger and ledger.withdrawn:
            raise DataError("US_23H_SOURCE_WITHDRAWN: 已暂停全时段新发行，既有观察窗保留")
        clock = source.provenance.us_sip_clock
        if automatic or (clock is not None and clock.access == "REALTIME_SIP"):
            proof = ledger.qualification if ledger else None
            if (
                not _proof_applies(proof, settings, now, source.provenance.feed)
                or proof is None
                or proof.instrument_id != instrument.instrument_id
                or source.provenance.alpaca_account_binding != proof.account_binding
                or source.provenance.adjustment != proof.adjustment
                or source.provenance.nominal_session_delay_minutes != proof.nominal_delay_minutes
                or (clock is not None and clock != proof.clock)
            ):
                raise DataError("US_23H_SERIES_PAUSED: 发行时的行情、账户或资产证据不再匹配")
        yield
        if automatic and ledger and not ledger.adopted:
            _append(
                root, symbol, ledger, AccessChange(action="ADOPTED", at=max(now, datetime.now(UTC)))
            )
