"""Successive 15-minute OHLC prefixes, archived through the production history path."""

import json
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

import elliottwaver.brief as briefing
from elliottwaver.brief import (
    _count_key,
    _select_cards,
    attach_previous,
    build_brief,
    compare_decisions,
)
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError
from elliottwaver.evaluation.decisions import evaluate_protocol
from elliottwaver.evaluation.features import CLASSICAL_FEATURE_VERSION
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import WaveParentOption
from elliottwaver.visualization.brief_formatter import (
    publish_brief,
    read_brief_report,
    read_issuance,
)

_SEGMENT = (108, 100, 120, 110, 150, 144, 147, 140, 147, 144, 152, 148)
_B8 = 116


def _settings():
    return Settings(
        analysis=dict(
            engine_profile="classical_v1", scales=(0.2, 2.0), top_k=20, min_anchor_bars=6
        ),
        search=dict(max_subwave_depth=1, max_expansions=30000),
        scoring=dict(min_quality=0, min_coverage=0),
        index_guidance=dict(enabled=False),
    )


def _price_path(suffix, *, segment=_SEGMENT):
    base = demo_bundle("SPX", timeframe="15m")
    prices = [107.0] * 105 + [*segment, *suffix]
    rows = tuple(
        bar.model_copy(
            update=dict(
                open=p, high=p, low=p, close=p, amount=bar.volume * p, observed_at=bar.end_at
            )
        )
        for bar, p in zip(base.bars[: len(prices)], prices, strict=True)
    )
    expected = tuple(item.start_at for item in rows)
    settings = _settings()

    def run(index, *, bars=rows, receipt=None):
        cutoff = rows[index].usable_at
        source = base.model_copy(
            update=dict(
                bars=bars,
                raw_bars=bars,
                as_of=bars[-1].usable_at,
                expected_bar_starts=expected,
                provenance=base.provenance.model_copy(update={"basis_date": bars[-1].session_date}),
            )
        )
        return build_brief(
            AnalysisRequest(
                symbol="SPX",
                timeframe="15m",
                as_of=cutoff,
                mode="LIVE" if receipt else "FROZEN_DATA_REPLAY",
                evidence_as_of=receipt,
            ),
            source,
            settings,
            include_weekly=False,
            check_windows=False,
            outlook_issued_at=receipt,
        )

    return rows, run


def _compare(before, after, *, current=None, result=None, previous_visible_at=None):
    return compare_decisions(
        before.brief,
        current or after.brief,
        previous_result=before.result,
        current_result=result or after.result,
        previous_source=before.source,
        current_source=after.source,
        previous_visible_at=previous_visible_at,
    )


def test_archived_intraday_history_distinguishes_tip_movement_and_ranked_promotion(tmp_path):
    _, run = _price_path([154, 156, 160, 164])
    early, extended = run(_B8), run(_B8 + 1)
    assert early.brief.cards[0].pattern_type == "IMPULSE"
    assert early.result.scenarios[0].developing_tip.price == 152
    assert extended.result.scenarios[0].developing_tip.price == 154
    assert early.brief.cards[0].structure_key == extended.brief.cards[0].structure_key
    comparison = _compare(early, extended)
    assert comparison.change == comparison.structure_change == "TIP_MOVED"
    assert {item.pattern_type: item.status for item in comparison.grouping_followups} == {
        "IMPULSE": "NO_HIT",
        "FLAT": "INVALIDATED",
    }
    assert comparison.events[0]["first_difference"] == "developing_tip"
    assert early.brief.brief_digest != extended.brief.brief_digest

    first, second = run(_B8 + 3), run(_B8 + 4)
    assert first.brief.cards[0].pattern_type == "DIAGONAL"
    assert first.brief.cards[1].pattern_type == second.brief.cards[0].pattern_type == "IMPULSE"
    assert first.brief.cards[1].structure_key == second.brief.cards[0].structure_key
    prior_path = publish_brief(first, tmp_path / "reports", ("md",))
    history = HistoryStore(tmp_path / "cache")
    history.register(first.brief, prior_path)
    older_row = history.previous(second.brief)
    assert older_row["brief_digest"] == first.brief.brief_digest
    previous, previous_result = history.load_report(older_row)
    updated = attach_previous(
        second,
        previous,
        str(prior_path),
        previous_source=first.source,
        previous_result=previous_result,
        current_source=second.source,
    )
    issued = publish_brief(updated, tmp_path / "reports", ("md", "html"), renderer="svg")
    loaded, _ = read_brief_report(issued)
    assert loaded.previous.change == loaded.previous.structure_change == "ALTERNATE_PROMOTED"
    switch = loaded.previous.events[0]
    assert switch["promoted_from"] == "CARD"
    assert switch["previous_alternate"] == previous.cards[1].scenario_id
    assert read_brief_report(prior_path)[0].brief_digest == first.brief.brief_digest
    for file in ("report.md", "index.html"):
        assert "原备选成为主选" in (issued / file).read_text()


def test_stage_progression_checks_original_endpoints_not_only_timestamps():
    rows, run = _price_path([150, 142, 145, 137, 163, 142])
    early, latest = run(_B8 + 5), run(_B8 + 6)
    comparison = _compare(early, latest)
    assert comparison.change == "STAGE_ADVANCED"
    assert early.brief.cards[0].stage == "W5_DEVELOPING"
    assert latest.brief.cards[0].stage == "COMPLETE"

    index = 106  # 100-point origin, the original exchange slot is unchanged.
    revised = rows[index].model_copy(update={"volume": rows[index].volume + 90})
    updated = run(_B8 + 6, bars=(*rows[:index], revised, *rows[index + 1 :]))
    assert latest.result.scenarios[0].completed_waves[0].pivot.extreme_at == revised.start_at
    assert revised.bar_id != rows[index].bar_id
    baseline = latest.result.scenarios[0]
    counterpart = next(
        item
        for item in updated.qualified
        if (item.pattern_type, item.stage) == (baseline.pattern_type, baseline.stage)
        and [wave.pivot.price for wave in item.completed_waves]
        == [wave.pivot.price for wave in baseline.completed_waves]
    )
    # Hold candidate rank constant to isolate the revised endpoint identity.
    result = updated.result.model_copy(update={"scenarios": (counterpart,)})
    current = updated.brief.model_copy(update={"cards": _select_cards(result, updated.prepared)})
    changed = _compare(early, updated, current=current, result=result)
    assert changed.change == "DATA_REVISED"
    assert changed.structure_change == "COUNT_CHANGED"
    assert changed.events[0]["first_difference"] == "fixed_endpoint_identity"


def test_comparison_only_promotes_the_matching_issued_grouping(tmp_path):
    _, run = _price_path([149, 146])
    early, latest = run(_B8), run(_B8 + 2)
    (group,) = early.brief.grouping_alternatives
    assert group.flat.original_rank is None
    path = publish_brief(early, tmp_path, ())
    issued, _ = read_brief_report(path)
    assert issued.grouping_alternatives[0].flat.structure_key == group.flat.structure_key
    flat = next(
        item
        for item in latest.qualified
        if item.pattern_type == "FLAT"
        and _count_key(item, latest.prepared, "SPX", "15m") == group.flat.count_key
    )
    assert flat.scenario_id != group.flat.scenario_id

    # Isolate promotion from ranking by giving the real, continuing flat first place.
    prior = replace(early, brief=issued)
    result = latest.result.model_copy(update={"scenarios": (flat,)})
    (card,) = _select_cards(result, latest.prepared)
    current = latest.brief.model_copy(update={"cards": (card,)})
    comparison = _compare(prior, latest, current=current, result=result)
    assert comparison.change == "ALTERNATE_PROMOTED"
    assert comparison.events[0]["promoted_from"] == "GROUPING"
    assert comparison.events[0]["previous_alternate"] == group.flat.scenario_id

    # An incompatible verified parent cannot inherit the earlier interpretation.
    proof = WaveParentOption(
        parent_key="different",
        parent_pattern="ZIGZAG_ABC",
        wave_label="A",
        leg_number=1,
        relation="EXACT_LEG",
        status="VERIFIED",
        relative_levels=1,
        evidence_bar_ids=("parent-start", "parent-end"),
        parent_node_id="parent",
        child_node_id="child",
    )
    old = issued.model_copy(
        update={
            "grouping_alternatives": (
                group.model_copy(
                    update={
                        "flat": group.flat.model_copy(
                            update={
                                "structure_key": "different-structure",
                                "structure_evidence": group.flat.structure_evidence.model_copy(
                                    update={"parent_roles": ("another-verified-parent-role",)}
                                ),
                            }
                        )
                    }
                ),
            )
        }
    )
    prior = replace(prior, brief=old)
    foreign = current.model_copy(
        update={
            "cards": (
                card.model_copy(
                    update={
                        "structure_key": "new-different-structure",
                        "parent_options": (proof,),
                    }
                ),
            )
        }
    )
    mismatch = _compare(prior, latest, current=foreign, result=result)
    assert mismatch.structure_change == "COUNT_CHANGED"


def test_live_intraday_history_does_not_hard_invalidate_with_an_unreceived_bar(monkeypatch):
    rows, run = _price_path([96, 97])
    now = rows[_B8].usable_at

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(briefing, "datetime", Clock)
    early = run(_B8, receipt=now)
    old = early.brief.cards[0]
    assert any(item.kind == "INVALIDATION" and item.price == 100 for item in old.conditions)
    nominal = rows[_B8 + 2].usable_at
    received = nominal + timedelta(seconds=10)
    late = rows[_B8 + 1].model_copy(update={"observed_at": received})
    source = (*rows[: _B8 + 1], late, rows[_B8 + 2])
    now = nominal
    early_followup = run(_B8 + 2, bars=source, receipt=now)
    unseen = _compare(early, early_followup, previous_visible_at=early.brief.as_of)
    assert unseen.change != "HARD_INVALIDATED"
    assert not unseen.triggered_conditions
    assert [
        (event["bar_id"], event["status"])
        for event in unseen.events
        if event.get("kind") == "INVALIDATION"
    ] == [(rows[_B8 + 2].bar_id, "OBSERVED_AFTER_GAP")]
    now = received
    late_followup = run(_B8 + 2, bars=source, receipt=now)
    arrived = _compare(early, late_followup, previous_visible_at=early.brief.as_of)
    assert arrived.change == "HARD_INVALIDATED"
    (event,) = (item for item in arrived.events if item.get("kind") == "INVALIDATION")
    assert (event["bar_id"], event["observable_at"]) == (late.bar_id, received.isoformat())


def test_intraday_history_uses_the_verified_live_publication_boundary(tmp_path, monkeypatch):
    rows, run = _price_path([96, 106])
    first_hit = rows[_B8 + 1]
    now = rows[_B8].usable_at

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    def unavailable(*_args, **_kwargs):
        raise DataError("no verified forward calendar")

    monkeypatch.setattr(briefing, "datetime", Clock)
    with monkeypatch.context() as patch:
        patch.setattr("elliottwaver.outlook.load_calendar", unavailable)
        early = run(_B8, receipt=now)
    assert early.brief.outlook.status == "UNAVAILABLE" and not early.brief.outlook.periods
    assert any(
        item.kind == "INVALIDATION" and item.price == 100
        for item in early.brief.cards[0].conditions
    )
    now = rows[_B8 + 2].usable_at
    after = run(_B8 + 2, receipt=now)
    for key, readable_at, should_trigger in (
        ("before_hit", first_hit.start_at, True),
        ("mid_bar", first_hit.start_at + timedelta(minutes=1), False),
        ("after_hit", first_hit.end_at + timedelta(minutes=1), False),
    ):
        folder = publish_brief(early, tmp_path / key, (), clock=lambda t=readable_at: t)
        before, before_result = read_brief_report(folder)
        assert read_issuance(folder, before) == readable_at
        updated = attach_previous(
            after,
            before,
            str(folder),
            previous_source=early.source,
            current_source=after.source,
            previous_result=before_result,
        ).brief.previous
        invalidations = [event for event in updated.events if event.get("kind") == "INVALIDATION"]
        assert (updated.change == "HARD_INVALIDATED") == should_trigger
        assert [event["bar_id"] for event in invalidations] == (
            [first_hit.bar_id] if should_trigger else []
        )
        assert all(
            hit.observable_at >= readable_at for f in updated.grouping_followups for hit in f.hits
        )
    assert not _compare(early, after).triggered_conditions


@pytest.mark.parametrize("inside_gap", (True, False))
def test_intraday_grouping_gap_is_active_until_its_close(inside_gap):
    rows, run = _price_path([154, 156, 160, 164])
    before, after = run(_B8), run(_B8 + 2)
    missing, later = rows[_B8 + 1 : _B8 + 3]
    issued_at = missing.end_at - timedelta(minutes=10 if inside_gap else 0)
    assert missing.end_at == later.start_at
    source = (*after.source.bars[: _B8 + 1], *after.source.bars[_B8 + 2 :])
    absent = after.source.model_copy(update={"bars": source, "raw_bars": source})
    previous = before.brief.model_copy(
        update={"outlook": before.brief.outlook.model_copy(update={"issued_at": issued_at})}
    )
    comparison = compare_decisions(
        previous, after.brief, previous_source=before.source, current_source=absent
    )
    flat = next(item for item in comparison.grouping_followups if item.pattern_type == "FLAT")
    (hit,) = flat.hits
    assert flat.status == ("INCOMPLETE" if inside_gap else "INVALIDATED")
    assert hit.after_gap == inside_gap and hit.bar_id == later.bar_id


@pytest.mark.parametrize(
    ("segment", "suffix", "change", "is_switch"),
    [
        (
            (108, 100, 120, 120, 110, 110, 129, 129, 140, 142, 150, 150),
            (139, 139, 139, 139, 139, 139),
            "STAGE_ADVANCED",
            False,
        ),
        (_SEGMENT, (150, 142, 145, 137, 163, 142), "COUNT_CHANGED", True),
    ],
    ids=("same-diagonal-advances", "impulse-replaced-by-diagonal"),
)
def test_intraday_replay_distinguishes_stage_advance_from_primary_switch(
    tmp_path, segment, suffix, change, is_switch
):
    rows, run = _price_path(suffix, segment=segment)
    early, later = run(_B8), run(_B8 + 6)
    published_comparison = _compare(early, later)
    assert published_comparison.change == change
    market_day = rows[_B8].session_date.isoformat()
    cache = tmp_path / "cache"
    snapshot = SnapshotStore(cache).save(later.source)
    protocol = tmp_path / "protocol.json"
    protocol.write_text(
        json.dumps(
            {
                "protocol_version": "1",
                "protocol_id": "classical-intraday-history",
                "feature_version": CLASSICAL_FEATURE_VERSION,
                "cache_root": str(cache),
                "samples": [
                    {
                        "symbol": "SPX",
                        "asset_type": "INDEX",
                        "snapshot_id": snapshot,
                        "source_timeframe": "15m",
                    }
                ],
                "grid": {"start": market_day, "end": market_day, "cadence": "EVERY_BAR", "step": 6},
                "settings": _settings().model_dump(mode="json"),
                "events": [],
            }
        )
    )
    output = tmp_path / "replay"
    evaluate_protocol(protocol, output)
    decisions = [json.loads(line) for line in (output / "decisions.jsonl").read_text().splitlines()]
    previous, current = decisions[-2:]
    assert previous["first_structure_key"] == early.brief.cards[0].structure_key
    assert current["first_structure_key"] == later.brief.cards[0].structure_key
    assert current["previous_change"] == published_comparison.change
    assert current["previous_events"] == list(published_comparison.events)
    assert current.get("previous_grouping_followups", []) == [
        item.model_dump(mode="json") for item in published_comparison.grouping_followups
    ]
    assert current["primary_structure_key_changed"] is True
    assert current["primary_switch"] is is_switch


def test_a_new_parent_witness_and_a_replacement_have_distinct_history_states():
    _, run = _price_path([154])
    issued = run(_B8)
    card = issued.brief.cards[0]
    assert card.structure is not None and card.count_key

    def role(leg, label):
        return WaveParentOption(
            parent_key=f"zigzag-{leg}",
            parent_pattern="ZIGZAG_ABC",
            wave_label=label,
            leg_number=leg,
            relation="EXACT_LEG",
            status="VERIFIED",
            relative_levels=1,
            parent_direction="UP",
            evidence_bar_ids=("raw-start", "raw-end"),
            parent_node_id=f"parent-{leg}",
            child_node_id=card.structure.root_id,
        )

    a, c = role(1, "A"), role(3, "C")
    prior_card = card.model_copy(update={"structure_key": "scope-a", "parent_options": (a,)})
    prior = replace(issued, brief=issued.brief.model_copy(update={"cards": (prior_card,)}))
    for key, alternatives, expected in (
        ("scope-a-and-c", (a, c), "EVIDENCE_CHANGED"),
        ("scope-c", (c,), "COUNT_CHANGED"),
    ):
        latest = prior.brief.model_copy(
            update={
                "cards": (
                    card.model_copy(update={"structure_key": key, "parent_options": alternatives}),
                )
            }
        )
        result = _compare(prior, issued, current=latest)
        assert result.change == expected
        event = result.events[0]
        if expected == "COUNT_CHANGED":
            assert event["first_difference"] == "parent_role"
            assert [r[1] for r in event["previous_parent_roles"]] == [1]
            assert [r[1] for r in event["current_parent_roles"]] == [3]
        else:
            assert event["first_difference"] == "classical_witness"
