"""Freeze a slot denominator without inspecting the engine's wave counts."""

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import AwareDatetime, Field, model_validator

from elliottwaver.data.calendar import load_calendar, week_key
from elliottwaver.data.periods import bar_available, intraday_windows
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import Bar, Contract, MarketDataBundle
from elliottwaver.util import digest

Split = Literal["development", "calibration", "holdout"]
Coverage = Literal["PRESENT", "MISSING", "PENDING", "GAPPED"]
SPLITS: tuple[Split, ...] = ("development", "calibration", "holdout")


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


class TheorySample(Contract):
    key: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    timeframe: Literal["1d", "15m"]
    feed: str = Field(min_length=1)
    adjustment: str = Field(min_length=1)
    root: Path
    snapshot_id: str = Field(pattern=r"^[a-f0-9]{64}$")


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
    protocol_version: Literal["1"]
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
        return self


class TheorySlot(Contract):
    sample: str
    timeframe: Literal["1d", "1w", "15m"]
    split: Split
    session: date
    slot: Literal["session_close", "week_close", "open_2", "close_minus_1"]
    status: Coverage
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    cutoff: AwareDatetime | None = None
    signal_bar_id: str | None = None
    available_bars: int = Field(0, ge=0)
    missing_in_window: int = Field(0, ge=0)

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
    for row in payload["slots"]:
        slot = TheorySlot.model_validate({k: v for k, v in row.items() if k != "key"})
        if slot.key != row["key"] or slot.key in seen:
            raise ValueError(f"invalid or duplicate slot key {row['key']}")
        seen.add(slot.key)
    return stored


def _slot(
    sample: TheorySample,
    timeframe: Literal["1d", "1w", "15m"],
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
        today = tuple(intraday_windows(sessions[day], 15))
        if len(today) < 4:
            for label in ("open_2", "close_minus_1"):
                yield _slot(sample, "15m", split, day, label, (), bundle.as_of, gaps=0, bars=0)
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
                    "15m",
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
                "15m",
                split,
                day,
                label,
                (pair,) if pair else (),
                bundle.as_of,
                gaps=missing,
                interval=interval,
                bars=len(prefix) - missing,
            )


def freeze_theory_grid(protocol: TheoryGridProtocol, root: Path) -> dict:
    """Bind the protocol to verified snapshots and concrete source bar IDs."""
    samples = {}
    slots = []
    lookback = protocol.baseline.lookback_bars
    for sample in protocol.samples:
        bundle = SnapshotStore(root / sample.root).load(sample.snapshot_id)
        provenance = bundle.provenance
        if (
            bundle.instrument.asset_type != "INDEX"
            or bundle.instrument.canonical_symbol != sample.symbol
            or bundle.timeframe != sample.timeframe
            or provenance.provider in {"synthetic_demo", "synthetic_fixture"}
            or provenance.feed != sample.feed
            or provenance.adjustment != sample.adjustment
        ):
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
        if bundle.timeframe == "1d":
            slots.extend(_daily_slots(sample, bundle, protocol.decision_windows["daily"], lookback))
        else:
            slots.extend(
                _minute_slots(sample, bundle, protocol.decision_windows["intraday"], lookback)
            )
    counts = Counter((s.sample, s.timeframe, s.split, s.status) for s in slots)
    chosen = {}
    for key in samples:
        candidates = sorted(
            (
                slot.key
                for slot in slots
                if slot.sample == key
                and slot.timeframe != "1w"
                and slot.split == "holdout"
                and slot.status == "PRESENT"
                and slot.available_bars >= protocol.performance.min_prefix_bars
            ),
            key=lambda key: (digest([protocol.sampling_seed, key]), key),
        )
        chosen[key] = {
            "eligible_before_analysis": len(candidates),
            "performance": candidates[: protocol.performance.min_cases],
            "blind": candidates[: protocol.blind_cases_per_sample],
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
    return {**payload, "grid_digest": digest(payload)}
