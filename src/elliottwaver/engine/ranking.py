"""Explain the pre-display order without substituting the current observation order."""

from math import isclose

from elliottwaver.engine.current_wave import root_of, selection_key
from elliottwaver.engine.scorer import weight_scenarios
from elliottwaver.schemas.comparison import LabeledPivot, RankingExplanation, RankingSide, RuleFact


def audit_score(score):
    terms = score.evidence
    total = sum(e.weight for e in terms if e.status != "NOT_APPLICABLE")
    used = [e for e in terms if e.status == "AVAILABLE"]
    weights = sum(e.weight for e in used)
    points = sum(e.weight * e.fit for e in used)
    values = tuple(
        100 * e.weight * e.fit / total if total and e.status == "AVAILABLE" else None for e in terms
    )
    ok = (
        bool(total)
        and len({e.feature for e in terms}) == len(terms)
        and isclose(score.quality_score, min(100, 100 * points / total), abs_tol=1e-10)
        and isclose(score.coverage, min(1, weights / total), abs_tol=1e-12)
        and isclose(
            score.fit_score, min(100, 100 * points / weights) if weights else 0, abs_tol=1e-10
        )
    )
    return total, values, ok


def rank_side(row, verified, ordered):
    root = root_of(row)
    total, contributions, ok = audit_score(row.score)
    pivots = []
    if root:
        for i, point in enumerate(root.points):
            if point.pivot.state != "CONFIRMED" or not verified(point):
                continue
            link = root.child_links[i - 1] if i else None
            pivots.append(
                LabeledPivot(
                    label=link.wave_label if link else "0",
                    extreme=point.bar_id,
                    confirmation=point.raw_confirmation_bar_id,
                    known_at=point.pivot.confirmed_at,
                    price=point.pivot.price,
                    subdivision=link.status if link else None,
                    missing=link.reason_code if link else None,
                )
            )
    return RankingSide(
        scenario_id=row.scenario_id,
        score=row.score,
        denominator=total,
        contributions=contributions,
        pivots=pivots,
        reconciled=ok and ordered,
        parents=sorted(
            {(p.parent_key, p.leg_number) for p in row.parent_options if p.status == "VERIFIED"}
        ),
        rules=tuple(
            RuleFact(
                name=r.rule_id,
                status=r.status,
                observed=r.observed,
                boundary=r.boundary,
                bars=r.evidence_bar_ids,
            )
            for r in (root.rules if root else row.rules)
        ),
    )


def comparable_features(left, right, same_scope):
    def terms(side):
        return {
            e.feature: (e, c) for e, c in zip(side.score.evidence, side.contributions, strict=True)
        }

    a, b = terms(left), terms(right)
    deltas = {}
    rest = []
    for k in sorted(a.keys() | b.keys()):
        if same_scope and left.denominator == right.denominator and k in a and k in b:
            x, u = a[k]
            y, v = b[k]
            if (
                u is not None
                and v is not None
                and (x.weight, x.group, x.explanation) == (y.weight, y.group, y.explanation)
            ):
                deltas[k] = u - v
                continue
        rest.append(k)
    return dict(
        comparable=tuple(deltas),
        different_basis=tuple(rest),
        strongest=min(
            ((k, v) for k, v in deltas.items() if v > 0), key=lambda p: (-p[1], p[0]), default=None
        ),
        counter=min(
            ((k, v) for k, v in deltas.items() if v < 0), key=lambda p: (p[1], p[0]), default=None
        ),
    )


def score_reason(left, right, same_scope):
    if not (left.reconciled and right.reconciled):
        return dict(order_by="UNVERIFIED")
    a, b = left.score, right.score
    rank = (
        "SCORE"
        if a.ranking_score != b.ranking_score
        else "COVERAGE"
        if a.coverage != b.coverage
        else "ID"
    )

    def key(side, bonus):
        s = side.score
        return (-(s.ranking_score if bonus else s.quality_score), -s.coverage, side.scenario_id)

    return dict(
        order_by=rank,
        appearance_reversal=(key(left, False) < key(right, False))
        != (key(left, True) < key(right, True)),
        **comparable_features(left, right, same_scope),
    )


def pivot_differences(left, right):
    a, b = [{(p.extreme, p.confirmation): p.label for p in side.pivots} for side in (left, right)]
    shared = [(k[0], label, b[k]) for k, label in a.items() if k in b]
    first = None
    if shared:
        x, y = list(a.items()), list(b.items())
        i, j = next((i, y.index((k, b[k]))) for i, (k, _) in enumerate(x) if k in b)
        for n in range(max(len(x) - i, len(y) - j)):
            p = x[i + n] if i + n < len(x) else None
            q = y[j + n] if j + n < len(y) else None
            if p != q:
                first = (p[0][0] if p else None, q[0][0] if q else None)
                break
    return dict(shared_roles=tuple(shared), first_difference=first)


def select_reason(original, selected, sessions, fallback):
    if not selected:
        return fallback
    if original == selected:
        return "RETAINED"
    if original.tier not in {"OBSERVABLE", "BOUNDARY"} or not original.near:
        return original.tier if original.near else "COVERAGE"
    factors = ("ROLE", "SUCCESSOR", "PROOF", "DISTANCE", "QUALITY", "RANK", "IDENTITY")
    for k, a, b in zip(
        factors, selection_key(original, sessions), selection_key(selected, sessions), strict=True
    ):
        if a != b:
            return k
    return "TIE"


def explain(pool, checked, horizons, events, verified, temperature, contrasts):
    if not pool:
        return (), ()
    reordered, _ = weight_scenarios(pool, temperature, len(pool))
    ordered = all(
        a.scenario_id == b.scenario_id and a.relative_weight == b.relative_weight
        for a, b in zip(pool, reordered, strict=True)
    )
    source = {s.scenario_id: s for s in pool}
    rows = {r.scenario_id: r for r in checked}
    sides = {}
    results = []

    def side(key):
        if key not in sides:
            sides[key] = rank_side(source[key], verified, ordered)
        return sides[key]

    def compare(purpose, left, right, h=None):
        a = side(left)
        details = dict(order_by="ONLY")
        if right == left:
            details = dict(order_by="SAME")
        elif right:
            b = side(right)
            ar, br = rows[left], rows[right]
            common = bool(
                a.pivots
                and b.pivots
                and (ar.pattern, ar.stage, ar.direction, ar.variant)
                == (br.pattern, br.stage, br.direction, br.variant)
                and a.pivots[0].extreme == b.pivots[0].extreme
                and a.pivots[-1].extreme == b.pivots[-1].extreme
            )
            rules = {r.name: r.status for r in b.rules}
            details = {
                **score_reason(a, b, common),
                **pivot_differences(a, b),
                "different_rule": next(
                    (r.name for r in a.rules if r.name in rules and rules[r.name] != r.status), None
                ),
            }
        results.append(
            RankingExplanation(
                purpose=purpose,
                left=left,
                right=right,
                sessions=h.sessions if h else None,
                selection_by=select_reason(rows[left], rows.get(right), h.sessions, h.reason)
                if h
                else None,
                **details,
            )
        )

    original = pool[0].scenario_id
    compare("ORIGINAL", original, pool[1].scenario_id if len(pool) > 1 else None)
    for h in horizons:
        for key in h.representatives or (None,):
            compare("TODAY", original, key, h)
    done = set()
    for e in events:
        subject, other = (c.scenario_id for c in e.effects)
        for left in dict.fromkeys((original, subject)):
            if left != other and (left, other) not in done:
                compare("CHALLENGER", left, other)
                done.add((left, other))
    if contrasts and (original, contrasts[0].right) not in done:
        compare("CHALLENGER", original, contrasts[0].right)
    return tuple(sides.values()), tuple(results)
