"""Compare every grant, charge, strength and witness outside the timing runs."""

import json
import sys
from dataclasses import asdict
from pathlib import Path

from _performance_worker import measure

from elliottwaver.engine import intraday_link
from elliottwaver.util import canonical_json, digest


def record(out, case):
    original = intraday_link._schedule_leg_proofs
    attempts = []
    counts = []

    def schedule(requests, prove, reuse, budget):
        def traced(query, grant):
            before = budget.expansions
            result, limited = prove(query, grant)
            attempts.append(
                dict(
                    query=digest(asdict(query)),
                    grant=grant,
                    before=before,
                    charged=budget.expansions - before,
                    left=budget.limit - budget.expansions,
                    rule_hits=budget.interval_rule_cache_hits,
                    memo_hits=budget.cache_hits,
                    layers=result.verified_layers,
                    stop=result.reason_code,
                    limited=limited,
                    result=digest(asdict(result)),
                )
            )
            return result, limited

        return original(requests, traced, reuse, budget)

    intraday_link._schedule_leg_proofs = schedule
    if Path(intraday_link.__file__).with_name("experimental_retry.py").exists():
        from elliottwaver.engine import experimental_retry

        replay = experimental_retry.Replay

        def create():
            obj = replay()
            counts.append(obj)
            return obj

        experimental_retry.Replay = create
    spec = json.loads((out / "oracle/grid.json").read_bytes())["cases"][case]
    result = measure(out / "inputs", case, Path.cwd(), spec)
    base = out / "cells/reference" / case
    stamp = json.loads((base / "complete.json").read_bytes())
    if (
        json.loads(canonical_json(result["facts"]))
        != json.loads((base / stamp["attempt"] / "result.json").read_bytes())["facts"]
    ):
        raise ValueError("bad evidence")
    Path("trace.json").write_text(canonical_json(attempts))
    print(
        case,
        len(attempts),
        len(set(r["query"] for r in attempts)),
        digest(attempts),
        [(len(obj.rules), obj.hits, obj.saved, obj.paths) for obj in counts],
    )


if __name__ == "__main__":
    record(Path(sys.argv[1]), sys.argv[2])
