"""Resolve the exact origin of an independently issued equity plan."""

from pathlib import Path

from elliottwaver.brief import BriefRun
from elliottwaver.data.periods import background_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.decision_records import business_receipt
from elliottwaver.equity_intraday_plan import observe_equity_intraday, verify_equity_prefix
from elliottwaver.errors import DataError, ElliottWaverError
from elliottwaver.history import HistoryStore
from elliottwaver.index_intraday import ParentIssuance, verify_price_basis
from elliottwaver.schemas.equity_watch import IndependentPlanRead
from elliottwaver.util import digest


def resolve_independent_plans(run: BriefRun, history: HistoryStore, store: SnapshotStore):
    brief, source = run.brief, run.prepared
    if not brief.us_equity_calendar or not brief.timeframe.endswith("m"):
        return ()
    known = brief.evidence_as_of or brief.as_of
    selected = {}
    backgrounds = {}
    for row in history.query(
        brief.symbol,
        mode=brief.mode,
        timeframe=brief.timeframe,
        session="exchange-23h",
        retrospective=brief.retrospective,
        visible_by=known,
        limit=-1,
    ):
        try:
            report = history.load(row)
            watch = report.equity_intraday_watch
            if not watch or not watch.plans or report.as_of >= brief.as_of:
                continue
            at = (
                business_receipt(history.root, Path(row["report_path"]), report)
                if report.mode == "LIVE"
                else watch.terms.issued_at
            )
            if at is None or at > known:
                continue
            origin_source = store.load(watch.terms.input_snapshot_id)
        except (ElliottWaverError, OSError, ValueError):
            continue
        for plan in watch.plans:
            if plan.horizon in selected or plan.confirmation_timeframe != brief.timeframe:
                continue
            key = digest(plan)
            origin = ParentIssuance(report.brief_digest, at, origin_source, key)
            common = dict(
                plan_id=plan.plan_id,
                plan_digest=key,
                revision=plan.revision,
                horizon=plan.horizon,
                direction=plan.direction,
                timeframe=plan.confirmation_timeframe,
                origin_brief_digest=report.brief_digest,
                origin_readable_at=at,
                last_possible_deadline=plan.periods[-1].end_at,
            )
            try:
                basis, _, proof_at = verify_price_basis(plan, origin, source, observed_cutoff=known)
                if proof_at is None:
                    raise DataError(basis)
                timeframe = plan.intraday_background_timeframe
                if timeframe not in backgrounds:
                    try:
                        backgrounds[timeframe] = background_bundle(
                            source, timeframe, as_of=brief.as_of
                        )
                    except DataError:
                        backgrounds[timeframe] = None
                background = backgrounds[timeframe]
                prior = history.latest_equity_lifecycle(
                    plan, retrospective=brief.retrospective, visible_by=known
                )
                if prior:
                    verify_equity_prefix(
                        plan,
                        prior.lifecycle,
                        source,
                        background,
                        receipt_cutoff=known,
                        parent_visible_at=at,
                        basis_visible_at=proof_at,
                    )
                lifecycle = observe_equity_intraday(
                    plan,
                    source,
                    background,
                    receipt_cutoff=known,
                    parent_visible_at=at,
                    basis_visible_at=proof_at,
                )
            except DataError as exc:
                selected[plan.horizon] = IndependentPlanRead(status=str(exc), **common)
            else:
                state = lifecycle.observation
                selected[plan.horizon] = IndependentPlanRead(
                    status=state.reason
                    if state.quality != "OK" and state.activation_at is None
                    else state.state,
                    lifecycle=lifecycle,
                    **common,
                )
        if len(selected) == 2:
            break
    return tuple(selected[key] for key in ("SHORT", "SWING") if key in selected)
