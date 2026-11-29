"""Bounded, deterministic admission of exact geometry candidates, not a proof rank."""

from __future__ import annotations

from collections import Counter
from heapq import heappop, heappush
from typing import TYPE_CHECKING

from elliottwaver.engine.templates import CLASSICAL_TEMPLATES
from elliottwaver.schemas.wave import RetainedCandidateGroup, RootRetention

if TYPE_CHECKING:
    from elliottwaver.engine.matcher import Candidate

_STRATA = (("COMPLETE", 1), ("COMPLETE", -1), ("DEVELOPING", 1), ("DEVELOPING", -1))
_GROUPS = tuple(
    (phase, direction, t.name) for t in CLASSICAL_TEMPLATES for phase, direction in _STRATA
)
Group = tuple[str, int, str]
Priority = tuple[int, int, int, int, str]


def candidate_group(candidate: Candidate) -> Group:
    return (
        "DEVELOPING" if candidate.developing else "COMPLETE",
        candidate.direction,
        candidate.template.name,
    )


def _priority(candidate: Candidate) -> Priority:
    # Prefer later, better populated geometry within a bucket. This is not the
    # business score and in particular never promotes a PENDING proof to a PASS.
    return (
        len(candidate.completed),
        sum(rule.status == "PASS" for rule in candidate.rules),
        candidate.points[-1].index,
        candidate.points[0].index,
        candidate.key,
    )


class CandidateReservoir:
    """Empty quotas are lendable. Heaps contain only retained candidate keys."""

    def __init__(self, capacity: int, retained: dict[str, Candidate]):
        self.capacity = capacity
        self.retained = retained
        self.peak = 0
        self._fine_buckets = capacity >= len(_GROUPS)
        if self._fine_buckets:
            buckets = _GROUPS
        elif capacity >= len(_STRATA):
            buckets = _STRATA
        elif capacity >= 2:
            buckets = ((1,), (-1,))
        else:
            buckets = ((),)
        quota, extra = divmod(capacity, len(buckets))
        if capacity < len(_STRATA):
            extra = 0  # An odd seat is shared, not reserved for one direction.
        self._quotas = {bucket: quota + (i < extra) for i, bucket in enumerate(buckets)}
        self._heaps: dict[tuple, list[Priority]] = {bucket: [] for bucket in buckets}
        self._replaced: Counter[Group] = Counter()
        self._declined: Counter[Group] = Counter()

    def _bucket(self, group: Group) -> tuple:
        # Tiny caps preserve the direction/closed distinction before spelling
        # out all families. They cannot retain every legal family at once.
        if self._fine_buckets:
            return group
        if self.capacity >= len(_STRATA):
            return group[:2]
        return group[1:2] if self.capacity >= 2 else ()

    def offer(self, candidate: Candidate) -> bool:
        """Admit a previously absent exact key. False means the offer did not fit."""
        group = candidate_group(candidate)
        bucket = self._bucket(group)
        priority = _priority(candidate)
        if len(self.retained) == self.capacity:
            entitled = len(self._heaps[bucket]) < self._quotas[bucket]
            challengers = (
                (heap[0], donor)
                for donor, heap in self._heaps.items()
                if heap and (len(heap) > self._quotas[donor] or (donor == bucket and not entitled))
            )
            victim = min(challengers, default=None)
            if victim is None or (not entitled and victim[0] >= priority):
                self._declined[group] += 1
                return False
            _, donor = victim
            evicted = self.retained.pop(heappop(self._heaps[donor])[-1])
            self._replaced[candidate_group(evicted)] += 1
        heappush(self._heaps[bucket], priority)
        self.retained[candidate.key] = candidate
        self.peak = max(self.peak, len(self.retained))
        return True

    def diagnostics(self, proof_reserve: int) -> RootRetention:
        counts = Counter(candidate_group(candidate) for candidate in self.retained.values())
        return RootRetention(
            capacity=self.capacity,
            peak=self.peak,
            proof_reserve=proof_reserve,
            groups=tuple(
                RetainedCandidateGroup(
                    pattern=pattern,
                    direction="UP" if direction == 1 else "DOWN",
                    phase=phase,
                    retained=counts[group],
                    replaced=self._replaced[group],
                    declined=self._declined[group],
                )
                for group in _GROUPS
                if counts[group] or self._replaced[group] or self._declined[group]
                for phase, direction, pattern in (group,)
            ),
        )
