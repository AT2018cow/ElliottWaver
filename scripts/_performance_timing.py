"""Precommitted fresh-process measurements. Resume at complete pair boundaries."""

from pathlib import Path
from statistics import median
from time import perf_counter

from verify_analysis_performance import event, identity, read, save, sha, tree, worker


def tasks(grid):
    for case in grid["timed"]:
        warm = None
        if case.endswith("-advance"):
            fields = case.split("-")
            fields[-2] = str(int(fields[-2]) - 1)
            warm = "-".join(fields)
        yield case, case, warm
    for case in grid["same_bar"]:
        yield case + "-again", case, case


def one(out, grid, role, path, case, warm, check, switches=()):
    from _performance_check import evidence

    costs = {}
    for label, key in (("seed", warm), ("measurement", case)):
        if not key:
            continue
        dest = path / label
        spec = grid["cases"][key]
        if not check:
            start = perf_counter()
            worker(out, role, key, dest, spec, fact_root=path / "facts", switches=switches)
            seconds = perf_counter() - start
            save(
                path / f"{label}.json", dict(role=role, elapsed=seconds, case=key, files=tree(dest))
            )
        stamp = read(path / f"{label}.json")
        if (stamp["role"], stamp["case"], stamp["files"]) != (role, key, tree(dest)):
            raise ValueError(("missing measurement", dest))
        value = evidence(out / "inputs", key, dest, spec)
        ref = out / "cells/reference" / key
        original = read(ref / "complete.json")
        record = ref / original["attempt"] / "result.json"
        if sha(record) != original["files"]["result.json"] or read(record)["facts"] != value:
            raise ValueError(("timed behavior changed", path, key))
        costs[label] = read(dest / "result.json")["costs"] | dict(process=stamp["elapsed"])
    return costs


def repeat(out, grid, base, item, order, check, roles, methods):
    name, case, warm = item
    expected = {token: identity(out, roles[token]) for token in order}
    meta = dict(
        name=name, order=order, identities=expected, switches=methods, script=sha(Path(__file__))
    )
    if check:
        stamp = read(base / "complete.json")
        if meta != stamp["identity"]:
            raise ValueError(("timing identity mismatch", base))
        path = base / stamp["attempt"]
        if path.resolve().parent != base.resolve() or tree(path) != stamp["files"]:
            raise ValueError(("timing evidence lost", base))
    else:
        path = base / f"attempt-{len(list(base.glob('attempt-*'))) + 1:04d}"
        path.mkdir(parents=True)
        event(out, case=name, order=order, attempt=str(path.relative_to(out)), status="RUNNING")
    values = {}
    try:
        for token in order:
            values[token] = one(
                out, grid, roles[token], path / token, case, warm, check, methods.get(token, [])
            )
        if not check:
            save(base / "complete.json", dict(identity=meta, attempt=path.name, files=tree(path)))
            event(out, case=name, order=order, attempt=str(path.relative_to(out)), status="PASSED")
            print(
                name,
                order,
                [round(values[t]["measurement"]["elapsed"], 3) for t in order],
                flush=True,
            )
    except BaseException as exc:
        event(out, case=name, order=order, status="FAILED", error=str(exc)[:600])
        raise
    return values


def compare(pairs, noise):
    diffs = [p["A"]["measurement"]["elapsed"] - p["B"]["measurement"]["elapsed"] for p in pairs]
    baseline = [p["A"]["measurement"]["elapsed"] for p in pairs]
    new = [p["B"]["measurement"]["elapsed"] for p in pairs]
    positive = sum(x > 0 for x in diffs) > len(diffs) / 2
    negative = sum(x < 0 for x in diffs) > len(diffs) / 2
    status = "INCONCLUSIVE"
    if median(diffs) > noise and positive:
        status = "FASTER"
    if median(diffs) < -noise and negative:
        status = "SLOWER"
    return dict(
        status=status,
        noise=noise,
        baseline=baseline,
        candidate=new,
        differences=diffs,
        median=median(diffs),
        fractional_savings=[d / a for d, a in zip(diffs, baseline, strict=True)],
        within_five=sum(t <= 5 for t in new),
        pairs=pairs,
    )


def timing(out, grid, limit, check, *, study="noise", items=None, roles=None, methods=None):
    control = study == "noise"
    roles = roles or {"A": "reference", "B": "candidate"}
    methods = methods or {}
    root = out / "timing" / study
    rows = {}
    for item in items or list(tasks(grid)):
        name = item[0]
        orders = ["A"] * grid["noise_repeats"] if control else grid["repeats"].copy()
        values = []
        if not control:
            ref = read(out / "timing/noise/summary.json")[name]
            noise = ref["noise"]
        for n, order in enumerate(orders, 1):
            folder = root / name / str(n)
            verify = check or (folder / "complete.json").exists()
            if not verify and limit < 1:
                save(root / "progress.json", dict(next_case=name, repeat=n, order=order))
                print("next timing", name, n, order)
                return False
            values.append(repeat(out, grid, folder, item, order, verify, roles, methods))
            if not verify:
                limit -= 1
            if not control and n == 3 and compare(values, noise)["status"] == "INCONCLUSIVE":
                orders.extend(["BA", "AB"])
        if control:
            seconds = [v["A"]["measurement"]["elapsed"] for v in values]
            rows[name] = dict(
                noise=median(abs(a - b) for a, b in zip(seconds, seconds[1:], strict=False)),
                times=seconds,
                records=values,
            )
        else:
            rows[name] = compare(values, noise)
    if check:
        if read(root / "summary.json") != rows:
            raise ValueError("timing summary mismatch")
    else:
        save(root / "summary.json", rows)
    return True
