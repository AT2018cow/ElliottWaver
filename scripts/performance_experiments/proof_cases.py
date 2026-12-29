"""Independent rejection and logical-budget checks for proof sharing trials."""

from datetime import timedelta

import pytest
from pydantic import ValidationError

from elliottwaver import service
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import RuleResult, StructureNode


def test_window_cache_has_exact_scope():
    source = demo_bundle("SPX")
    work = SearchBudget(1)
    scales = (1.4,)
    first = service._window_facts(source, scales, True, False, work)
    again = service._window_facts(source, scales, True, False, work)
    assert first[0] is again[0] and first[1] is again[1]
    with pytest.raises(ValueError):
        first[0].atr[15] = 10
    assert service._window_facts(source.model_copy(), scales, True, False, work)[0] is not first[0]
    assert service._window_facts(source, (2.0,), True, False, work)[1] != first[1]


@pytest.mark.parametrize("limit", [249, 250, 251, 500000])
def test_window_budget_and_witnesses(limit, monkeypatch):
    src = demo_bundle("SPX")
    req = AnalysisRequest(symbol="SPX", as_of=src.bars[170].usable_at, mode="FROZEN_DATA_REPLAY")
    prepared = service.prepare_bundle(req, src)
    settings = Settings(analysis={"engine_profile": "classical_v1", "scales": (1.4,)})

    def run(disable):
        work = SearchBudget(limit)
        engine = service.AnalysisService(settings)
        outcomes = []
        for start in [None, prepared.bars[50].session_date]:
            if disable:
                work._window = None
            result = engine.analyze_with_context(
                req.model_copy(update={"start": start}), prepared, shared_budget=work
            )
            outcomes.append(
                (
                    result.result.result_digest,
                    result.ranked_before_display,
                    work.expansions,
                    work.cutoffs.copy(),
                )
            )
        return outcomes

    memo = run(False)
    from elliottwaver.engine.search_facts import PrefixWitnesses

    monkeypatch.setattr(PrefixWitnesses, "_node", lambda self, **kw: StructureNode(**kw))
    assert memo == run(True)


def test_proof_hit_still_rejects_changed_or_forged_rule(monkeypatch):
    from elliottwaver.engine.search_facts import PrefixWitnesses

    original = PrefixWitnesses._node
    checked = []

    def check(self, **kwargs):
        value = original(self, **kwargs)
        if not checked and value.rules and value.points:
            assert original(self, **kwargs) is value
            broken = value.rules[0].model_copy(update={"status": "BAD"})
            changed = {**kwargs, "rules": (broken,)}
            with pytest.raises(ValidationError):
                original(self, **changed)
            with pytest.raises(ValidationError):
                RuleResult.model_validate_json(broken.model_dump_json())
            wrong = value.points[0].model_copy(
                update={"extreme_bar_end_at": value.points[0].pivot.extreme_at}
            )
            with pytest.raises(ValidationError):
                original(self, **{**kwargs, "points": (wrong, *value.points[1:])})
            checked.append(True)
        return value

    monkeypatch.setattr(PrefixWitnesses, "_node", check)
    source = demo_bundle("SPX")
    request = AnalysisRequest(
        symbol="SPX",
        as_of=source.bars[170].usable_at + timedelta(seconds=1),
        mode="FROZEN_DATA_REPLAY",
    )
    service.AnalysisService(
        Settings(analysis={"engine_profile": "classical_v1", "scales": (1.4,)})
    ).analyze_bundle(request, source)
    assert checked
