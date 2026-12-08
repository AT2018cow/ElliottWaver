"""Frozen functional terms replayed on SPY's real overnight and pre-market bars."""

import argparse
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import background_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.equity_intraday_plan import observe_equity_intraday
from elliottwaver.index_intraday import ParentIssuance, verify_price_basis
from elliottwaver.schemas.index_plan import IndexPlan
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle
from elliottwaver.util import atomic_write, canonical_json, digest
from scripts.evaluate_us23h_history import HistoricalStudy, _sha, _validate_snapshot

CASES = {
    "UP": {
        "issue": "09:21:43",
        "threshold": 729.3,
        "stop": 727.2,
        "target": 730.5,
        "chase": 729.6,
        "seen_at": "09:43:00",
        "bar": "d7bc1e8f6e38f5783d8ca666",
        "price": 729.36,
    },
    "DOWN": {
        "issue": "09:42:00",
        "threshold": 729.2,
        "stop": 730.4,
        "target": 728.7,
        "chase": 729.0,
        "seen_at": "10:05:00",
        "bar": "78fa527a3d1fac477a804c2e",
        "price": 729.0901,
    },
}


def _clock(clock):
    return datetime.fromisoformat(f"2026-12-07T{clock}").replace(tzinfo=UTC)


def run(manifest: Path, output: Path):
    study = HistoricalStudy.model_validate_json(manifest.read_bytes())
    h4 = next(row for row in study.rows if row.id == "spy-premarket-recorded")
    store = SnapshotStore(manifest.parent / study.snapshot_store)
    assert (
        _sha(store.root / "snapshots" / h4.snapshot_id / "manifest.json")
        == h4.snapshot_manifest_sha256
    )
    child = store.load(h4.snapshot_id)
    _validate_snapshot(h4, child, study.market_through)
    calendar = load_calendar(
        child.instrument, _clock("00:00:00").date(), _clock("00:00:00").date() + timedelta(days=32)
    )
    periods = [
        {"start_at": s.open_at, "end_at": s.close_at, "end_session": s.date, "sessions": [s.date]}
        for s in calendar.sessions
        if s.date >= _clock("00:00:00").date()
    ][:6]
    background = background_bundle(child, "5m", as_of=child.as_of)
    results = {}
    for direction, case in CASES.items():
        issue = _clock(case["issue"])
        seed = prepare_bundle(
            AnalysisRequest(symbol="SPY", timeframe="1m", as_of=issue, mode="FROZEN_DATA_REPLAY"),
            child,
        )
        original, raw = seed.bars[-1], seed.raw_bars[-1]
        deadline = periods[1]["end_at"]
        nominal = deadline + timedelta(minutes=20)
        down = direction == "DOWN"
        coord = seed.provenance.price_coordinate_id
        first = issue.replace(second=0) + timedelta(minutes=bool(issue.second))
        proof = next(b for b in seed.raw_bars if b.bar_id == "c0aea73605031e3069529530")
        plan = IndexPlan.model_validate(
            {
                "plan_id": digest(["H4-functional-terms", direction, case])[:24],
                "revision": 1,
                "symbol": "SPY",
                "mode": "FROZEN_DATA_REPLAY",
                "horizon": "SHORT",
                "holding_sessions": 5,
                "structure_key": "functional-arithmetic-only",
                "scenario_id": "functional-arithmetic-only",
                "policy_hash": digest(CASES),
                "engine_version": "functional-arithmetic-only",
                "analysis_config_hash": digest("functional-arithmetic-only"),
                "decision_at": issue,
                "issued_at": issue,
                "decision_session": raw.session_date,
                "source_snapshot_id": child.snapshot_id,
                "input_snapshot_id": seed.snapshot_id,
                "signal_bar_id": raw.bar_id,
                "feed": "sip",
                "adjustment": "provider_all",
                "index_coordinate_id": coord,
                "calendar_version": calendar.version,
                "periods": periods,
                "activation_sessions": 2,
                "activation_deadline": deadline,
                "activation_nominal_available_at": nominal,
                "activation_receipt_deadline": nominal + timedelta(minutes=5),
                "trigger": {
                    "kind": "CONFIRMATION",
                    "side": "CLOSE",
                    "op": "<=" if down else ">=",
                    "price": case["threshold"],
                    "active_from": issue,
                    "reason": "functional-arithmetic-only",
                    "coordinate_id": coord,
                },
                "invalidations": [
                    {
                        "kind": "INVALIDATION",
                        "side": "HIGH" if down else "LOW",
                        "op": ">=" if down else "<=",
                        "price": case["stop"],
                        "active_from": issue,
                        "reason": "functional-arithmetic-only",
                        "coordinate_id": coord,
                    }
                ],
                "targets": [
                    {
                        "low": case["target"],
                        "high": case["target"],
                        "label": "functional-arithmetic-only",
                        "methods": ["functional-arithmetic-only"],
                        "independent_method_count": 1,
                    }
                ],
                "reference_price": original.close,
                "atr": 1,
                "max_chase_atr": 1,
                "near_atr": 0.25,
                "max_entry_index_price": None if down else case["chase"],
                "min_entry_index_price": case["chase"] if down else None,
                "direction": direction,
                "confirmation": {
                    "pivot_id": "H1-frozen-proof",
                    "extreme_at": _clock("08:38:00"),
                    "extreme_price": 728.1,
                    "confirmed_at": proof.usable_at,
                    "engine_confirmed_at": proof.usable_at,
                    "confirmation_bar_id": proof.bar_id,
                    "confirmation_price": proof.close,
                    "confirmation_atr": None,
                    "extreme_to_confirmation_seconds": 1500,
                },
                "intraday_policy": {
                    "method": "CLOSE",
                    "retest_tolerance_points": 0,
                    "max_age_minutes": 45,
                    "background_max_age_minutes": 180,
                    "confirmation_timeframe": "1m",
                    "required_background_timeframe": "5m",
                },
                "equity": {
                    "asset_id": child.instrument.instrument_id,
                    "session_profile": child.instrument.us_equity_calendar,
                    "price_generation": child.provenance.provider_adjustment_generation,
                    "signal_analysis_bar_id": original.bar_id,
                    "intraday_start_at": first,
                    "close_rule": "INTRADAY_CLOSES",
                },
                "independent_equity": {
                    "watch_id": "synthetic-terms-real-data",
                    "formation_timeframe": "1m",
                    "signal_end_at": raw.end_at,
                },
            }
        )
        origin = ParentIssuance("functional-arithmetic-only", issue, seed, digest(plan))
        basis, _, visible = verify_price_basis(plan, origin, child, observed_cutoff=child.as_of)
        assert basis == "SAME_FEED"

        observe = partial(
            observe_equity_intraday, plan, child, parent_visible_at=issue, basis_visible_at=visible
        )
        before = observe(
            background, receipt_cutoff=_clock(case["seen_at"]) - timedelta(microseconds=1)
        )
        after = observe(background, receipt_cutoff=_clock(case["seen_at"]))
        assert before.observation.activation_at is None
        assert (after.observation.activation_at, after.observation.activation_bar_id) == (
            _clock(case["seen_at"]),
            case["bar"],
        )
        assert abs(after.observation.activation_price - case["price"]) < 1e-8
        mature = observe(background, receipt_cutoff=child.as_of)
        repeated = observe(background, receipt_cutoff=child.as_of)
        assert (
            repeated == mature
            and sum(change.to_state == "TRIGGERED" for change in mature.transitions) == 1
        )
        assert (
            observe(None, receipt_cutoff=_clock(case["seen_at"])).observation.activation_at is None
        )
        results[direction] = {
            "expected": case,
            "watch_id": plan.independent_equity.watch_id,
            "receipt": mature,
        }

    output.mkdir(parents=True, exist_ok=True)
    summary = output / "summary.json"
    atomic_write(
        summary,
        canonical_json(
            {
                "scope": "FUNCTIONAL_TERMS_NOT_STRATEGY_OUTCOMES",
                "snapshot_id": child.snapshot_id,
                "market_cutoff": child.as_of,
                "clock": "NOMINAL_AVAILABILITY",
                "terms_sha256": digest(CASES),
                "rows": results,
            }
        ),
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(run(args.manifest.resolve(), args.output_dir))
