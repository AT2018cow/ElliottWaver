"""Count validations by caller phase outside the wall clock comparison (Python 3.12)."""

import json
import sys
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from _performance_worker import measure

from elliottwaver import service
from elliottwaver.engine import hierarchical as hierarchy
from elliottwaver.schemas import wave
from elliottwaver.util import canonical_json


def probe(out, dest):
    stats = Counter()
    phase = ["other"]
    peak = 0
    tool = sys.monitoring.PROFILER_ID
    sys.monitoring.use_tool_id(tool, "proof-count")
    monitored = {}

    def count(code, offset):
        stats[phase[-1] + "/" + monitored[code]] += 1

    def scope(fn, name):
        def wrapped(*args, **kwargs):
            nonlocal peak
            stats[name] += 1
            phase.append(name)
            try:
                value = fn(*args, **kwargs)
                if name == "analyze":
                    budget = kwargs.get("shared_budget")
                    if budget:
                        peak = max(
                            peak,
                            sum(
                                len(w._nodes)
                                for w in budget._witnesses.values()
                                if hasattr(w, "_nodes")
                            ),
                        )
                return value
            finally:
                phase.pop()

        return wrapped

    case = "S1-cn-daily"
    spec = json.loads((out / "oracle/grid.json").read_bytes())["cases"][case]
    with ExitStack() as stack:
        for cls, method in (
            (wave.RuleResult, "preserves_excursion_sources"),
            (wave.StructurePoint, "valid_bar_order"),
            (wave.StructureLeg, "verified_child_step"),
            (wave.StructureNode, "flat_measurement_matches_its_source"),
        ):
            code = getattr(cls, method).__code__
            monitored[code] = cls.__name__
            sys.monitoring.set_local_events(tool, code, sys.monitoring.events.PY_START)
        sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, count)
        for obj, attr, name in (
            (service.AnalysisService, "analyze_with_context", "analyze"),
            (service, "assemble_structure", "assemble"),
            (hierarchy.AssembledStructure, "materialize", "materialize"),
            (service, "calculate", "indicator"),
            (service, "extract", "scale"),
        ):
            stack.enter_context(patch.object(obj, attr, scope(getattr(obj, attr), name)))
        facts = measure(out / "inputs", case, dest, spec)["facts"]
    for code in monitored:
        sys.monitoring.set_local_events(tool, code, 0)
    sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, None)
    sys.monitoring.free_tool_id(tool)
    base = out / "cells/reference" / case
    stamp = json.loads((base / "complete.json").read_bytes())
    if (
        json.loads(canonical_json(facts))
        != json.loads((base / stamp["attempt"] / "result.json").read_bytes())["facts"]
    ):
        raise ValueError("unexpected proof")
    print(canonical_json(dict(counts=stats, peak_entries=peak)))


if __name__ == "__main__":
    probe(Path(sys.argv[1]).resolve(), Path.cwd())
