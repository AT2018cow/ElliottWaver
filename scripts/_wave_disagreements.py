"""Reopen historical challengers against the earlier release, not rank labels alone."""

import json
from types import SimpleNamespace

from elliottwaver.evaluation.events import condition_hit
from elliottwaver.util import atomic_write, canonical_json
from elliottwaver.visualization.brief_formatter import read_brief_report
from scripts._wave_candidate import candidate_root
from scripts.verify_multi_index import require, sha


def verify_counterexample(run):
    base = candidate_root(run)
    name = "cn-000698-retention-6000"
    original = json.loads((run / "baseline" / name / "cell.json").read_bytes())["rows"]
    directory = base / (name + "-3")
    cell = json.loads((directory / "cell.json").read_bytes())
    b, _ = read_brief_report(directory / cell["path"], expected_digest=cell["archive"])
    ev = b.wave_evidence
    rows = {r.scenario_id: r for r in ev.counts}
    ranks = [rows[x.right].rank for x in ev.contrasts]
    require(ranks == [161, 164, 165, 236, 484, 705], ranks)
    require(not any(x.enabled for x in ev.contrasts) and not ev.events, "unproved successor")
    require(rows[original[2]["id"]].tier == "ENDED", "third rank")
    for pair in ev.contrasts:
        for key, identifier in [(pair.left, pair.left_level), (pair.right, pair.right_level)]:
            row = rows[key]
            old = original[row.rank - 1]
            require(
                old["id"] == key
                and old["endpoint"] == [row.endpoint.extreme, row.endpoint.confirmation],
                key,
            )
            level = next(x for x in row.levels if x.level_id == identifier)
            require(
                any(
                    r["condition"] == level.condition.model_dump(mode="json")
                    and r["extreme_raw_bar_id"] == level.witness.extreme
                    and r["confirmation_raw_bar_id"] == level.witness.confirmation
                    and bool(r.get("advances_stage")) == (level.role == "ADVANCE")
                    for r in old["refs"]
                ),
                key,
            )
    candidate = rows[original[160]["id"]]
    values = [(1200, 1535.641), (1173.766, 1450), (1173.766, 1535.641), (1173.767, 1535.640)]
    expected = [["INVALIDATION"], ["ADVANCE"], ["ADVANCE", "INVALIDATION"], []]

    def first(order):
        for i in order:
            bar = SimpleNamespace(low=values[i][0], high=values[i][1])
            hits = sorted(x.role for x in candidate.levels if condition_hit(x.condition, bar))
            if hits:
                return hits
        return []

    require(
        [first(order) for order in [(0, 1), (1, 0), (2,), (3,)]] == expected, "161 threshold order"
    )
    result = dict(
        archive=cell["archive"],
        ranks=ranks,
        identities=[x.right for x in ev.contrasts],
        tests=expected,
        original=sha(run / "baseline" / name / "cell.json"),
    )
    atomic_write(base / "C.json", canonical_json(result))
    print("C witnesses", ranks, "first touch 4/4", flush=True)
