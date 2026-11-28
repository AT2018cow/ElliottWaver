"""Issue synthetic LIVE receipts with one wheel and verify them with another offline."""

import argparse
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

import elliottwaver.brief as brief_module
import elliottwaver.service as service_module
from elliottwaver.brief import attach_previous, build_brief
from elliottwaver.cli.index_context import attach_index_context, resolve_index_context
from elliottwaver.config import IndexGuidanceConfig, Settings
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import intraday_windows
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest, Bar
from elliottwaver.util import canonical_json, digest
from elliottwaver.visualization.brief_formatter import (
    publish_brief,
    read_brief_report,
    read_issuance,
)


def _run(source, settings):
    cutoff = source.as_of
    issued = cutoff + timedelta(seconds=2)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return issued.astimezone(tz)

    brief_module.datetime = Clock
    request = AnalysisRequest(symbol="SPX", as_of=cutoff, timeframe=source.timeframe, mode="LIVE")
    options = dict(include_weekly=False, check_windows=False, outlook_issued_at=issued)
    if "evidence_as_of" in AnalysisRequest.model_fields:
        request = request.model_copy(update={"evidence_as_of": issued})
    return build_brief(request, source, settings, **options), request, issued


def _quote(opened, closed, session, price):
    return Bar(
        start_at=opened,
        end_at=closed,
        session_date=session,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=1000,
        observed_at=closed,
    )


def _source(base, rows, *, timeframe="1d"):
    update = {
        "timeframe": timeframe,
        "bars": rows,
        "raw_bars": rows,
        "as_of": rows[-1].usable_at,
        "sessions": tuple(sorted(set(base.sessions) | {bar.session_date for bar in rows})),
        "provenance": base.provenance.model_copy(update={"basis_date": rows[-1].session_date}),
    }
    if timeframe == "15m":
        update.update(
            expected_bar_starts=tuple(bar.start_at for bar in rows),
            daily_context=base.bars,
            raw_daily_context=base.raw_bars,
        )
    return base.model_copy(update=update)


def _extend(base, period, price):
    bar = _quote(period.start_at, period.end_at, period.end_session, price)
    return _source(base, (*base.bars, bar))


def _publish(run, root, clock):
    path = publish_brief(run, root, formats=(), clock=lambda: clock + timedelta(seconds=1))
    brief, _ = read_brief_report(path)
    assert read_issuance(path, brief) == clock + timedelta(seconds=1)
    return str(path)


def issue_old(root):
    settings = Settings(
        index_guidance=IndexGuidanceConfig(market_context=False, event_context=False)
    )
    synthetic = demo_bundle("SPX")
    bars = tuple(bar.model_copy(update={"observed_at": bar.end_at}) for bar in synthetic.bars[:187])
    daily = _source(synthetic, bars)
    initial, _, now = _run(daily, settings)
    track = initial.brief.index_guidance.tracks[0]
    plan = track.plan
    assert initial.brief.cards[0].stage == "X_DEVELOPING" and plan.intraday_policy.method == "CLOSE"
    assert plan.trigger.price < plan.max_entry_index_price
    cache = root / "old-cache"
    store = SnapshotStore(cache)
    history = HistoryStore(cache)
    for bundle in (initial.source, initial.prepared):
        store.save(bundle)
    path = _publish(initial, root / "old-reports", now)
    history.register(initial.brief, Path(path))
    receipt = {"initial": path}

    first, second = plan.periods[:2]
    below = plan.trigger.price - 0.25
    above = (plan.trigger.price + plan.max_entry_index_price) / 2
    waited = _extend(daily, first, below)
    activated_source = _extend(daily, first, above)
    later = _extend(activated_source, second, above)
    expiry = activated_source
    for period in plan.periods[1 : plan.holding_sessions]:
        expiry = _extend(expiry, period, above)
    receipt["snapshots"] = {
        name: store.save(bundle)
        for name, bundle in (
            ("waiting", waited),
            ("activation", activated_source),
            ("later", later),
            ("expiry", expiry),
        )
    }

    active, _, now = _run(activated_source, settings)
    active = attach_previous(
        active,
        initial.brief,
        path,
        previous_source=daily,
        current_source=activated_source,
        previous_result=initial.result,
    )
    assert active.brief.index_guidance.tracks[0].observation.state == "TRIGGERED"
    receipt["active"] = _publish(active, root / "old-reports", now)
    store.save(active.prepared)

    session = first.end_session
    calendar = load_calendar(daily.instrument, session - timedelta(days=10), session)
    minute_rows = []
    for day in [item for item in calendar.sessions if item.date <= session][-5:]:
        for i, (opened, closed) in enumerate(intraday_windows(day, 15)):
            if day.date == session and i > 5:
                break
            price = above if day.date == session and i == 5 else below
            minute_rows.append(_quote(opened, closed, day.date, price))
    child = _source(daily, tuple(minute_rows), timeframe="15m")
    scan, request, now = _run(child, settings)
    resolved = resolve_index_context(scan, request, settings, history, store)
    scan = attach_index_context(scan, resolved, settings)
    intraday = scan.brief.index_context.intraday.tracks[0]
    assert intraday.status == "TRIGGERED", intraday
    assert intraday.parent_brief_digest == initial.brief.brief_digest
    for bundle in (scan.source, scan.prepared):
        store.save(bundle)
    receipt["intraday"] = _publish(scan, root / "old-reports", now)
    return receipt


def verify_new(root, old):
    from elliottwaver.errors import InputError
    from elliottwaver.evaluation.index_research import _check_intraday_witness
    from elliottwaver.index_intraday import ParentIssuance, build_intraday_tracking
    from elliottwaver.settlement import SettlementStore

    settings = Settings(
        analysis=dict(engine_profile="classical_v1"),
        index_guidance=IndexGuidanceConfig(
            market_context=False,
            event_context=False,
            intraday_trigger="TOUCH",
            short_sessions=3,
        ),
    )
    path = Path(old["initial"])
    initial, initial_result = read_brief_report(path)
    origin = read_issuance(path, initial)
    before = initial.index_guidance.tracks[0]
    plan = before.plan
    active_path = Path(old["active"])
    active, active_result = read_brief_report(active_path)
    original = active.index_guidance.tracks[0]
    store = SnapshotStore(root / "old-cache")
    history_store = HistoryStore(root / "old-cache")
    old_files = {
        file: hashlib.sha256(file.read_bytes()).hexdigest()
        for folder in (path, active_path, Path(old["intraday"]))
        for file in folder.iterdir()
        if file.is_file()
    }
    sample = {}
    upgrade_decision = None
    for name, previous, result, prior_path, expected in (
        ("waiting", initial, initial_result, path, "CANCELLED"),
        ("activation", initial, initial_result, path, "TRIGGERED"),
        ("later", active, active_result, active_path, "TRIGGERED"),
    ):
        bundle = store.load(old["snapshots"][name])
        new, _, now = _run(bundle, settings)
        upgrade_decision = new.brief
        if name == "waiting":
            row = history_store.previous(new.brief)
            assert row is not None and row["brief_digest"] == initial.brief_digest
            assert history_store.load_report(row) == (initial, initial_result)
        bridged = attach_previous(
            new,
            previous,
            str(prior_path),
            previous_source=store.load(previous.source_snapshot_id),
            current_source=bundle,
            previous_result=result,
        )
        target = _publish(bridged, root / "new-reports" / name, now)
        checked, _ = read_brief_report(Path(target))
        assert checked.previous is not None
        assert checked.previous.change == checked.previous.input_change == "CONFIG_CHANGED"
        assert checked.previous.previous_digest == previous.brief_digest
        assert "engine_version" in checked.previous.reason
        assert checked.engine_version != previous.engine_version
        assert checked.config_hash != previous.config_hash
        track = checked.index_guidance.tracks[0]
        assert track.plan == plan and track.observation.state == expected
        reasons = [event.reason for event in track.transitions]
        assert reasons.count("POLICY_CHANGED") == (expected == "CANCELLED")
        if expected == "CANCELLED":
            history = HistoryStore(root / "wait-ledger")
            for _ in range(2):
                history.register(checked, Path(target))
            events = history.reminders("SPX", mode="LIVE")
            assert (
                sum(
                    item["reason"] == "POLICY_CHANGED" and item["plan_digest"] == digest(plan)
                    for item in events
                )
                == 1
            )
        else:
            assert track.observation.activation_bar_id == original.observation.activation_bar_id
            assert track.observation.due_at == original.observation.due_at
        sample[name] = {
            "report": target,
            "state": expected,
            "terms_digest": digest(track.plan),
            "activation_bar_id": track.observation.activation_bar_id,
            "due_at": track.observation.due_at,
        }

    scan_path = Path(old["intraday"])
    scan, _ = read_brief_report(scan_path)
    received = read_issuance(scan_path, scan)
    intraday = scan.index_context.intraday.tracks[0]
    assert _check_intraday_witness(
        plan, initial, origin, scan, received, intraday, store, live=True
    )
    foreign = plan.model_copy(update={"engine_version": upgrade_decision.engine_version})
    assert foreign.plan_id == plan.plan_id and digest(foreign) != digest(plan)
    try:
        _check_intraday_witness(
            foreign, initial, origin, scan, received, intraday, store, live=True
        )
    except InputError:
        pass
    else:
        raise AssertionError("released receipt was accepted for different frozen terms")
    parent = initial.model_copy(
        update={
            "index_guidance": initial.index_guidance.model_copy(
                update={
                    "tracks": (
                        before.model_copy(update={"plan": foreign}),
                        initial.index_guidance.tracks[1],
                    ),
                }
            ),
        }
    )
    report = build_intraday_tracking(
        scan,
        store.load(scan.input_snapshot_id),
        parent,
        {
            foreign.plan_id: ParentIssuance(
                initial.brief_digest, origin, store.load(plan.input_snapshot_id), digest(plan)
            )
        },
        settings.index_guidance,
    )
    assert report.tracks[0].status == "PARENT_RECEIPT_UNAVAILABLE"
    retained, _ = read_brief_report(Path(sample["later"]["report"]))
    expiry = store.load(old["snapshots"]["expiry"])
    ledger = SettlementStore(root / "settlement")
    outcome = next(
        row
        for row in ledger.settle_index_guidance(retained, expiry)
        if row["plan_digest"] == digest(plan)
    )["observation"]
    assert outcome["state"] == "EXPIRED" and outcome["reason"] == "HOLDING_DEADLINE"
    assert outcome["exit_session"] == original.observation.due_session.isoformat()
    assert outcome["activation_bar_id"] == original.observation.activation_bar_id
    assert all(hashlib.sha256(file.read_bytes()).hexdigest() == h for file, h in old_files.items())
    return {
        **sample,
        "legacy_intraday_owner_verified": True,
        "foreign_terms_rejected": True,
        "settled_on_old_due": outcome["exit_session"],
        "cross_version_history": "CONFIG_CHANGED",
        "unchanged_legacy_files": len(old_files),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("issue-old", "verify-new"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--wheel", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    wheel = args.wheel.resolve()
    module = Path(service_module.__file__).as_posix()
    if not module.startswith(wheel.as_posix() + "/"):
        raise ValueError(
            f"Load this script with PYTHONPATH set to the selected wheel, got {module}"
        )
    result = {
        "evidence": "SYNTHETIC_OHLC_SIMULATED_LIVE_RECEIPTS",
        "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "module": module,
    }
    if args.phase == "issue-old":
        result.update(issue_old(root))
    else:
        result.update(verify_new(root, json.loads((root / "issue-old.json").read_text())))
    (root / f"{args.phase}.json").write_text(canonical_json(result) + "\n")
    print(canonical_json(result))


if __name__ == "__main__":
    main()
