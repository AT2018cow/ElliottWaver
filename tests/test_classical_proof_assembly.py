from elliottwaver import service
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.hierarchical import AssembledStructure
from elliottwaver.schemas.market import AnalysisRequest


def test_quality_filter_omits_only_the_report_wrapper_not_the_proof(monkeypatch):
    source = demo_bundle("SPX")
    cutoff = source.bars[170].usable_at
    request = AnalysisRequest(symbol="SPX", as_of=cutoff, mode="FROZEN_DATA_REPLAY")
    settings = Settings(
        analysis={"engine_profile": "classical_v1", "scales": (1.4,)},
        scoring={"min_quality": 100, "min_coverage": 0},
    )
    originals = service.assemble_structure, AssembledStructure.materialize
    proofs = []
    wrappers = []

    def assembled(*args, **kwargs):
        outcome = originals[0](*args, **kwargs)
        proofs.append(outcome)
        return outcome

    def materialize(proof):
        wrappers.append(proof)
        return originals[1](proof)

    monkeypatch.setattr(service, "assemble_structure", assembled)
    monkeypatch.setattr(AssembledStructure, "materialize", materialize)
    result = service.AnalysisService(settings).analyze_bundle(request, source)
    assert proofs and all(proof.nodes for proof in proofs)
    assert not result.scenarios
    assert any(warning.startswith("EXCLUDED_STRUCTURE:") for warning in result.warnings)
    assert {id(proof) for proof in proofs}.isdisjoint(id(proof) for proof in wrappers)
