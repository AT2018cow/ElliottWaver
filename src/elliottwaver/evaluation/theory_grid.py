"""Freeze a slot denominator without inspecting the engine's wave counts."""

import json
from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from datetime import date, datetime
from itertools import groupby
from pathlib import Path
from typing import Literal

import yaml
from pydantic import AwareDatetime, Field, StrictInt, model_validator

from elliottwaver.data.calendar import load_calendar, week_key
from elliottwaver.data.periods import bar_available, intraday_windows
from elliottwaver.data.scoped_forecast_calendar import forecast_phases
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.session_grid import SessionEvidence, SessionSlot, calendar_slots
from elliottwaver.schemas.market import (
    AssetType,
    Bar,
    Contract,
    MarketDataBundle,
    USEquityCalendar,
    USNativeIndexCalendar,
)
from elliottwaver.timeframes import Timeframe, minutes
from elliottwaver.util import digest

Split = Literal["development", "calibration", "holdout"]
Coverage = Literal[
    "PRESENT", "MISSING", "PENDING", "GAPPED", "VERIFIED_NO_TRADE", "CALENDAR_UNVERIFIED"
]
SPLITS: tuple[Split, ...] = ("development", "calibration", "holdout")
LEGACY_SLOT_LABELS = ("session_close", "week_close", "open_2", "close_minus_1")


class TheoryWindows(Contract):
    development: tuple[date, date]
    calibration: tuple[date, date]
    holdout: tuple[date, date]

    @model_validator(mode="after")
    def validate_order(self):
        previous = date.min
        for start, end in (self.development, self.calibration, self.holdout):
            if not previous < start <= end:
                raise ValueError("theory splits must be ordered and disjoint")
            previous = end
        return self

    def split(self, session: date) -> Split | None:
        for name in SPLITS:
            start, end = getattr(self, name)
            if start <= session <= end:
                return name
        return None


class TheorySessionScope(Contract):
    profile: USEquityCalendar | USNativeIndexCalendar
    instrument_id: str = Field(min_length=1)
    calendar_version: str
    nominal_delay_minutes: StrictInt = Field(ge=0, le=120)

    @model_validator(mode="after")
    def checked_profile(self):
        if not self.calendar_version.startswith(f"{self.profile}/"):
            raise ValueError("theory session calendar must belong to the declared profile")
        return self

    def matches(self, bundle: MarketDataBundle) -> bool:
        return (
            bundle.instrument.identity_verified
            and bundle.instrument.scoped_us_calendar == self.profile
            and bundle.instrument.instrument_id == self.instrument_id
            and bundle.provenance.nominal_session_delay_minutes == self.nominal_delay_minutes
        )


class TheorySample(Contract):
    key: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    timeframe: Timeframe
    feed: str = Field(min_length=1)
    adjustment: str = Field(min_length=1)
    root: Path
    snapshot_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    asset_type: AssetType | None = Field(None, exclude_if=lambda value: value is None)
    session_scope: TheorySessionScope | None = Field(None, exclude_if=lambda value: value is None)

    def matches(self, bundle: MarketDataBundle) -> bool:
        return (
            bundle.instrument.asset_type == (self.asset_type or "INDEX")
            and bundle.instrument.canonical_symbol == self.symbol
            and bundle.timeframe == self.timeframe
            and bundle.provenance.feed == self.feed
            and bundle.provenance.adjustment == self.adjustment
            and (
                self.session_scope.matches(bundle)
                if self.session_scope is not None
                else bundle.instrument.scoped_us_calendar is None
            )
        )


class TheoryProfile(Contract):
    config: Path | None
    engine_version: str
    computation_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    max_expansions: int = Field(gt=0)


class TheoryBaseline(Contract):
    release: str
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")
    lookback_bars: int = Field(gt=0)
    profiles: dict[str, TheoryProfile]


class TheoryPerformance(Contract):
    baseline_profile: str
    p95_multiplier: float = Field(ge=1)
    min_cases: int = Field(gt=0)
    min_prefix_bars: int = Field(gt=0)
    rounds: int = Field(gt=0)
    display_formats: tuple[str, ...]
    time_basis: str


class TheoryGridProtocol(Contract):
    protocol_version: Literal["1", "2"]
    mode: Literal["FROZEN_DATA_REPLAY"]
    baseline: TheoryBaseline
    decision_windows: dict[Literal["daily", "intraday"], TheoryWindows]
    performance: TheoryPerformance
    sampling_seed: str
    blind_cases_per_sample: int = Field(gt=0)
    samples: tuple[TheorySample, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_protocol(self):
        if set(self.decision_windows) != {"daily", "intraday"}:
            raise ValueError("daily and intraday windows describe different grids")
        if self.performance.baseline_profile not in self.baseline.profiles:
            raise ValueError("unregistered performance baseline")
        keys = [sample.key for sample in self.samples]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate theory sample")
        identities = set()
        for sample in self.samples:
            if self.protocol_version == "1" and (
                sample.asset_type is not None
                or sample.session_scope is not None
                or sample.timeframe not in {"1d", "15m"}
            ):
                raise ValueError("theory protocol v1 only supports legacy index inputs")
            if self.protocol_version == "2" and sample.asset_type is None:
                raise ValueError("theory protocol v2 requires the source asset type")
            if sample.session_scope is None and sample.timeframe == "1w":
                raise ValueError("native weekly theory samples require a verified session profile")
            if self.protocol_version == "2":
                scope = sample.session_scope
                identity = (
                    sample.symbol,
                    sample.timeframe,
                    sample.feed,
                    sample.adjustment,
                    scope.profile if scope else None,
                    scope.instrument_id if scope else None,
                    scope.nominal_delay_minutes if scope else None,
                )
                if identity in identities:
                    raise ValueError("duplicate theory sample cohort over the same frozen windows")
                identities.add(identity)
        return self


class TheorySlot(Contract):
    sample: str
    timeframe: Timeframe
    split: Split
    session: date
    slot: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    status: Coverage
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    cutoff: AwareDatetime | None = None
    signal_bar_id: str | None = None
    available_bars: int = Field(0, ge=0)
    missing_in_window: int = Field(0, ge=0)
    phase: str | None = None
    verified_empty_in_window: int | None = Field(None, ge=0)
    session_scope: TheorySessionScope | None = None
    constituent_sessions: tuple[date, ...] | None = None

    @model_validator(mode="after")
    def checked_scope(self):
        if self.session_scope is None:
            if self.slot not in LEGACY_SLOT_LABELS or any(
                field is not None
                for field in (self.phase, self.verified_empty_in_window, self.constituent_sessions)
            ):
                raise ValueError("scoped theory slot evidence requires a registered profile")
        elif self.phase not in forecast_phases(self.session_scope.profile, self.timeframe):
            if self.status != "CALENDAR_UNVERIFIED" or self.phase is not None:
                raise ValueError("theory slot phase not registered for this profile and timeframe")
        if (
            self.session_scope is not None
            and self.status == "PRESENT"
            and not (
                self.start is not None
                and self.end is not None
                and self.cutoff is not None
                and self.signal_bar_id
                and self.start < self.end <= self.cutoff
                and self.missing_in_window == 0
            )
        ):
            raise ValueError("present scoped slot requires complete frozen signal evidence")
        return self

    @property
    def key(self) -> str:
        return f"{self.sample}/{self.timeframe}/{self.session.isoformat()}/{self.slot}"


def load_theory_grid(path: Path) -> TheoryGridProtocol:
    return TheoryGridProtocol.model_validate(yaml.safe_load(path.read_text()))


def read_sealed_grid(path: Path, protocol: TheoryGridProtocol) -> dict:
    stored = json.loads(path.read_text(encoding="utf-8"))
    payload = {key: value for key, value in stored.items() if key != "grid_digest"}
    if payload.get("protocol_digest") != digest(protocol.model_dump(mode="json")) or digest(
        payload
    ) != stored.get("grid_digest"):
        raise ValueError("frozen grid hash or its protocol identity differs")
    seen = set()
    samples = {sample.key: sample for sample in protocol.samples}
    if samples.keys() != payload["samples"].keys():
        raise ValueError("theory grid source denominator differs from the protocol")
    for name, sample in samples.items():
        source = payload["samples"][name]
        expected = sample.model_dump(mode="json", exclude={"key", "root"})
        if any(source.get(key) != value for key, value in expected.items()):
            raise ValueError(f"frozen source binding differs for {name}")
    for row in payload["slots"]:
        slot = TheorySlot.model_validate({k: v for k, v in row.items() if k != "key"})
        sample = samples.get(slot.sample)
        if (
            slot.key != row["key"]
            or slot.key in seen
            or sample is None
            or slot.session_scope != sample.session_scope
            or not (
                slot.timeframe == sample.timeframe
                or (sample.timeframe, slot.timeframe) == ("1d", "1w")
            )
        ):
            raise ValueError(f"invalid or duplicate slot key {row['key']}")
        seen.add(slot.key)
    return stored


def _slot(
    sample: TheorySample,
    timeframe: Timeframe,
    split: Split,
    session: date,
    label: Literal["session_close", "week_close", "open_2", "close_minus_1"],
    pairs: tuple[tuple[Bar, Bar], ...],
    as_of: datetime,
    *,
    gaps: int,
    interval: tuple[datetime, datetime] | None = None,
    bars: int,
) -> TheorySlot:
    cutoff = max((bar_available(b, raw, False) for b, raw in pairs), default=None)
    if not pairs:
        status = "MISSING"
    elif any(not _visible(pair, as_of) for pair in pairs):
        status = "PENDING"
    else:
        status = "GAPPED" if gaps else "PRESENT"
    return TheorySlot(
        sample=sample.key,
        timeframe=timeframe,
        split=split,
        session=session,
        slot=label,
        status=status,
        start=interval[0] if interval else pairs[0][0].start_at if pairs else None,
        end=interval[1] if interval else pairs[-1][0].end_at if pairs else None,
        cutoff=cutoff,
        signal_bar_id=pairs[-1][1].bar_id if pairs else None,
        available_bars=bars,
        missing_in_window=gaps,
    )


def _visible(pair: tuple[Bar, Bar] | None, cutoff: datetime) -> bool:
    return (
        pair is not None
        and all(bar.is_final for bar in pair)
        and bar_available(*pair, False) <= cutoff
    )


def _daily_slots(
    sample: TheorySample, bundle: MarketDataBundle, windows: TheoryWindows, lookback: int
) -> Iterable[TheorySlot]:
    by_date = {b.session_date: (b, r) for b, r in zip(bundle.bars, bundle.raw_bars, strict=True)}
    sessions = tuple(d for d in bundle.sessions if d >= bundle.bars[0].session_date)
    weeks: dict[tuple[int, int], list[date]] = defaultdict(list)
    for day in bundle.sessions:
        weeks[week_key(day, bundle.instrument.week_start)].append(day)
    for i, day in enumerate(sessions):
        week_days = weeks[week_key(day, bundle.instrument.week_start)]
        final_day = day == week_days[-1]
        week_pairs = tuple(by_date[d] for d in week_days if d in by_date)
        complete_week = final_day and len(week_pairs) == len(week_days)
        split = windows.split(day)
        if split is None:
            continue
        expected = sessions[max(0, i - lookback + 1) : i + 1]
        pair = by_date.get(day)
        cutoff = bar_available(*pair, False) if pair else bundle.as_of
        missing = sum(not _visible(by_date.get(d), cutoff) for d in expected)
        yield _slot(
            sample,
            "1d",
            split,
            day,
            "session_close",
            (pair,) if pair else (),
            bundle.as_of,
            gaps=missing,
            bars=len(expected) - missing,
        )
        if final_day:
            week_cutoff = max(
                (bar_available(*pair, False) for pair in week_pairs), default=bundle.as_of
            )
            prior_weeks = sum(
                w[-1] <= day and all(_visible(by_date.get(d), week_cutoff) for d in w)
                for w in weeks.values()
            )
            yield _slot(
                sample,
                "1w",
                split,
                day,
                "week_close",
                week_pairs if complete_week else (),
                bundle.as_of,
                gaps=sum(not _visible(by_date.get(d), week_cutoff) for d in week_days),
                bars=prior_weeks,
            )


def _minute_slots(
    sample: TheorySample, bundle: MarketDataBundle, windows: TheoryWindows, lookback: int
) -> Iterable[TheorySlot]:
    by_start = {b.start_at: (b, r) for b, r in zip(bundle.bars, bundle.raw_bars, strict=True)}
    first_bar = bundle.bars[0].start_at
    starts = tuple(stamp for stamp in bundle.expected_bar_starts if stamp >= first_bar)
    calendar = load_calendar(bundle.instrument, windows.development[0], windows.holdout[1])
    sessions = {session.date: session for session in calendar.sessions}
    prefix_by_start = {stamp: i for i, stamp in enumerate(starts)}
    for day in bundle.sessions:
        split = windows.split(day)
        if split is None:
            continue
        if day not in sessions:
            raise ValueError(f"Calendar does not match {sample.key} on {day}")
        width = minutes(sample.timeframe)
        assert width is not None
        today = tuple(intraday_windows(sessions[day], width))
        if len(today) < 4:
            for label in ("open_2", "close_minus_1"):
                yield _slot(
                    sample, sample.timeframe, split, day, label, (), bundle.as_of, gaps=0, bars=0
                )
            continue
        for label, interval in zip(("open_2", "close_minus_1"), (today[1], today[-2]), strict=True):
            stamp = interval[0]
            pair = by_start.get(stamp)
            if pair is not None and pair[0].end_at != interval[1]:
                raise ValueError(f"Bar interval does not match {sample.key} {interval}")
            pos = prefix_by_start.get(stamp)
            if pos is None:
                yield _slot(
                    sample,
                    sample.timeframe,
                    split,
                    day,
                    label,
                    (),
                    bundle.as_of,
                    gaps=0,
                    interval=interval,
                    bars=0,
                )
                continue
            prefix = starts[max(0, pos - lookback + 1) : pos + 1]
            cutoff = bar_available(*pair, False) if pair is not None else bundle.as_of
            missing = sum(not _visible(by_start.get(bar), cutoff) for bar in prefix)
            yield _slot(
                sample,
                sample.timeframe,
                split,
                day,
                label,
                (pair,) if pair else (),
                bundle.as_of,
                gaps=missing,
                interval=interval,
                bars=len(prefix) - missing,
            )


def scoped_observations(
    bundle: MarketDataBundle,
    timeframe: Timeframe,
    first: date,
    last: date,
    delay: int,
) -> Iterable[tuple[SessionSlot, str, datetime | None, Bar | None]]:
    """Raw-grid observations. A derived week's signal is its final daily witness."""
    calendar = load_calendar(bundle.instrument, first, last)
    evidence = SessionEvidence(bundle)
    derived = timeframe == "1w" and bundle.timeframe == "1d"
    days = (
        {item.day: item for item in calendar_slots(calendar, calendar.dates[0], last, "1d", delay)}
        if derived and calendar.dates
        else {}
    )
    for slot in calendar_slots(
        calendar, first, last, timeframe, delay, week_start=bundle.instrument.week_start
    ):
        if derived and slot.verified:
            observations = [evidence.observe(days[day]) for day in slot.sessions]
            if all(row.status == "PRICED" for row in observations):
                yield (
                    slot,
                    "PRICED",
                    max(row.available for row in observations),
                    observations[-1].raw,
                )
            else:
                state = "SLOT_NOT_DUE" if slot.nominal_at > bundle.as_of else "MISSING_BAR"
                yield slot, state, None, None
        else:
            observation = evidence.observe(slot)
            yield slot, observation.status, observation.available, observation.raw


def _scoped_slots(sample, bundle, windows, lookback, timeframe):
    """Derive candidates from the trading clock before looking at priced bars."""
    scope = sample.session_scope
    first = min(bundle.bars[0].session_date, windows.development[0])
    last = windows.holdout[1]
    history = deque(maxlen=lookback)
    for day, stream in groupby(
        scoped_observations(bundle, timeframe, first, last, scope.nominal_delay_minutes),
        key=lambda observation: observation[0].day,
    ):
        today = list(stream)
        split = windows.split(day)
        selected = {}
        if split is not None:
            by_phase = defaultdict(list)
            for i, (slot, _, _, _) in enumerate(today):
                by_phase[slot.phase].append(i)
            for phase, indices in by_phase.items():
                if phase in {None, "SESSION", "WEEK"}:
                    label = (
                        "session_close"
                        if timeframe == "1d"
                        else "week_close"
                        if timeframe == "1w"
                        else "schedule_unverified"
                    )
                    selected[indices[0]] = label
                elif len(indices) == 1:
                    selected[indices[0]] = f"{phase.lower()}_only"
                elif len(indices) == 3:
                    selected[indices[1]] = f"{phase.lower()}_middle"
                else:
                    selected[indices[1]] = f"{phase.lower()}_open_2"
                    selected[indices[-2]] = f"{phase.lower()}_close_minus_1"
        for i, (slot, state, available, raw) in enumerate(today):
            history.append((state, available))
            if i not in selected:
                continue
            cutoff = available or slot.nominal_at
            prefix_cutoff = min(cutoff, bundle.as_of) if cutoff else bundle.as_of
            priced = sum(status == "PRICED" and known <= prefix_cutoff for status, known in history)
            empty = sum(
                status == "VERIFIED_NO_TRADE" and known <= prefix_cutoff
                for status, known in history
            )
            gaps = len(history) - priced - empty
            status = {
                "PRICED": "GAPPED" if gaps else "PRESENT",
                "VERIFIED_NO_TRADE": "VERIFIED_NO_TRADE",
                "CALENDAR_UNVERIFIED": "CALENDAR_UNVERIFIED",
                "SLOT_NOT_DUE": "PENDING",
                "BAR_PENDING": "PENDING",
            }.get(state, "MISSING")
            yield TheorySlot(
                sample=sample.key,
                timeframe=timeframe,
                split=split,
                session=day,
                slot=selected[i],
                status=status,
                start=slot.start,
                end=slot.end,
                cutoff=cutoff,
                signal_bar_id=raw.bar_id if raw else None,
                available_bars=priced,
                verified_empty_in_window=empty,
                missing_in_window=gaps,
                phase=slot.phase,
                session_scope=scope,
                constituent_sessions=slot.sessions if timeframe == "1w" and slot.verified else None,
            )


def freeze_theory_grid(protocol: TheoryGridProtocol, root: Path) -> dict:
    """Bind the protocol to verified snapshots and concrete source bar IDs."""
    samples = {}
    slots = []
    lookback = protocol.baseline.lookback_bars
    for sample in protocol.samples:
        bundle = SnapshotStore(root / sample.root).load(sample.snapshot_id)
        provenance = bundle.provenance
        if not sample.matches(bundle) or provenance.provider in {
            "synthetic_demo",
            "synthetic_fixture",
        }:
            raise ValueError(f"input provenance mismatch for {sample.key}")
        samples[sample.key] = {
            "snapshot_id": sample.snapshot_id,
            "symbol": sample.symbol,
            "feed": provenance.feed,
            "adjustment": provenance.adjustment,
            "price_coordinate_id": provenance.price_coordinate_id,
            "calendar_version": provenance.calendar_version,
            "timeframe": bundle.timeframe,
            "first_session": bundle.bars[0].session_date.isoformat(),
            "last_session": bundle.bars[-1].session_date.isoformat(),
            "bars": len(bundle.bars),
            "as_of": bundle.as_of.isoformat(),
        }
        if protocol.protocol_version == "2":
            samples[sample.key]["asset_type"] = sample.asset_type
        if scope := sample.session_scope:
            windows = protocol.decision_windows[
                "daily" if minutes(sample.timeframe) is None else "intraday"
            ]
            declared = load_calendar(bundle.instrument, windows.development[0], windows.holdout[1])
            if declared.version != scope.calendar_version:
                raise ValueError(f"registered calendar differs for {sample.key}")
            samples[sample.key]["session_scope"] = scope.model_dump(mode="json")
            slots.extend(
                _scoped_slots(sample, bundle, windows, lookback, timeframe=bundle.timeframe)
            )
            if bundle.timeframe == "1d":
                slots.extend(_scoped_slots(sample, bundle, windows, lookback, timeframe="1w"))
        elif bundle.timeframe == "1d":
            slots.extend(_daily_slots(sample, bundle, protocol.decision_windows["daily"], lookback))
        else:
            slots.extend(
                _minute_slots(sample, bundle, protocol.decision_windows["intraday"], lookback)
            )
    counts = Counter((s.sample, s.timeframe, s.split, s.status) for s in slots)
    chosen = {}
    for sample in protocol.samples:
        key = sample.key
        candidates = sorted(
            (
                slot
                for slot in slots
                if slot.sample == key
                and (slot.timeframe == sample.timeframe or slot.session_scope is not None)
                and slot.split == "holdout"
                and slot.status == "PRESENT"
                and slot.available_bars >= protocol.performance.min_prefix_bars
            ),
            key=lambda slot: (digest([protocol.sampling_seed, slot.key]), slot.key),
        )
        performance = [slot.key for slot in candidates if slot.timeframe == sample.timeframe]
        chosen[key] = {
            "eligible_before_analysis": len(performance),
            "performance": performance[: protocol.performance.min_cases],
            "blind": [slot.key for slot in candidates[: protocol.blind_cases_per_sample]],
        }
    payload = {
        "mode": protocol.mode,
        "protocol_digest": digest(protocol.model_dump(mode="json")),
        "baseline": protocol.baseline.model_dump(mode="json"),
        "samples": samples,
        "coverage": [{"cell": key, "slots": count} for key, count in sorted(counts.items())],
        "selection": chosen,
        "slots": [
            {"key": slot.key, **slot.model_dump(mode="json", exclude_none=True)} for slot in slots
        ],
    }
    if protocol.protocol_version == "2":
        phase_counts = Counter(
            (slot.sample, slot.timeframe, slot.split, slot.phase or "UNVERIFIED", slot.status)
            for slot in slots
            if slot.session_scope is not None
        )
        payload["phase_coverage"] = [
            {"cell": key, "slots": count} for key, count in sorted(phase_counts.items())
        ]
    return {**payload, "grid_digest": digest(payload)}
