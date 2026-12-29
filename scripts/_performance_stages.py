"""Versioned source overlays for independent offline ablations, without CLI knobs."""

import shutil
import subprocess

from _performance_timing import tasks, timing
from verify_analysis_performance import ROOT, read, save, tree


def snapshot(out, role, check):
    dest = out / "stages" / role
    seal = dest / "sources.json"
    if not seal.exists():
        if check:
            raise ValueError(("missing stage", role))
        dest.mkdir(parents=True, exist_ok=True)
        source = {
            "B": out / "reference",
            "C": out / "stages/B",
            "D": out / "stages/B",
            "E": out / "stages/B",
        }.get(role[0], ROOT)
        for folder, root in (("src", source), ("scripts", ROOT)):
            shutil.copytree(
                root / folder, dest / folder, ignore=shutil.ignore_patterns("__pycache__")
            )
        trial = ROOT / "scripts/performance_experiments"

        def install(name):
            subprocess.run(
                ["patch", "--batch", "--fuzz=0", "-p1", "-i", trial / (name + ".patch")],
                cwd=dest,
                check=True,
            )

        def copy_product(*names):
            for name in names:
                path = "src/elliottwaver/" + name
                shutil.copyfile(ROOT / path, dest / path)

        if role.startswith("B"):
            copy_product(
                "history.py", "data/calendar.py", "cli/index_context.py", "cli/leg_inputs.py"
            )
        if role in ("C-proof", "C"):
            install("nodes")
        if role in ("C-window", "C"):
            install("windows")
        if role.startswith(("D", "E")):
            copy_product("analysis_cache.py", "brief.py", "service.py")
            main = dest / "src/elliottwaver/cli/main.py"
            main.write_text(
                main.read_text().replace(
                    "        timeframe_reason=reason,\n        include_weekly=weekly,",
                    '        timeframe_reason=reason,\n        cache_scope=None if refresh else ("recap" if recap else "brief"),\n        include_weekly=weekly,',
                    1,
                )
            )
            if not role.endswith("-slim"):
                install("base-" + role[0])
        if role == "E-retry":
            shutil.copyfile(
                trial / "retry.py", dest / "src/elliottwaver/engine/experimental_retry.py"
            )
            install("retry")
        if role in ("D-prefix", "E-prefix"):
            shutil.copyfile(trial / "prefix.py", dest / "src/elliottwaver/experimental_prefix.py")
            install("prefix")
        if role == "B-filter":
            # Measure the source filter alone with the eager history behavior.
            path = dest / "src/elliottwaver/history.py"
            shutil.copyfile(out / "reference/src/elliottwaver/history.py", path)
            with path.open("a") as stream:
                stream.write("""
    def iter_visible(self, symbol, **kwargs):
        return ((row, None) for row in self.query(symbol, **kwargs))
""")
            shutil.copyfile(
                out / "reference/src/elliottwaver/data/calendar.py",
                dest / "src/elliottwaver/data/calendar.py",
            )
        save(seal, {k: tree(dest / k) for k in ("src", "scripts")})
    if read(seal) != {k: tree(dest / k) for k in ("src", "scripts")}:
        raise ValueError(("stage files changed", role))
    return dest


def ablate(out, grid, stage, check, limit):
    # Each selected cell isolates a particular cost. E.g. "parents" never
    # runs calendar conversion or auxiliary loading, S1 has no live history.
    groups = {
        "F": [
            ("F", "E-slim", "F", ["S7-directory"]),
            ("F-dual", "F", "F-dual", ["S4-pair"]),
        ],
        "E": [
            ("E-retry", "E", "E-retry", ["S1-cn-intraday", "S1-us-intraday"]),
            (
                "E-prefix",
                "E",
                "E-prefix",
                ["S3-cn-intraday-1133-advance", "S3-us-intraday-649-advance"],
            ),
            ("E-slim", "D", "E-slim", ["S1-cn-intraday-again", "S1-us-intraday-again"]),
        ],
        "D": [
            ("D", "B", "D", ["S2-000688.SH-repeat", "S1-cn-daily"]),
            ("D-prefix", "D", "D-prefix", ["S2-000688.SH-receipt", "S2-000698.SH-receipt"]),
            ("D-slim", "B", "D-slim", ["S1-cn-daily", "S2-000688.SH-repeat"]),
        ],
        "C": [
            ("C-proof", "B", "C-proof", ["S1-cn-daily"]),
            ("C", "C-proof", "C", ["S1-cn-daily"]),
            ("C-window", "B", "C-window", ["S1-cn-daily"]),
        ],
        "B": [
            ("B-filter", "reference", "B-filter", ["S2-legs"]),
            ("B", "reference", "B", ["S2-parents", "S2-legs", "S1-cn-daily", "S1-us-intraday"]),
        ],
    }
    if stage == "E":
        limit = prefix_chain(out, grid, limit, check)
        if limit is None:
            return
    for study, left, right, keys in groups[stage]:
        for role in (left, right):
            if role != "reference":
                snapshot(out, role, check)
        items = {entry[0]: entry for entry in tasks(grid)}
        folder = out / "timing" / study
        before = len(list(folder.glob("*/*/complete.json")))
        if not timing(
            out,
            grid,
            limit,
            check,
            study=study,
            items=[items[k] for k in keys],
            roles={"A": left, "B": right},
        ):
            return
        limit -= len(list(folder.glob("*/*/complete.json"))) - before
        summary = read(folder / "summary.json")
        if study == "F-dual":
            for evidence in folder.glob("S4-pair/*/complete.json"):
                run = evidence.parent / read(evidence)["attempt"] / "B/measurement"
                dispatch = read(run / "dispatch.json")
                if (
                    len(dispatch["results"]) != 2
                    or "cold" in dispatch["results"].values()
                    or dispatch["scope_peak"] > 3 * 1024**3
                    or (run / "worker.log").read_text().count("hit=True") != 2
                ):
                    raise ValueError(("failed process experiment", run))
        for key, row in summary.items():
            print(study, key, row["status"], round(row["median"], 3), flush=True)
    print(stage, "timing verified", flush=True)


def inherit_prefix(out, case, spec, role, destination):
    previous = spec["rows"] - 1
    # Reset the disposable cache near the end of each sequence. The two
    # earlier boundaries are the actual first bars in the registered grid.
    if spec["rows"] not in (1128, 1135, 645, 650):
        key = case.replace(str(spec["rows"]), str(previous))
        base = out / "cells" / role / key
        stamp = read(base / "complete.json")
        src = base / stamp["attempt"] / "cache-advance/closed"
        if not src.is_dir():
            raise ValueError("missing previous cache")
        # Only geometry records can apply to an append, never the full search.
        for p in src.glob("*.fact"):
            with p.open("rb") as file:
                file.seek(32)
                if not file.read(32).startswith(b'{"size":'):
                    continue
            (destination / "closed").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, destination / "closed" / p.name)
    destination.mkdir(parents=True, exist_ok=True)
    return destination


def prefix_chain(out, grid, limit, check):
    from verify_analysis_performance import identity, inspect_cell, run_case

    role = "E-prefix"
    snapshot(out, role, check)
    expected = identity(out, role)
    stats = {}
    for case in grid["order"]:
        if not case.endswith("-advance"):
            continue
        spec = grid["cases"][case]
        folder = out / "cells" / role / case
        if check or (folder / "complete.json").exists():
            facts = inspect_cell(out, case, role, spec, folder, expected)
        elif limit:
            facts = run_case(out, case, role, spec, folder, expected)
            limit -= 1
        else:
            print("next prefix", case, flush=True)
            return None
        base = out / "cells/reference" / case
        ref = read(base / read(base / "complete.json")["attempt"] / "result.json")["facts"]
        if facts != ref:
            raise ValueError(("prefix difference", case))
        path = folder / read(folder / "complete.json")["attempt"]
        messages = (path / "worker.log").read_text().splitlines()
        stats[case] = [m for m in messages if m.startswith(("Cold prefix", "Rebound"))]
    if len(stats) != 19 or not any("Rebound 15m" in r for seq in stats.values() for r in seq):
        raise ValueError("missing actual advancement")
    target = out / "summaries" / role / "hits.json"
    if check and read(target) != stats:
        raise ValueError("changed prefix summary")
    if not check:
        save(target, stats)
    return limit
