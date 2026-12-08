import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from elliottwaver.data.router import route_symbol
from elliottwaver.errors import InputError
from elliottwaver.evaluation.us23h_support import historical_effects_receipt
from elliottwaver.evaluation.us_history_effects import (
    matched_accuracy,
    night_open_confirmation,
    outcome_counts,
    paired_window_result,
    regular_direction_label,
)
from elliottwaver.schemas.market import Bar, MarketDataBundle, Provenance
from elliottwaver.schemas.wave import LevelCondition
from elliottwaver.util import canonical_json, digest, package_source_digest


def _time(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def _bar(day, opened, closed, close, *, delay=0, receipt=None):
    ready = closed + timedelta(minutes=delay)
    return Bar(
        start_at=opened,
        end_at=closed,
        session_date=day,
        available_at=ready,
        observed_at=receipt or ready,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=10,
    )


def _source(*bars, timeframe, scope=None, as_of=None):
    asset = route_symbol("SPY").model_copy(
        update={"instrument_id": "alpaca:spy", "us_equity_calendar": scope}
    )
    return MarketDataBundle.model_construct(
        instrument=asset,
        timeframe=timeframe,
        bars=bars,
        raw_bars=bars,
        expected_bar_starts=tuple(b.start_at for b in bars),
        as_of=as_of or _time(9, 15),
        provenance=Provenance.model_construct(
            provider="alpaca",
            session_profile=scope or "provider_native_daily",
            feed="sip",
            provider_adjustment_generation="a" * 64,
            price_coordinate_id="fixture",
            adjustment="none",
            nominal_session_delay_minutes=0,
        ),
    )


def test_regular_label_skips_session_that_opened_and_needs_its_exact_followup():
    friday = _bar(date(2026, 12, 4), _time(4, 14, 30), _time(4, 21), 100)
    monday = _bar(date(2026, 12, 7), _time(7, 14, 30), _time(7, 21), 110)
    tuesday = _bar(date(2026, 12, 8), _time(8, 14, 30), _time(8, 21), 99)
    bundle = _source(friday, monday, tuesday, timeframe="1d")
    args = {"decision_at": _time(7, 14, 30), "outcome_at": _time(8, 23)}
    result = regular_direction_label(bundle, **args)
    assert (
        result["state"],
        result["direction"],
        result["previous_raw_id"],
        result["followup_raw_id"],
    ) == (
        "LABELLED",
        "DOWN",
        friday.bar_id,
        tuesday.bar_id,
    )
    assert (
        regular_direction_label(bundle, **(args | {"outcome_at": _time(8, 20)}))["state"]
        == "RIGHT_CENSORED"
    )
    short = _bar(tuesday.session_date, _time(8, 15), tuesday.end_at, 99)
    assert (
        regular_direction_label(_source(friday, monday, short, timeframe="1d"), **args)["state"]
        == "FOLLOWUP_CLOSE_UNVERIFIED"
    )


def test_window_effects_match_witnesses_and_keep_the_accuracy_denominator():
    def side(scope, raw_id, status="OK"):
        return {
            "session_profile": scope,
            "equity_scope": scope.upper(),
            "rows": [
                None,
                {
                    "decision": {
                        "status": status,
                        "ranked": [
                            {
                                "rank": 1,
                                "pattern": "ZIGZAG",
                                "variant": None,
                                "stage": "COMPLETE",
                                "direction": "UP",
                                "verified_extrema": [
                                    {
                                        "kind": "LOW",
                                        "label": "B",
                                        "at": _time(7, 12),
                                        "raw_bar_id": raw_id,
                                        "confirmation_raw_id": "conf",
                                    },
                                ],
                            },
                        ],
                    }
                },
            ],
        }

    pair = {
        "pair_state": "COMPARABLE",
        "sides": [side("regular", "one"), side("extended", "other")],
    }
    facts = paired_window_result(pair)
    assert facts["state"] == "COMPARABLE"
    assert facts["ranks_matched"] == []
    assert facts["missing_ranks"] == 4
    pair["sides"][1] = side("extended", "one")
    assert paired_window_result(pair)["ranks_matched"] == [{"left": 1, "right": 1}]
    pair["sides"][1] = side("extended", "one", "SEARCH_LIMITED")
    assert paired_window_result(pair)["state"] == "SEARCH_LIMITED"
    assert matched_accuracy(facts, {"state": "LABELLED", "direction": "UP"}) == "BOTH_CORRECT"
    pair["sides"][1] = side("extended", "one")
    pair["sides"][1]["rows"][1]["decision"]["ranked"][0]["direction"] = "DOWN"
    label = {"state": "LABELLED", "direction": "UP"}
    assert matched_accuracy(paired_window_result(pair), label) == "REGULAR_ONLY_CORRECT"
    pair["sides"].reverse()
    assert matched_accuracy(paired_window_result(pair), label) == "REGULAR_ONLY_CORRECT"
    metric = outcome_counts(
        ["BOTH_WRONG", "EXTENDED_ONLY_CORRECT", "FOLLOWUP_CLOSE_MISSING", "FLAT"]
    )
    assert (metric["registered"], metric["assessed"], metric["extended_minus_regular"]) == (
        4,
        2,
        0.5,
    )


def test_open_confirmation_uses_first_slot_and_the_original_strict_comparison(monkeypatch):
    import elliottwaver.evaluation.us_history_effects as module

    monkeypatch.setattr(
        module, "digest", lambda value: "identity"
    )  # focus this test on time and price
    day = date(2026, 12, 7)
    slot = _bar(day, _time(7, 14, 30), _time(7, 14, 45), 100)
    second = _bar(day, slot.end_at, _time(7, 15), 105)
    scope = "nyse-arca-23h-v1"
    plan = SimpleNamespace(
        issued_at=_time(7, 1, 59),
        feed="sip",
        adjustment="none",
        equity=SimpleNamespace(
            asset_id="alpaca:spy", session_profile=scope, price_generation="a" * 64
        ),
        trigger=LevelCondition(
            kind="CONFIRMATION",
            side="HIGH",
            op=">",
            price=100,
            active_from=_time(7, 1, 59),
            coordinate_id="fixture",
            reason="fixture",
        ),
    )
    activation = SimpleNamespace(
        to_state="TRIGGERED",
        source_bar_id="night",
        observable_at=_time(7, 5),
        effective_at=_time(7, 5),
    )
    lifecycle = SimpleNamespace(
        observation=SimpleNamespace(
            activation_bar_id="night", activation_session=day, quality="OK"
        ),
        transitions=(activation,),
        through_bar_end_at=slot.end_at,
    )
    source = _source(slot, second, timeframe="15m", scope=scope)

    def replay(bundle, *, cutoff=None):
        return night_open_confirmation(plan, lifecycle, bundle, outcome_at=cutoff or _time(7, 15))

    assert replay(source, cutoff=_time(7, 14, 44))["state"] == "RIGHT_CENSORED"
    assert replay(source)["state"] == "DID_NOT_HOLD"  # high exceeds, close at threshold does not
    assert (
        replay(_source(second, timeframe="15m", scope=scope))["state"]
        == "FIRST_REGULAR_BAR_MISSING"
    )
    plan.trigger = plan.trigger.model_copy(update={"op": ">="})
    assert replay(source)["state"] == "CONFIRMED"
    lifecycle.observation.quality = "DATA_PENDING"
    lifecycle.through_bar_end_at = _time(7, 14, 30)
    assert replay(source)["state"] == "FOLLOWUP_PREFIX_UNVERIFIED"
    plan.issued_at = _time(7, 3)
    assert replay(source) == {"state": "NO_PREFROZEN_OVERNIGHT_BREAKOUT"}


def test_support_historical_receipt_is_not_a_forecast_approval(tmp_path):
    path = tmp_path / "effects.json"
    body = {
        "schema_version": "us23h-historical-effects-v1",
        "mode": "FROZEN_DATA_REPLAY",
        "forecast_status": "NOT_AN_APPROVAL",
        "market_through": "2026-12-08T08:22:17Z",
        "package_sha256": package_source_digest(),
        "manifest_sha256": "a" * 64,
        "coverage": {},
        "accuracy": {"assessed": 0, "registered": 1},
        "accuracy_by_phase": [],
        "groups": [],
        "opening_confirmation": {},
        "execution": {},
    }
    path.write_text(canonical_json(body | {"result_sha256": digest(body)}))
    valid = historical_effects_receipt(path, _time(8, 9))
    assert valid["status"] == "HISTORICAL_NOT_APPROVAL" and valid["source_matches_current"]
    with pytest.raises(InputError, match="mode or cutoff"):
        historical_effects_receipt(path, _time(8, 8))
    changed = json.loads(path.read_text())
    changed["accuracy"]["assessed"] = 1
    path.write_text(canonical_json(changed))
    with pytest.raises(InputError, match="identity"):
        historical_effects_receipt(path, _time(8, 9))
