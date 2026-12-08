"""Seal and reconcile prospective NYSE Arca 23-hour evidence without granting approval."""

import csv
import json
from base64 import urlsafe_b64encode
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from importlib.metadata import version
from math import isclose
from pathlib import Path
from typing import Literal
from zipfile import BadZipFile, ZipFile

from pydantic import AwareDatetime, Field, StrictInt, TypeAdapter, model_validator

from elliottwaver.config import Settings
from elliottwaver.data.adjustment import provider_price_scale
from elliottwaver.data.alpaca_provider import EXTENDED_MINUTE_PARSER_VERSION
from elliottwaver.data.calendar import NEW_YORK, TradingCalendar, load_calendar
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data.us_extended import fetch_extended_equity
from elliottwaver.data.us_market_evidence import select_official_close
from elliottwaver.data.us_session_access import (
    USSessionQualification,
    current_alpaca_account,
    install_qualification,
)
from elliottwaver.errors import DataError, InputError
from elliottwaver.evaluation.outcomes import live_legacy_window
from elliottwaver.evaluation.session_grid import SessionSlot, calendar_slots
from elliottwaver.schemas.market import AnalysisRequest, Contract, MarketDataBundle
from elliottwaver.service import engine_rules_version
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from elliottwaver.visualization.brief_formatter import read_brief_report_components, read_issuance

_SHA = r"^[0-9a-f]{64}$"
_PROFILE = "nyse-arca-23h-v1"
_HORIZONS = (5, 20)


class ForwardSubject(Contract):
    symbol: str
    instrument_id: str = Field(min_length=1)
    profile: Literal["nyse-arca-23h-v1"] = _PROFILE
    feed: Literal["sip"] = "sip"
    adjustment: Literal["provider_all"] = "provider_all"
    access: Literal["DELAYED_SIP", "REALTIME_SIP"]
    calendar_version: str
    nominal_delay_minutes: StrictInt = Field(ge=0, le=120)

    @model_validator(mode="after")
    def source(self):
        instrument = route_symbol(self.symbol)
        if (
            instrument.canonical_symbol != self.symbol
            or instrument.market != "US"
            or instrument.asset_type != "EQUITY"
            or not self.calendar_version.startswith(f"{_PROFILE}/")
            or (self.access == "DELAYED_SIP") != (self.nominal_delay_minutes >= 15)
        ):
            raise ValueError(
                "forward series requires a canonical US equity, verified calendar and explicit SIP clock"
            )
        return self

    def instrument(self):
        return route_symbol(self.symbol).model_copy(
            update={
                "instrument_id": self.instrument_id,
                "us_equity_calendar": self.profile,
            }
        )

    def matches(self, bundle: MarketDataBundle, *, account_binding: str | None = None) -> bool:
        return (
            bundle.instrument.identity_verified
            and bundle.instrument.canonical_symbol == self.symbol
            and bundle.instrument.instrument_id == self.instrument_id
            and bundle.instrument.us_equity_calendar == self.profile
            and bundle.provenance.provider == "alpaca"
            and bundle.provenance.feed == self.feed
            and bundle.provenance.adjustment == self.adjustment
            and bundle.provenance.nominal_session_delay_minutes == self.nominal_delay_minutes
            and bundle.provenance.parser_version == EXTENDED_MINUTE_PARSER_VERSION
            and bundle.provenance.provider_adjustment_generation is not None
            and (
                account_binding is None
                or bundle.provenance.alpaca_account_binding == account_binding
            )
            and not bundle.provenance.frozen_source
        )


class US23HForwardPlan(Contract):
    schema_version: Literal["us23h-forward-v1"] = "us23h-forward-v1"
    account_scope: str = Field(pattern=r"^[A-Za-z0-9._-]{1,48}$")
    week_start: date
    week_end: date
    subjects: tuple[ForwardSubject, ...] = Field(min_length=1, max_length=8)
    bar_receipt_grace_minutes: StrictInt = Field(5, ge=1, le=12)
    issue_grace_minutes: StrictInt = Field(8, ge=1, le=12)
    minimum_maturity_receipts: StrictInt = Field(1, ge=1, le=5)
    # Hashes of separately sealed model/execution research, not self-reported approvals.
    research_seal_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def registered_week(self):
        wanted = [subject.symbol for subject in self.subjects]
        if self.week_start.weekday() != 0 or self.week_end - self.week_start != timedelta(days=4):
            raise ValueError("register one Monday-through-Friday trading week")
        if len(wanted) != len(set(wanted)) or len(wanted) != len(
            {s.instrument_id for s in self.subjects}
        ):
            raise ValueError("forward series must have distinct symbol and instrument identities")
        for value in self.research_seal_ids:
            if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
                raise ValueError("invalid linked research seal identity")
        return self


class US23HForwardSeal(Contract):
    schema_version: Literal["us23h-forward-seal-v1"] = "us23h-forward-seal-v1"
    plan: US23HForwardPlan
    sealed_at: AwareDatetime
    wheel_sha256: str = Field(pattern=_SHA)
    package_sha256: str = Field(pattern=_SHA)
    engine_version: str
    config_hash: str = Field(pattern=_SHA)
    plan_policy_hash: str = Field(pattern=_SHA)
    daily_policy_hash: str = Field(pattern=_SHA)
    runtime: dict[str, str]
    grid_digest: str = Field(pattern=_SHA)
    account_binding: str | None = Field(None, pattern=_SHA, exclude_if=lambda value: value is None)
    seal_id: str = Field(pattern=_SHA)

    @model_validator(mode="after")
    def signed(self):
        if digest(self.model_dump(mode="json", exclude={"seal_id"})) != self.seal_id:
            raise ValueError("forward seal digest mismatch")
        return self


def _calendar(plan: US23HForwardPlan, subject: ForwardSubject) -> TradingCalendar:
    calendar = load_calendar(subject.instrument(), plan.week_start, plan.week_end)
    active = [row for row in calendar.sessions if plan.week_start <= row.date <= plan.week_end]
    if (
        calendar.version != subject.calendar_version
        or len(active) != 5
        or any(
            tuple((phase.phase, phase.close_at - phase.open_at) for phase in row.phases)
            != (
                ("OVERNIGHT", timedelta(hours=7)),
                ("PRE_MARKET", timedelta(hours=5, minutes=30)),
                ("REGULAR", timedelta(hours=6, minutes=30)),
                ("POST_MARKET", timedelta(hours=4)),
            )
            for row in active
        )
    ):
        raise InputError("acceptance requires the registered normal four-phase trading week")
    return calendar


def _grid(plan, subject):
    calendar = _calendar(plan, subject)
    frames = {
        frame: tuple(
            calendar_slots(
                calendar,
                plan.week_start,
                plan.week_end,
                frame,
                subject.nominal_delay_minutes,
            )
        )
        for frame in ("1m", "15m", "1d", "1w")
    }
    chosen = defaultdict(list)
    for slot in frames["15m"]:
        chosen[slot.day, slot.phase].append(slot)
    reports = {item for slots in chosen.values() for item in (slots[0], slots[-1])}
    reports.update(
        slot
        for slot in frames["15m"]
        if slot.day == plan.week_start and slot.start.astimezone(NEW_YORK).time() == time(0)
    )
    return frames["1m"], {
        "15m": tuple(sorted(reports, key=lambda slot: slot.start)),
        "1d": frames["1d"],
        "1w": frames["1w"],
    }


def _grid_hash(plan, grids):
    return digest(
        [
            [
                subject.symbol,
                [(x.start, x.end, x.phase) for x in minutes],
                {
                    frame: [(x.start, x.end, x.nominal_at, x.phase) for x in slots]
                    for frame, slots in reports.items()
                },
                _closed_grid(reports["1d"]),
            ]
            for subject, (minutes, reports) in zip(plan.subjects, grids, strict=True)
        ]
    )


def _closed_grid(daily):
    spans = [
        (
            "WEEKLY_CLOSE" if slot.day.weekday() == 4 else "DAILY_MAINTENANCE",
            slot.day,
            slot.end + timedelta(minutes=10),
            slot.end + timedelta(minutes=50),
        )
        for slot in daily
    ]
    weekend = daily[-1].day + timedelta(days=1)
    noon = datetime.combine(weekend, time(12), NEW_YORK).astimezone(UTC)
    return (*spans, ("WEEKEND", weekend, noon, noon + timedelta(hours=1)))


def _runner(settings: Settings) -> dict:
    profile = settings.analysis.engine_profile
    suffix = "" if profile == "classic_v4" else f"/{profile}"
    return {
        "package_sha256": package_source_digest(),
        "engine_version": f"{engine_rules_version(settings)}/{settings.scoring.profile}{suffix}",
        "config_hash": settings.computation_hash,
        "plan_policy_hash": digest(settings.index_guidance),
        "daily_policy_hash": settings.index_guidance.policy_hash_for(
            settings.data.delayed_access_buffer_minutes
        ),
        "runtime": {
            name: version(name) for name in ("pydantic", "pyarrow", "numpy", "exchange-calendars")
        },
    }


def _wheel_identity(wheel: Path) -> tuple[str, str]:
    try:
        with ZipFile(wheel) as archive:
            entries = archive.namelist()
            records = [name for name in entries if name.endswith(".dist-info/RECORD")]
            if wheel.suffix != ".whl" or len(records) != 1 or len(set(entries)) != len(entries):
                raise ValueError("invalid wheel inventory")
            record = records[0]
            rows = list(csv.reader(archive.read(record).decode("utf-8").splitlines()))
            if len(rows) != len(entries) or {row[0] for row in rows if row} != set(entries):
                raise ValueError("wheel RECORD does not cover the package")
            files = {}
            for name, expected, length in rows:
                if name == record and not expected and not length:
                    continue
                content = archive.read(name)
                checksum = sha256(content)
                encoded = "sha256=" + urlsafe_b64encode(checksum.digest()).decode().rstrip("=")
                if encoded != expected or str(len(content)) != length:
                    raise ValueError("wheel RECORD has an invalid file witness")
                if name.startswith("elliottwaver/") and name.endswith(".py"):
                    files[f"src/{name}"] = checksum.hexdigest()
            if not files:
                raise ValueError("wheel has no ElliottWaver Python package")
            source = digest(files)
    except (OSError, ValueError, BadZipFile, UnicodeDecodeError) as exc:
        raise InputError(f"invalid candidate wheel: {exc}") from exc
    return sha256(wheel.read_bytes()).hexdigest(), source


def seal_us23h_acceptance(
    plan,
    settings,
    wheel: Path,
    output: Path,
    *,
    now=None,
    account_binding: str | None = None,
) -> US23HForwardSeal:
    when = now or datetime.now(UTC)
    if when.utcoffset() is None:
        raise InputError("forward receipt clock must be timezone-aware")
    when = when.astimezone(UTC)
    grids = [_grid(plan, subject) for subject in plan.subjects]
    if any(when >= minute_slots[0].start for minute_slots, _ in grids):
        raise InputError("the forward acceptance must be sealed before the first overnight open")
    if any(
        (clock := settings.data.sip_clock(subject.access)) is None
        or subject.nominal_delay_minutes != clock.nominal_delay_minutes
        for subject in plan.subjects
    ):
        raise InputError(
            "the registered SIP receipt clock differs from the candidate configuration"
        )
    fingerprint = _runner(settings)
    wheel_sha, wheel_source = _wheel_identity(wheel)
    if wheel_source != fingerprint["package_sha256"]:
        raise InputError("candidate wheel does not contain this exact analysis package")
    values = {
        "schema_version": "us23h-forward-seal-v1",
        "plan": plan.model_dump(mode="json"),
        "sealed_at": TypeAdapter(AwareDatetime).dump_python(when, mode="json"),
        "wheel_sha256": wheel_sha,
        **fingerprint,
        "grid_digest": _grid_hash(plan, grids),
        **({"account_binding": account_binding} if account_binding is not None else {}),
    }
    seal = US23HForwardSeal(**values, seal_id=digest(values))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(canonical_json(seal) + "\n")
    return seal


def _slot_key(frame, slot):
    return (frame, slot.day, slot.start, slot.end)


def _coverage_row(state, slot: SessionSlot, **facts):
    return {
        "state": state,
        "session": slot.day,
        "start_at": slot.start,
        "end_at": slot.end,
        "nominal_at": slot.nominal_at,
        "phase": slot.phase,
        **facts,
    }


def capture_us23h_closure(seal, settings, symbol, directory, *, now=None):
    """Sample the installed CLI clock during one sealed non-trading window."""
    from elliottwaver.cli.daily import intraday_availability

    at = now or datetime.now(UTC)
    if at.utcoffset() is None or any(
        getattr(seal, key) != value for key, value in _runner(settings).items()
    ):
        raise InputError("closure check requires the sealed environment and a timezone-aware clock")
    scope = next((item for item in seal.plan.subjects if item.symbol == symbol), None)
    if scope is None:
        raise InputError("closure check symbol was not registered")
    _, frames = _grid(seal.plan, scope)
    matched = next((row for row in _closed_grid(frames["1d"]) if row[2] <= at < row[3]), None)
    if matched is None or at <= seal.sealed_at:
        raise InputError("the current clock is outside the sealed closure sampling windows")
    reason, day, start, end = matched
    value = {
        "schema_version": "us23h-closure-v1",
        "seal_id": seal.seal_id,
        "symbol": symbol,
        "reason": reason,
        "date": day,
        "start_at": start,
        "end_at": end,
        "observed_at": at,
        "state": intraday_availability(scope.instrument(), at, scope.nominal_delay_minutes),
        "evidence_kind": "INSTALLED_CLI_CLOCK_ONLY",
    }
    result = {**value, "receipt_id": digest(value)}
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (result["receipt_id"] + ".json")
    with path.open("x", encoding="utf-8") as output:
        output.write(canonical_json(result) + "\n")
    return result


def capture_us23h_source(
    seal: US23HForwardSeal,
    settings: Settings,
    symbol: str,
    timeframe: Literal["1m", "1d", "1w"],
    *,
    now: datetime | None = None,
) -> str:
    """Save source evidence for a sealed account before it is qualified to issue briefs."""
    if timeframe not in {"1m", "1d", "1w"}:
        raise InputError("sealed capture timeframe must be 1m, 1d or 1w")
    at = now or datetime.now(UTC)
    scope = next((row for row in seal.plan.subjects if row.symbol == symbol), None)
    account = current_alpaca_account()
    if (
        at.utcoffset() is None
        or scope is None
        or account is None
        or account != seal.account_binding
        or settings.data.us_equity_feed != "alpaca"
        or settings.data.us_feed != scope.feed
        or (clock := settings.data.sip_clock(scope.access)) is None
        or clock.nominal_delay_minutes != scope.nominal_delay_minutes
        or any(getattr(seal, key) != value for key, value in _runner(settings).items())
    ):
        raise InputError("capture requires the registered environment, symbol and SIP account")
    grids = [_grid(seal.plan, subject) for subject in seal.plan.subjects]
    minute_slots, frames = grids[seal.plan.subjects.index(scope)]
    requested = minute_slots if timeframe == "1m" else frames[timeframe]
    grace = (
        seal.plan.bar_receipt_grace_minutes if timeframe == "1m" else seal.plan.issue_grace_minutes
    )
    if (
        seal.grid_digest != _grid_hash(seal.plan, grids)
        or any(seal.sealed_at >= slots[0].start for slots, _ in grids)
        or not any(
            slot.nominal_at <= at <= slot.nominal_at + timedelta(minutes=grace)
            for slot in requested
        )
    ):
        raise InputError("capture is outside the registered receipt window")
    instrument = scope.instrument().model_copy(update={"identity_verified": True})
    request = AnalysisRequest(
        symbol=symbol,
        timeframe=timeframe,
        feed="sip",
        mode="LIVE",
        as_of=at,
        session="exchange-23h",
        start=seal.plan.week_start,
    )
    bundle = fetch_extended_equity(request, settings, instrument, sealed_capture=(clock, account))
    if (
        not scope.matches(bundle, account_binding=account)
        or bundle.provenance.us_sip_clock != clock
        or bundle.timeframe != timeframe
        or bundle.as_of != at
        or bundle.provenance.fetched_at <= seal.sealed_at
    ):
        raise DataError("US_23H_CAPTURE_SCOPE_MISMATCH: source does not match the sealed capture")
    return SnapshotStore(settings.cache.directory).save(bundle)


def _closed_rows(seal, scope, daily, directory, at):
    archived = defaultdict(list)
    if directory is not None:
        for path in sorted(directory.glob("*.json")):
            try:
                row = json.loads(path.read_bytes())
                receipt = row.pop("receipt_id")
                observed = datetime.fromisoformat(row["observed_at"])
                first, end = (datetime.fromisoformat(row[key]) for key in ("start_at", "end_at"))
                if (
                    path.stem != receipt
                    or receipt != digest(row)
                    or row["seal_id"] != seal.seal_id
                    or row["schema_version"] != "us23h-closure-v1"
                    or row["symbol"] != scope.symbol
                    or row["evidence_kind"] != "INSTALLED_CLI_CLOCK_ONLY"
                    or not seal.sealed_at < observed <= at
                    or not first <= observed < end
                ):
                    continue
                archived[(row["reason"], row["date"])].append(
                    (observed, receipt, row["state"], first, end)
                )
            except (OSError, KeyError, ValueError, TypeError):
                continue
    rows = []
    for reason, day, first, end in _closed_grid(daily):
        matches = sorted(
            (
                item
                for item in archived[reason, day.isoformat()]
                if first <= item[0] < end and item[3:] == (first, end)
            ),
            key=lambda item: item[:2],
        )
        state = "PENDING" if at < end else "MISSED"
        if matches:
            state = (
                "CLOCK_CLOSED_VERIFIED"
                if all(row[2] == "CLOSED" for row in matches)
                else "CLOCK_MISMATCH"
            )
        rows.append(
            dict(
                reason=reason,
                date=day,
                start_at=first,
                end_at=end,
                state=state,
                witness_ids=tuple(row[1] for row in matches),
            )
        )
    return rows


def _candidate_receipts(seal, directory, at):
    by_symbol = {item.symbol: item for item in seal.plan.subjects}
    by_key = defaultdict(dict)
    rejected = Counter()
    for body in sorted(directory.rglob("brief.json")):
        if any(part.startswith(".") for part in body.relative_to(directory).parts):
            continue
        try:
            brief, result, _ = read_brief_report_components(body.parent)
            readable = read_issuance(body.parent, brief) if brief.mode == "LIVE" else None
        except (DataError, InputError, ValueError, OSError):
            rejected["INVALID_ARCHIVE"] += 1
            continue
        scope = by_symbol.get(brief.symbol)
        witness = brief.forecast_market
        if not scope:
            rejected["OTHER_SUBJECT"] += 1
        elif readable is None or brief.retrospective or result.mode != "LIVE":
            rejected["RETROSPECTIVE_OR_REPLAY"] += 1
        elif not seal.sealed_at < readable <= at:
            rejected["OUTSIDE_RECEIPT_WINDOW"] += 1
        elif not (
            brief.us_equity_calendar == scope.profile
            and brief.feed == scope.feed
            and brief.adjustment == scope.adjustment
            and result.instrument.identity_verified
            and result.instrument.instrument_id == scope.instrument_id
            and witness is not None
            and witness.nominal_delay_minutes == scope.nominal_delay_minutes
            and brief.config_hash == seal.config_hash
            and brief.engine_version == seal.engine_version
            and (
                brief.index_guidance is None
                or brief.index_guidance.policy_hash == seal.daily_policy_hash
            )
        ):
            rejected["ISSUANCE_SCOPE_OR_VERSION_MISMATCH"] += 1
        else:
            key = (
                brief.symbol,
                brief.timeframe,
                brief.market_asof,
                witness.signal_start_at,
                brief.last_bar_end_at,
            )
            previous = by_key[key].get(brief.brief_digest)
            if previous is None or readable < previous[1]:
                by_key[key][brief.brief_digest] = (brief, readable)
    return by_key, rejected


def _admit_snapshot(store, identity, scope, cutoff, account_binding):
    bundle = store.load(identity)
    if (
        not scope.matches(bundle, account_binding=account_binding)
        or bundle.provenance.fetched_at > cutoff
    ):
        raise InputError(
            "capture snapshot is outside its registered source, receipt or price clock"
        )
    return bundle


def _minute_rows(seal, slots, sources, cutoff):
    first_seen = {}
    conflicts = set()
    expected = {(slot.start, slot.end): slot.day for slot in slots}
    outside = set()

    def add(coordinate, receipt):
        if coordinate not in expected:
            if slots[0].start <= coordinate[0] < slots[-1].end:
                outside.add(coordinate)
            return
        prior = first_seen.get(coordinate)
        if prior is None or receipt[0] < prior[0]:
            first_seen[coordinate] = receipt
            conflicts.discard(coordinate)
        elif receipt[0] == prior[0]:
            if (receipt[1], receipt[3] is not None) != (prior[1], prior[3] is not None):
                conflicts.add(coordinate)
            elif receipt[2] < prior[2]:
                first_seen[coordinate] = receipt

    for identity, bundle in sources:
        if bundle.timeframe != "1m":
            continue
        for bar, raw in zip(bundle.bars, bundle.raw_bars, strict=True):
            if (bar.start_at, bar.end_at) != (raw.start_at, raw.end_at) or not (
                bar.is_final and raw.is_final
            ):
                continue
            received = max(bar.observed_at, raw.observed_at, bar.usable_at, raw.usable_at)
            coordinate = bar.start_at, bar.end_at
            if (
                seal.sealed_at < min(bar.observed_at, raw.observed_at)
                and bar.end_at <= min(bundle.as_of, bar.observed_at, raw.observed_at)
                and received <= cutoff
                and bar.session_date == raw.session_date
                and expected.get(coordinate, raw.session_date) == raw.session_date
            ):
                add(coordinate, (received, raw.bar_id, identity, raw))
        for row in bundle.no_trade_intervals:
            coordinate = row.start_at, row.end_at
            if (
                seal.sealed_at < row.observed_at
                and row.available_at <= bundle.as_of
                and row.usable_at <= cutoff
                and expected.get(coordinate, row.session_date) == row.session_date
            ):
                add(coordinate, (row.usable_at, row.receipt_sha256, identity, None))
    rows = []
    raw_by_day = defaultdict(list)
    grace = timedelta(minutes=seal.plan.bar_receipt_grace_minutes)
    for slot in slots:
        coordinate = slot.start, slot.end
        deadline = slot.nominal_at + grace
        known = first_seen.get(coordinate)
        if known is None:
            state = "PENDING" if deadline > cutoff else "MISSING"
        elif known[0] > deadline:
            state = "LATE"
        elif coordinate in conflicts:
            state = "CONFLICT"
        elif known[3] is not None:
            state = "PRICED_ON_TIME"
            raw_by_day[slot.day].append(known[3])
        else:
            state = "NO_ELIGIBLE_PRINT_ON_TIME"
        rows.append(
            _coverage_row(
                state,
                slot,
                received_at=known[0] if known else None,
                source_witness=known[1] if known else None,
                snapshot_id=known[2] if known else None,
                readable_by=deadline,
            )
        )
    return rows, sorted(outside), raw_by_day


def _pair(bundle, slot):
    return next(
        (
            (bar, raw)
            for bar, raw in zip(bundle.bars, bundle.raw_bars, strict=True)
            if bar.is_final
            and raw.is_final
            and (bar.session_date, bar.start_at, bar.end_at) == (slot.day, slot.start, slot.end)
            and (raw.session_date, raw.start_at, raw.end_at) == (slot.day, slot.start, slot.end)
        ),
        None,
    )


def _matched_source_witness(bundle, prepared, slot, raw):
    if bundle.timeframe == prepared.timeframe:
        source = _pair(bundle, slot)
        return source is not None and source[1] == raw
    if bundle.timeframe != "1d" or prepared.timeframe != "1w":
        return False
    members = [bar for bar in prepared.raw_daily_context if bar.session_date in slot.sessions]
    return (
        tuple(bar.session_date for bar in members) == slot.sessions
        and set(members) <= set(bundle.raw_bars)
        and _same_ohlcv(raw, members)
    )


def _issue_rows(seal, scope, frames, archives, store, at):
    rows = []
    admitted = {}
    for frame, scheduled in frames.items():
        for slot in scheduled:
            key = scope.symbol, *_slot_key(frame, slot)
            candidates = archives.pop(key, {})
            deadline = slot.nominal_at + timedelta(minutes=seal.plan.issue_grace_minutes)
            info = {
                "timeframe": frame,
                "readable_by": deadline,
                "readable_at": None,
                "brief_digest": None,
                "source_snapshot_id": None,
            }
            if not candidates:
                state = "PENDING" if at < deadline else "MISSED"
            elif len(candidates) > 1:
                state = "CONFLICT"
                info.update(competing_digests=tuple(sorted(candidates)))
            else:
                brief, readable = next(iter(candidates.values()))
                info.update(
                    readable_at=readable,
                    brief_digest=brief.brief_digest,
                    source_snapshot_id=brief.source_snapshot_id,
                )
                valid_market_clock = slot.nominal_at <= brief.as_of <= readable
                try:
                    bundle = _admit_snapshot(
                        store, brief.source_snapshot_id, scope, readable, seal.account_binding
                    )
                    prepared = _admit_snapshot(
                        store, brief.input_snapshot_id, scope, readable, seal.account_binding
                    )
                    matched = _pair(prepared, slot)
                except (DataError, ValueError, OSError, InputError):
                    matched = None
                if (
                    not valid_market_clock
                    or not matched
                    or prepared.timeframe != frame
                    or matched[0].bar_id != brief.last_bar_id
                    or brief.last_bar_observed_at != max(bar.observed_at for bar in matched)
                    or not seal.sealed_at < min(bar.observed_at for bar in matched)
                    or slot.end > min(bar.observed_at for bar in matched)
                    or not max(max(bar.usable_at, bar.observed_at) for bar in matched)
                    <= (brief.evidence_as_of or brief.as_of)
                    <= readable
                    or bundle.instrument.instrument_id != prepared.instrument.instrument_id
                    or not _matched_source_witness(bundle, prepared, slot, matched[1])
                ):
                    state = "ISSUANCE_EVIDENCE_UNVERIFIED"
                elif readable > deadline:
                    state = "LATE"
                elif brief.status not in {"OK", "UNCLEAR", "SEARCH_LIMITED"}:
                    state = "ISSUED_WITHOUT_USABLE_ANALYSIS"
                else:
                    state = "VERIFIED_ON_TIME"
                    admitted[(frame, slot.day, slot.start)] = (
                        brief,
                        readable,
                        prepared,
                        matched[1],
                    )
            rows.append(_coverage_row(state, slot, **info))
    return rows, admitted


def _same_ohlcv(aggregate, members):
    if not members or any(row.volume is None or row.range_source != "OHLC" for row in members):
        return False
    return (
        aggregate.range_source == "OHLC"
        and aggregate.volume is not None
        and all(
            isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-9)
            for actual, expected in zip(
                (aggregate.open, aggregate.high, aggregate.low, aggregate.close, aggregate.volume),
                (
                    members[0].open,
                    max(row.high for row in members),
                    min(row.low for row in members),
                    members[-1].close,
                    sum(row.volume for row in members),
                ),
                strict=True,
            )
        )
    )


def _day_week_rows(seal, frames, minute_rows, raw_by_day, sources, reported, at):
    observed = defaultdict(Counter)
    for row in minute_rows:
        observed[row["session"]][row["state"]] += 1
    confirmed_days = {}
    rows = []
    official = [
        receipt
        for _, bundle in sources
        for receipt in bundle.us_official_closes
        if seal.sealed_at < receipt.observed_at <= at
    ]

    def captured_raw(frame, slot):
        issued = reported.get((frame, slot.day, slot.start))
        if issued:
            return issued[0].input_snapshot_id, issued[-1]
        choices = []
        for identity, bundle in sources:
            if bundle.timeframe != frame:
                continue
            matched = _pair(bundle, slot)
            if matched and (
                slot.end <= min(bar.observed_at for bar in matched)
                and seal.sealed_at < min(bar.observed_at for bar in matched)
                and max(max(item.usable_at, item.observed_at) for item in matched) <= at
            ):
                choices.append((max(bar.observed_at for bar in matched), matched[1], identity))
        if not choices:
            return None
        first = min(received for received, _, _ in choices)
        witnessed = [(identity, bar) for received, bar, identity in choices if received == first]
        return (
            min(witnessed, key=lambda item: item[0])
            if len({bar for _, bar in witnessed}) == 1
            else None
        )

    for slot in frames["1d"]:
        identity, raw = captured_raw("1d", slot) or (None, None)
        ticks = observed[slot.day]
        close_state, core_close = select_official_close(official, slot.day, at, observed_by=at)
        if at < slot.nominal_at + timedelta(minutes=seal.plan.issue_grace_minutes):
            state = "PENDING"
        elif set(ticks) - {"PRICED_ON_TIME", "NO_ELIGIBLE_PRINT_ON_TIME"}:
            state = "MINUTE_EVIDENCE_INCOMPLETE"
        elif raw is None:
            state = "DAILY_AGGREGATE_NOT_CAPTURED"
        elif not _same_ohlcv(raw, raw_by_day[slot.day]):
            state = "DAILY_RAW_AGGREGATE_MISMATCH"
        else:
            state = "VERIFIED"
            confirmed_days[slot.day] = raw
        rows.append(
            _coverage_row(
                state,
                slot,
                timeframe="1d",
                official_close_state=close_state,
                full_close=raw.close if raw else None,
                official_close=core_close.price if core_close else None,
                official_close_receipt=core_close.evidence_id if core_close else None,
                source_raw_bar_id=raw.bar_id if raw else None,
                aggregate_snapshot_id=identity,
            )
        )
    for slot in frames["1w"]:
        identity, raw = captured_raw("1w", slot) or (None, None)
        if at < slot.nominal_at + timedelta(minutes=seal.plan.issue_grace_minutes):
            state = "PENDING"
        elif not all(day in confirmed_days for day in slot.sessions):
            state = "CONSTITUENT_DAY_NOT_VERIFIED"
        elif raw is None:
            state = "WEEKLY_AGGREGATE_NOT_CAPTURED"
        elif not _same_ohlcv(raw, [confirmed_days[day] for day in slot.sessions]):
            state = "WEEKLY_RAW_AGGREGATE_MISMATCH"
        else:
            state = "VERIFIED"
        rows.append(
            _coverage_row(
                state,
                slot,
                timeframe="1w",
                constituent_sessions=slot.sessions,
                source_raw_bar_id=raw.bar_id if raw else None,
                aggregate_snapshot_id=identity,
            )
        )
    return rows


def _maturity_rows(seal, scope, daily_slots, reported, sources, at):
    rows = []
    calendar = load_calendar(
        scope.instrument(), seal.plan.week_start, seal.plan.week_end + timedelta(days=46)
    )
    dates = {session.date: session for session in calendar.sessions}
    outcomes = [(identity, bundle) for identity, bundle in sources if bundle.timeframe == "1d"]
    for slot in daily_slots:
        origin = reported.get(("1d", slot.day, slot.start))
        for horizon in _HORIZONS:
            nominal_deadline = slot.nominal_at + timedelta(minutes=seal.plan.issue_grace_minutes)
            info = {
                "session": slot.day,
                "horizon": horizon,
                "brief_digest": None,
                "due_at": None,
                "outcome_snapshot_id": None,
                "witness_ids": (),
            }
            if origin is None:
                state = "AWAITING_ISSUANCE" if at < nominal_deadline else "ISSUANCE_NOT_VERIFIED"
            else:
                brief, readable, issued, _ = origin
                info["brief_digest"] = brief.brief_digest
                following = [
                    session
                    for session in dates.values()
                    if session.date > slot.day and session.open_at >= readable
                ]
                frozen = brief.outcome_dates[:horizon]
                if len(frozen) != horizon or frozen != tuple(
                    session.date for session in following[:horizon]
                ):
                    state = "FROZEN_WINDOW_NOT_VERIFIED"
                else:
                    due = dates[frozen[-1]].close_at + timedelta(
                        minutes=scope.nominal_delay_minutes
                    )
                    info["due_at"] = due
                    if at < due:
                        state = "AWAITING_MATURITY"
                    else:
                        state = "MATURE_BUT_NO_VERIFIED_OUTCOME"
                        for identity, bundle in outcomes:
                            scale = provider_price_scale(issued, bundle, slot.day)
                            if scale is None:
                                continue
                            window = live_legacy_window(
                                bundle,
                                slot.day,
                                horizon,
                                readable_at=readable,
                                issuance_dates=frozen,
                                outcome_as_of=at,
                                price_scale=scale,
                            )
                            label_ready = max(
                                (bar.usable_at for bar in window.bars if bar is not None),
                                default=None,
                            )
                            if (
                                len(window.bars) == horizon
                                and all(bar is not None for bar in window.bars)
                                and len(window.source_bar_ids) == horizon
                                and all(window.source_bar_ids)
                                and label_ready is not None
                                and due <= label_ready <= at
                            ):
                                state = "MATURE_WITH_VERIFIED_OUTCOME"
                                info.update(
                                    outcome_snapshot_id=identity,
                                    witness_ids=window.source_bar_ids,
                                    label_available_at=label_ready,
                                )
                                break
            rows.append({"state": state, **info})
    return rows


def reconcile_us23h_acceptance(
    seal: US23HForwardSeal,
    settings: Settings,
    *,
    report_directory: Path,
    snapshots: SnapshotStore,
    capture_ids: Iterable[str],
    output: Path,
    closure_receipts: Path | None = None,
    now: datetime | None = None,
) -> dict:
    at = now or datetime.now(UTC)
    if at.utcoffset() is None:
        raise InputError("forward audit clock must be timezone-aware")
    at = at.astimezone(UTC)
    plan = seal.plan
    grids = [_grid(plan, scope) for scope in plan.subjects]
    if (
        any(getattr(seal, key) != value for key, value in _runner(settings).items())
        or seal.grid_digest != _grid_hash(plan, grids)
        or not report_directory.is_dir()
        or not seal.sealed_at <= at
        or any(seal.sealed_at >= slots[0].start for slots, _ in grids)
    ):
        raise InputError("sealed environment, capture directory or prospective grid differs")
    archives, archived_rejections = _candidate_receipts(seal, report_directory, at)
    subjects = {scope.symbol: scope for scope in plan.subjects}
    sources = defaultdict(list)
    capture_rejections = []
    for identity in sorted(set(capture_ids)):
        try:
            bundle = snapshots.load(identity)
            scope = subjects.get(bundle.instrument.canonical_symbol)
            if (
                scope is None
                or not scope.matches(bundle, account_binding=seal.account_binding)
                or not seal.sealed_at < bundle.provenance.fetched_at <= at
            ):
                raise InputError("capture does not belong to a sealed prospective series")
        except (DataError, InputError, ValueError, OSError):
            capture_rejections.append(identity)
            continue
        sources[scope.symbol].append((identity, bundle.timeframe))
    receipts = []
    for scope, (minute_grid, issue_grid) in zip(plan.subjects, grids, strict=True):
        originals = sources[scope.symbol]
        minute_sources = (
            (identity, snapshots.load(identity)) for identity, frame in originals if frame == "1m"
        )
        minutes, outside, raw_by_day = _minute_rows(seal, minute_grid, minute_sources, at)
        original = [
            (identity, snapshots.load(identity)) for identity, frame in originals if frame != "1m"
        ]
        issuances, admitted = _issue_rows(seal, scope, issue_grid, archives, snapshots, at)
        daily = _day_week_rows(seal, issue_grid, minutes, raw_by_day, original, admitted, at)
        maturity = _maturity_rows(seal, scope, issue_grid["1d"], admitted, original, at)
        counts = defaultdict(Counter)
        for row in minutes:
            counts[row["phase"]][row["state"]] += 1
        report = dict(
            scope=scope.model_dump(mode="json"),
            bar_counts_by_phase={key: dict(states) for key, states in sorted(counts.items())},
            issuance_counts=dict(Counter(row["state"] for row in issuances)),
            daily_weekly_counts=dict(Counter(row["state"] for row in daily)),
            maturity_counts={
                str(n): dict(Counter(row["state"] for row in maturity if row["horizon"] == n))
                for n in _HORIZONS
            },
            minute_grid=minutes,
            issuance_grid=issuances,
            daily_weekly_grid=daily,
            maturity_grid=maturity,
            closure_grid=_closed_rows(seal, scope, issue_grid["1d"], closure_receipts, at),
            unexpected_minutes=outside,
            verified_maturity=all(
                sum(
                    row["horizon"] == n and row["state"] == "MATURE_WITH_VERIFIED_OUTCOME"
                    for row in maturity
                )
                >= plan.minimum_maturity_receipts
                for n in _HORIZONS
            ),
        )
        receipts.append(report)
    payload = {
        "schema_version": "us23h-forward-audit-v1",
        "source_kind": "SEALED_LOCAL_ACTUAL_RECEIPTS",
        "seal_id": seal.seal_id,
        "package_sha256": seal.package_sha256,
        "wheel_sha256": seal.wheel_sha256,
        "sealed_at": seal.sealed_at,
        "audited_at": at,
        "account_scope": plan.account_scope,
        "account_bound": seal.account_binding is not None,
        "research_seal_ids": plan.research_seal_ids,
        "capture_rejections": capture_rejections,
        "archive_rejections": dict(archived_rejections),
        "out_of_grid_archives": sum(len(candidates) for candidates in archives.values()),
        "subjects": receipts,
    }
    payload = {**payload, "audit_digest": digest(payload)}
    atomic_write(output, canonical_json(payload) + "\n")
    return payload


def qualify_us23h_source(
    seal: US23HForwardSeal,
    settings: Settings,
    symbol: str,
    *,
    report_directory: Path,
    snapshots: SnapshotStore,
    capture_ids: Iterable[str],
    output: Path,
    closure_receipts: Path | None = None,
    now: datetime | None = None,
) -> USSessionQualification:
    """Recompute the original evidence; flat summaries cannot enable the selector."""
    at = now or datetime.now(UTC)
    scope = next((row for row in seal.plan.subjects if row.symbol == symbol), None)
    if (
        scope is None
        or seal.account_binding is None
        or current_alpaca_account() != seal.account_binding
        or settings.data.us_equity_feed != "alpaca"
        or settings.data.us_feed != scope.feed
        or (clock := settings.data.sip_clock(scope.access)) is None
        or clock.nominal_delay_minutes != scope.nominal_delay_minutes
    ):
        raise InputError("全时段资格需要同一封存后的 SIP 账户、标的、行情源和配置")
    audit = reconcile_us23h_acceptance(
        seal,
        settings,
        report_directory=report_directory,
        snapshots=snapshots,
        capture_ids=capture_ids,
        output=output,
        closure_receipts=closure_receipts,
        now=at,
    )
    subject = next(row for row in audit["subjects"] if row["scope"]["symbol"] == symbol)
    minute_days = defaultdict(list)
    for row in subject["minute_grid"]:
        minute_days[row["session"]].append(row)
    qualification = None
    for row in reversed(subject["daily_weekly_grid"]):
        if row["timeframe"] != "1d" or row["state"] != "VERIFIED":
            continue
        cells = minute_days[row["session"]]
        priced_phases = {cell["phase"] for cell in cells if cell["state"] == "PRICED_ON_TIME"}
        if (
            len(cells) != 1380
            or len(priced_phases) != 4
            or any(
                cell["state"] not in {"PRICED_ON_TIME", "NO_ELIGIBLE_PRINT_ON_TIME"}
                or not cell["snapshot_id"]
                for cell in cells
            )
            or subject["unexpected_minutes"]
            or not row["aggregate_snapshot_id"]
        ):
            continue
        qualification = USSessionQualification(
            symbol=symbol,
            instrument_id=scope.instrument_id,
            profile=scope.profile,
            feed=scope.feed,
            adjustment=scope.adjustment,
            access=scope.access,
            nominal_delay_minutes=scope.nominal_delay_minutes,
            account_binding=seal.account_binding,
            verified_day=row["session"],
            day_close_at=row["end_at"],
            sealed_at=seal.sealed_at,
            audited_at=at,
            seal_id=seal.seal_id,
            audit_digest=audit["audit_digest"],
            package_sha256=seal.package_sha256,
            witness_snapshot_ids=tuple(
                sorted({row["aggregate_snapshot_id"], *(cell["snapshot_id"] for cell in cells)})
            ),
        )
        break
    if qualification is None:
        raise DataError("US_23H_NOT_QUALIFIED: 四段同源实收或完整日栏未通过对账，仍未启用")
    install_qualification(settings.cache.directory, qualification, now=at)
    return qualification
