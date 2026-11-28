import json

import pytest
from conftest import make_pivots

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.indicators import calculate
from elliottwaver.errors import InputError
from elliottwaver.evaluation.decisions import _load_protocol
from elliottwaver.evaluation.features import (
    CLASSICAL_FEATURES,
    candidate_features,
    event_feature_order,
    feature_vector,
)
from elliottwaver.forecast import forecasts_for_brief, validate_model
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import (
    ScoreBreakdown,
    StructureNode,
    WaveParentOption,
    WaveScenario,
    WaveStructure,
)
from elliottwaver.service import engine_rules_version


def test_classical_feature_order_keeps_legacy_and_distinguishes_pending_proofs():
    event = "OUTLOOK_TARGET_FIRST_60M_5B_V1"
    v5 = event_feature_order(event, "5")
    v6 = event_feature_order(event, "6")
    new_columns = {"WXYXZ", "X1_DEVELOPING", "X2_DEVELOPING", "Z_DEVELOPING", *CLASSICAL_FEATURES}
    assert set(v6) - set(v5) == new_columns
    assert [name for name in v6 if name not in new_columns] == v5
    assert len(set(v6)) == len(v6)
    _, points = make_pivots([100, 110, 106], developing=True)
    root = StructureNode(
        node_id="root",
        pattern_type="WXYXZ",
        timeframe="60m",
        direction="UP",
        stage="X2_DEVELOPING",
        points=(),
        status="PENDING",
        verified_depth=1,
    )
    proof = WaveStructure(
        version="classical_structure_v1",
        root_id=root.node_id,
        status="PENDING",
        verified_depth=1,
        nodes=(root,),
    )
    parent = WaveParentOption(
        parent_key="parent",
        parent_pattern="IMPULSE",
        wave_label="4",
        leg_number=4,
        relation="CONTAINED",
        status="PROVISIONAL",
    )
    scenario = WaveScenario(
        scenario_id="s",
        name="s",
        pattern_type="WXYXZ",
        pattern_direction="UP",
        next_leg_bias="UNKNOWN",
        stage="X2_DEVELOPING",
        completed_waves=(),
        developing_tip=points[-1],
        score=ScoreBreakdown(quality_score=50, fit_score=50, coverage=0.5, evidence=()),
        rules=(),
        structure=proof,
        parent_options=(parent,),
    )
    legacy = candidate_features(scenario, 106, 1, feature_version="5")
    classical = candidate_features(scenario, 106, 1, feature_version="6")
    assert not set(legacy) & set(CLASSICAL_FEATURES)
    columns = ["WXYXZ", "X1_DEVELOPING", "X2_DEVELOPING", *CLASSICAL_FEATURES]
    assert feature_vector(columns, {}, classical) == [1, 0, 1, 1, 0, 1, 0, 0, 0]
    with pytest.raises(ValueError, match="Missing classical feature"):
        feature_vector(columns, {}, legacy)

    first = WaveParentOption(
        parent_key="parent-1",
        parent_pattern="IMPULSE",
        wave_label="2",
        leg_number=2,
        relation="EXACT_LEG",
        status="VERIFIED",
        relative_levels=1,
        evidence_bar_ids=("left", "right"),
        parent_node_id="parent-1-root",
        child_node_id="root",
    )
    second = WaveParentOption.model_validate(
        {
            **first.model_dump(),
            "parent_key": "parent-2",
            "parent_pattern": "ZIGZAG_ABC",
            "wave_label": "B",
            "parent_node_id": "parent-2-root",
        }
    )
    unrelated = first.model_copy(update={"child_node_id": "another-proof"})
    same_role = first.model_copy(update={"parent_key": "duplicate"})
    exact = scenario.model_copy(update={"parent_options": (first, second, same_role, unrelated)})
    witnessed = candidate_features(exact, 106, 1, feature_version="6")
    assert witnessed["classical_exact_parent_roles"] == 2
    assert witnessed["classical_conflicting_parent_roles"] == 1


@pytest.mark.parametrize(
    ("profile", "feature_version", "valid"),
    [
        ("classical_v1", "6", True),
        ("classical_v1", "5", False),
        ("hierarchical_v1", "5", True),
        ("hierarchical_v1", "6", False),
    ],
)
def test_research_protocol_binds_feature_version_to_engine(
    tmp_path, profile, feature_version, valid
):
    protocol = {
        "protocol_version": "1",
        "feature_version": feature_version,
        "settings": {"analysis": {"engine_profile": profile}},
        "samples": [
            {
                "symbol": "SPX",
                "asset_type": "INDEX",
                "source_timeframe": "1d",
                "snapshot_id": "a" * 64,
            }
        ],
        "events": ["CLOSE_BAND_5D_V1"],
        "grid": {"start": "2024-01-02", "end": "2024-01-05", "cadence": "EVERY_SESSION"},
    }
    path = tmp_path / "protocol.json"
    path.write_text(json.dumps(protocol))
    if valid:
        assert _load_protocol(path) == protocol
    else:
        with pytest.raises(InputError, match="feature version does not match"):
            _load_protocol(path)


def test_classical_index_models_require_their_own_forward_evidence_and_bins(approved_model):
    model = approved_model()
    settings = Settings(analysis={"engine_profile": "classical_v1"})
    engine = engine_rules_version(settings)
    model.update(engine_version=engine, config_hash=settings.computation_hash)
    with pytest.raises(ValueError, match="feature version does not match"):
        validate_model(model, operational=True)
    model["feature_version"] = "6"
    model["scope"].update(asset_types=["INDEX"], symbols=["SPX"])
    with pytest.raises(ValueError, match="lacks frozen holdout provenance"):
        validate_model(model, operational=True)
    model.update(
        frozen_candidate_id="candidate",
        holdout_source_sha256="a" * 64,
        data_status="SEALED_FORWARD_HOLDOUT",
        study_mode="DECISION_TIME",
        operational_allowed=True,
        frozen_at="2023-12-28T00:00:00Z",
        forward_evidence={
            "seal_id": "b" * 64,
            "receipt_sha256": "c" * 64,
            "receipt_count": 50,
            "sealed_at": "2023-12-29T00:00:00Z",
        },
        actual_span={"label_available_at": "2024-03-02T00:00:00Z"},
    )
    item = model["models"]["CLOSE_BAND_5D_V1"]
    with pytest.raises(ValueError, match="missing index-specific holdout evidence"):
        validate_model(model, operational=True)
    local = {key: [{**bins[0], "low": 0.6}] for key, bins in item["support_bins"].items()}
    item["index_holdout"] = {"SPX": {"eligible": True, "support_bins": local}}
    assert validate_model(model, operational=True)

    bundle = demo_bundle("SPX")
    run = build_brief(
        AnalysisRequest(symbol="SPX", as_of=bundle.as_of, mode="FROZEN_DATA_REPLAY"),
        bundle,
        Settings(),
        include_weekly=False,
        check_windows=False,
    )
    indicators = calculate(run.prepared.bars)
    assert not forecasts_for_brief(run.result, run.prepared, indicators, model)
    # Keep the same price series and isolate the forecast boundary from wave search.
    result = run.result.model_copy(
        update={
            "engine_version": f"{engine}/ew_score_v2/classical_v1",
            "config_hash": settings.computation_hash,
        }
    )
    assert not forecasts_for_brief(
        result, run.prepared, indicators, {**model, "feature_version": "5"}
    )
    (forecast,) = forecasts_for_brief(result, run.prepared, indicators, model)
    assert forecast.status == "UNSUPPORTED_BIN"
    assert forecast.probabilities is None
    item["index_holdout"]["SPX"]["support_bins"] = item["support_bins"]
    (forecast,) = forecasts_for_brief(result, run.prepared, indicators, model)
    assert forecast.status == "APPROVED"
    assert set(forecast.probabilities) == {"UP", "RANGE", "DOWN"}
