"""Optional PIT constituent evidence for an issued single-index count."""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from datetime import datetime, time
from math import isfinite
from statistics import median
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import bar_available
from elliottwaver.engine.wave_character import WaveCharacterTape
from elliottwaver.errors import DataError
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.classical_guidance import NATIVE_VOLUME_WINDOWS, character_window_start
from elliottwaver.schemas.index_context import (
    IndexContextDataset,
    WaveConstituentBar,
    WaveConstituentEvidence,
    WaveConstituentMemberEvidence,
    WaveConstituentRoster,
    WaveConstituentWindow,
)
from elliottwaver.schemas.market import Bar, MarketDataBundle
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.timeframes import minutes


def _key(bar: Bar | WaveConstituentBar):
    day = bar.session if isinstance(bar, WaveConstituentBar) else bar.session_date
    return day, bar.start_at, bar.end_at


class _PointInTimePanel:
    def __init__(
        self,
        dataset: IndexContextDataset,
        tape: WaveCharacterTape,
        *,
        market_at: datetime,
        evidence_at: datetime,
        live: bool,
        used_indices: set[int] | None = None,
    ):
        self.tape = tape
        self.bundle = tape.bundle
        self.market_at = market_at
        self.evidence_at = evidence_at
        self.live = live
        self.rosters = dataset.wave_rosters
        self.zone = ZoneInfo(self.bundle.instrument.timezone)
        self.intraday = minutes(self.bundle.timeframe) is not None
        self.roster_days = {}
        self.day_open = {}
        self.row_ids = {}
        self.roster_ids = {}
        rows = self.bundle.raw_bars
        schedule = {
            _key(row) for i, row in enumerate(rows) if used_indices is None or i in used_indices
        }
        if not self.intraday:
            for row in rows:
                self.day_open.setdefault(row.session_date, row.start_at)
        canonical = {}
        if self.intraday or (
            self.bundle.timeframe == "1d"
            and self.bundle.provenance.calendar_version != "synthetic-fixture-v1"
        ):
            try:
                calendar = load_calendar(
                    self.bundle.instrument, rows[0].session_date, rows[-1].session_date
                )
            except DataError:
                calendar = None
            if calendar is not None:
                daily = {} if self.intraday else {row.session_date: _key(row) for row in rows}
                for session in calendar.sessions:
                    if self.intraday:
                        self.day_open[session.date] = session.open_at
                    elif session.date in daily:
                        key = (session.date, session.open_at, session.close_at)
                        if daily[session.date] in schedule:
                            canonical[key] = daily[session.date]
                        self.day_open[session.date] = session.open_at
        visible = {}
        for item in dataset.wave_bars:
            bar_key = _key(item)
            target = bar_key if bar_key in schedule else canonical.get(bar_key)
            if (
                item.timeframe != self.bundle.timeframe
                or item.end_at > market_at
                or max(item.available_at, item.received_at) > evidence_at
                or target is None
            ):
                continue
            key = (target, item.symbol, item.source)
            prior = visible.get(key)
            if prior is None or item.revision > prior[0]:
                visible[key] = (item.revision, item)
            elif item.revision == prior[0]:
                # Two representations of a daily slot may normalize to one bar.
                # Do not resolve conflicting equal revisions by file order.
                visible[key] = (item.revision, None)
        self.series = {}
        for (bar_key, symbol, _), (_, row) in visible.items():
            key = (bar_key, symbol)
            # More than one provider for one member slot is not an implicit fallback.
            self.series[key] = row if key not in self.series else None

    def _roster(self, day) -> WaveConstituentRoster | None:
        if day in self.roster_days:
            return self.roster_days[day]
        boundary = self.day_open.get(day)
        if boundary is None:
            if self.intraday:
                self.roster_days[day] = None
                return None
            boundary = datetime.combine(day, time.min, self.zone)
        cutoff = min(self.evidence_at, boundary)
        by_source = {}
        for row in self.rosters:
            if row.effective_from <= day and row.received_at <= cutoff:
                prior = by_source.get(row.source)
                if prior is None or (row.effective_from, row.revision) > (
                    prior.effective_from,
                    prior.revision,
                ):
                    by_source[row.source] = row
        valid = [r for r in by_source.values() if day <= r.effective_through]
        chosen = valid[0] if len(valid) == 1 else None
        self.roster_days[day] = chosen
        return chosen

    def cohort(self, first: int, last: int):
        starts, ends = self.bundle.raw_bars[first], self.bundle.raw_bars[last]
        sessions = self.bundle.sessions
        since = starts.start_at.astimezone(self.zone).date()
        i, j = bisect_left(sessions, since), bisect_right(sessions, ends.session_date)
        if i == j:
            return "MISSING_ROSTER", {}, (), None
        rosters = tuple(self._roster(day) for day in sessions[i:j])
        if any(r is None for r in rosters):
            return "MISSING_ROSTER", {}, (), None
        first_roster = rosters[0]
        members = {m.symbol: m.weight for m in first_roster.members}
        ids = []
        for roster in rosters:
            key = (roster.source, roster.effective_from, roster.revision)
            if key in self.roster_ids:
                evidence_id = self.roster_ids[key]
            else:
                evidence_id = self.roster_ids[key] = roster.evidence_id
            if evidence_id not in ids:
                ids.append(evidence_id)
            if roster is not first_roster and (
                roster.source != first_roster.source
                or {m.symbol for m in roster.members} != members.keys()
            ):
                return "MEMBERSHIP_CHANGED", {}, tuple(ids), None
        return "OBSERVED", members, tuple(ids), max(r.received_at for r in rosters)

    def window(self, indices: Sequence[int], *, volume: bool) -> WaveConstituentWindow:
        raw = self.bundle.raw_bars
        minutes = [self.tape.active_minutes[i] for i in indices] if volume else []
        return WaveConstituentWindow(
            bar_ids=tuple(raw[i].bar_id for i in indices),
            start_at=raw[indices[0]].start_at,
            end_at=raw[indices[-1]].end_at,
            trading_minutes=sum(minutes) if minutes and all(m and m > 0 for m in minutes) else None,
        )

    def sample(self, symbol, weight, indices, *, volume: bool):
        rows = tuple(self.series.get((_key(self.bundle.raw_bars[i]), symbol)) for i in indices)
        if any(row is not None and not row.is_final for row in rows):
            return None, True
        if any(row is None for row in rows):
            return None, False
        if len({(row.source, row.basis) for row in rows}) != 1:
            return None, False
        source = rows[0]
        if volume:
            if len({row.volume_unit for row in rows}) != 1 or any(
                row.volume is None or row.volume <= 0 for row in rows
            ):
                return None, False
            reference = median(row.volume for row in rows[:3])
            compared = median(row.volume for row in rows[3:])
            if not isfinite(compared / reference):
                return None, False
        else:
            reference, compared = (row.close for row in rows)
            if reference is None or compared is None:
                return None, False
        ids = []
        for item in rows:
            key = (_key(item), item.symbol, item.source, item.revision)
            if key not in self.row_ids:
                self.row_ids[key] = item.evidence_id
            ids.append(self.row_ids[key])
        return WaveConstituentMemberEvidence(
            symbol=symbol,
            weight=weight,
            input_ids=tuple(ids),
            source=source.source,
            basis=source.basis,
            volume_unit=source.volume_unit if volume else None,
            reference=reference,
            compared=compared,
            known_at=max(max(row.available_at, row.received_at) for row in rows),
        ), False

    def evaluate(
        self,
        left: Sequence[int],
        right: Sequence[int],
        *,
        scenario_id: str,
        method: str,
        label: str,
        direction: str | None,
        min_coverage: float,
        known_at: datetime,
        dataset_sha: str,
    ) -> WaveConstituentEvidence:
        volume = direction is None
        windows = (self.window(left, volume=volume), self.window(right, volume=volume))
        indices = (*left, *right)
        known_at = max(
            known_at,
            *(
                bar_available(self.bundle.bars[i], self.bundle.raw_bars[i], self.live)
                for i in indices
            ),
        )
        core = dict(
            scenario_id=scenario_id,
            method=method,
            label=label,
            direction=direction,
            min_coverage=min_coverage,
            dataset_sha256=dataset_sha,
            timeframe=self.bundle.timeframe,
            windows=windows,
        )
        if volume and (
            windows[0].trading_minutes is None
            or windows[0].trading_minutes != windows[1].trading_minutes
        ):
            return WaveConstituentEvidence(
                **core, known_at=self.evidence_at, status="UNMATCHED_DURATION"
            )
        status, members, rosters, roster_at = self.cohort(indices[0], indices[-1])
        if status != "OBSERVED":
            return WaveConstituentEvidence(
                **core,
                known_at=self.evidence_at,
                status=status,
                roster_ids=rosters,
            )
        samples, partial = [], 0
        for name, weight in sorted(members.items()):
            sample, unfinished = self.sample(name, weight, indices, volume=volume)
            partial += unfinished
            if sample is not None:
                samples.append(sample)
        known_at = max(known_at, roster_at, *(row.known_at for row in samples))
        if len({(row.source, row.volume_unit) for row in samples}) > 1:
            return WaveConstituentEvidence(
                **core,
                known_at=self.evidence_at,
                status="MIXED_SOURCE",
                roster_ids=rosters,
            )
        coverage = len(samples) / len(members)
        weight = sum(row.weight for row in samples)
        weight_coverage = min(1.0, weight)
        value = None
        if samples and min(coverage, weight_coverage) >= min_coverage:
            if volume:
                value = sum(
                    (row.weight / weight) * (row.compared / row.reference) for row in samples
                )
            else:
                sign = 1 if direction == "UP" else -1
                value = sum(sign * (row.compared - row.reference) > 0 for row in samples) / len(
                    samples
                )
        return WaveConstituentEvidence(
            **core,
            known_at=known_at if len(samples) == len(members) else self.evidence_at,
            roster_ids=rosters,
            members=len(members),
            partial_members=partial,
            samples=tuple(samples),
            coverage=coverage,
            weight_coverage=weight_coverage,
            status="OBSERVED" if value is not None else "INSUFFICIENT_COVERAGE",
            value=value,
        )


def describe_wave_constituents(
    brief: Brief,
    result: AnalysisResult,
    bundle: MarketDataBundle,
    dataset: IndexContextDataset | None,
    dataset_sha: str | None,
    minimum: float,
) -> tuple[WaveConstituentEvidence, ...]:
    if (
        dataset is None
        or dataset_sha is None
        or dataset.symbol != brief.symbol
        or not (dataset.wave_rosters or dataset.wave_bars)
        or brief.input_snapshot_id != bundle.snapshot_id
        or result.input_snapshot_id != brief.input_snapshot_id
    ):
        return ()
    evidence_at = brief.evidence_as_of or brief.as_of
    tape = WaveCharacterTape(bundle)
    scenarios = {row.scenario_id: row for row in result.scenarios}
    planned = []
    common = {"min_coverage": minimum, "dataset_sha": dataset_sha}
    for card in brief.cards:
        guide, scenario = card.classical_guidance, scenarios.get(card.scenario_id)
        if guide is None or scenario is None or guide != scenario.classical_guidance:
            continue
        for leg in guide.leg_character:
            first, last = leg.left.bar_index, leg.right.bar_index
            if last >= len(bundle.bars) or not tape.continuous(first, last):
                continue
            if (leg.left.bar_id, leg.right.bar_id) != (
                bundle.raw_bars[first].bar_id,
                bundle.raw_bars[last].bar_id,
            ):
                continue
            if leg.left.price == leg.right.price:
                continue
            planned.append(
                (
                    (first,),
                    (last,),
                    dict(
                        scenario_id=card.scenario_id,
                        method="LEG_BREADTH",
                        label=leg.label,
                        direction="UP" if leg.right.price > leg.left.price else "DOWN",
                        known_at=leg.known_at,
                    ),
                )
            )
        points = {p.label: p.pivot for p in scenario.completed_waves}
        for item in guide.character_comparisons:
            if (
                item.clause != "G13"
                or item.status not in {"NO_VOLUME", "NONCOMPARABLE"}
                or item.known_at is None
            ):
                continue
            labels, placements = NATIVE_VOLUME_WINDOWS[item.method]
            if not all(label in points for label in labels):
                continue
            a, b, c, d = (points[label].index for label in labels)
            if not (0 <= a < b <= c < d < len(bundle.bars)) or min(b - a, d - c) < 3:
                continue
            first = character_window_start(a, b, placements[0])
            second = character_window_start(c, d, placements[1])
            planned.append(
                (
                    range(first, first + 3),
                    range(second, second + 3),
                    dict(
                        scenario_id=card.scenario_id,
                        method=item.method.replace("NATIVE_VOLUME", "VOLUME_PROXY"),
                        label=f"{labels[-1]}/{labels[1]}",
                        direction=None,
                        known_at=item.known_at,
                    ),
                )
            )
    if not planned:
        return ()
    support = {i for left, right, _ in planned for indices in (left, right) for i in indices}
    panel = _PointInTimePanel(
        dataset,
        tape,
        market_at=brief.as_of,
        evidence_at=evidence_at,
        live=brief.mode == "LIVE",
        used_indices=support,
    )
    return tuple(
        panel.evaluate(left, right, **common, **request) for left, right, request in planned
    )
