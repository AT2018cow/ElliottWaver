"""Bounded early service for mandatory classical subdivisions during geometry search."""

from collections import ChainMap, deque
from collections.abc import Callable, MutableMapping, Sequence

from elliottwaver.engine.hierarchical import (
    BoundedIntervalCache,
    IntervalMatch,
    ProofTree,
    needs_early_running_flat_proof,
)
from elliottwaver.engine.matcher import Candidate, SearchBudget
from elliottwaver.engine.root_retention import Group, candidate_group
from elliottwaver.engine.rules import (
    COMPOUND_PROOF,
    RUNNING_FLAT_PROOF,
    SHORT_C_PROOF,
    SHORT_FIFTH_PROOF,
)

_DIRECT_PROOFS = {SHORT_FIFTH_PROOF, SHORT_C_PROOF, RUNNING_FLAT_PROOF}
_OPTIONAL = 5
_MAX_EARLY_ATTEMPTS = 8
PROOF_FRONTIER_ID = "frontier-proof-v1"

ProofCache = MutableMapping[tuple, IntervalMatch]
Prove = Callable[[Candidate, SearchBudget, ProofCache], ProofTree]


def proof_priority(candidate: Candidate) -> int:
    """This orders proof work, never declares the geometry proved or illegal."""
    required = {
        rule.rule_id
        for rule in candidate.rules
        if rule.status == "PENDING"
        and (
            rule.rule_id in _DIRECT_PROOFS
            or rule.rule_id == COMPOUND_PROOF
            or rule.rule_id.startswith("SEGMENT_EXTREMA_")
        )
    }
    if not required:
        return _OPTIONAL
    if needs_early_running_flat_proof(candidate):
        return 0
    if required & _DIRECT_PROOFS:
        return 1
    if not candidate.developing:
        return 2 if COMPOUND_PROOF not in required else 3
    return 4


def _complete_search(structure: ProofTree) -> bool:
    return structure.status != "SEARCH_LIMITED" and all(
        node.status != "SEARCH_LIMITED"
        and all(
            leg.status != "SEARCH_LIMITED" and leg.reason_code != "BUDGET_EXHAUSTED"
            for leg in node.child_links
        )
        for node in structure.nodes
    )


def proof_schedule(
    candidates: Sequence[Candidate], *, stratified: bool, include_optional: bool = True
) -> list[Candidate]:
    """Service mandatory evidence first, with one turn per family/direction/phase."""
    ranked = sorted(((proof_priority(item), item) for item in candidates), key=lambda row: row[0])
    if not stratified:
        return [item for rank, item in ranked if include_optional or rank < _OPTIONAL]
    mandatory: dict[Group, deque[Candidate]] = {}
    optional = []
    for rank, item in ranked:
        if rank < _OPTIONAL:
            mandatory.setdefault(candidate_group(item), deque()).append(item)
        elif include_optional:
            optional.append(item)
    active = deque(mandatory.values())
    result = []
    while active:
        queue = active.popleft()
        result.append(queue.popleft())
        if queue:
            active.append(queue)
    return [*result, *optional]


class ProofFrontier:
    """Loan existing work, keeping incomplete results out of the durable cache."""

    def __init__(
        self, prove: Prove, shared_cache: BoundedIntervalCache, *, stratified: bool = False
    ):
        self.prove = prove
        self.shared_cache = shared_cache
        self.attempted = 0
        self.expansions = 0
        self.reused = 0
        self.stratified = stratified
        self.groups_attempted: set[Group] = set()
        self._settled: dict[str, tuple[Candidate, ProofTree]] = {}

    def __call__(
        self, candidates: Sequence[Candidate], budget: SearchBudget, allowance: int
    ) -> None:
        jobs = proof_schedule(candidates, stratified=self.stratified, include_optional=False)[
            :_MAX_EARLY_ATTEMPTS
        ]
        remaining = min(allowance, budget.limit - budget.expansions)
        for index, candidate in enumerate(jobs):
            if remaining <= 0:
                break
            # The first candidate gets useful room, but no expensive alternative
            # can spend the whole loan when more candidates await examination.
            grant = max(1, 2 * remaining // (len(jobs) - index + 1))
            work = budget.proof_slice(grant)
            overlay = BoundedIntervalCache(self.shared_cache.maximum_weight)
            self.attempted += 1
            self.groups_attempted.add(candidate_group(candidate))
            structure = self.prove(candidate, work, ChainMap(overlay, self.shared_cache))
            budget.charge_proof_slice(work)
            remaining -= work.expansions
            self.expansions += work.expansions
            if work.truncated or not _complete_search(structure):
                continue
            self._settled[candidate.key] = (candidate, structure)
            for key, match in overlay.items():
                self.shared_cache[key] = match

    def completed(self, candidate: Candidate) -> ProofTree | None:
        item = self._settled.get(candidate.key)
        if item is None:
            return None
        original, structure = item
        # A geometry key identifies the prices, not necessarily the same
        # confirmation receipts. Only the actual witnesses permit reuse.
        if original.points != candidate.points or original.rules != candidate.rules:
            return None
        self.reused += 1
        return structure
