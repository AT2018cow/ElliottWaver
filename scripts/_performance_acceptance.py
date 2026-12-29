"""Reopen the full-suite ledger, phase evidence, and final paired comparisons."""

import json
from statistics import median

from _performance_check import require
from _performance_timing import tasks
from verify_analysis_performance import ROOT, identity, read, save, sha, tree


def offline(folder):
    from verify_search_usability_offline import _identity, _outcomes

    summary = read(folder / "summary.json")
    plan = read(folder / "suite.json")
    require(plan == {**_identity(), "nodes": plan["nodes"]}, "changed test inventory")
    nodes = plan["nodes"]
    actual = _outcomes(folder, plan)
    require(
        nodes and len(nodes) == len(set(nodes)) and actual == dict.fromkeys(nodes, "PASSED"),
        "offline results",
    )
    require(
        summary["complete"] is True and summary["passed"] == summary["total"] == len(nodes),
        "partial suite",
    )
    return len(nodes)


def comparison(out, grid):
    root = out / "timing/final"
    results = read(root / "summary.json")
    require(set(results) == {case for case, *_ in tasks(grid)}, "wrong final grid")
    rows = {}
    for name, study in results.items():
        sides = {}
        for arm in "AB":
            records = []
            for i, pair in enumerate(study["pairs"], 1):
                base = root / name / str(i)
                path = base / read(base / "complete.json")["attempt"] / arm
                metrics = pair[arm]["measurement"]
                log = (path / "measurement/worker.log").read_text()
                resources = read(path / "measurement/resources.json")["peak"]
                cache_size = sum(f.stat().st_size for f in (path / "facts").rglob("*.fact"))
                ready = [v["ready"] for v in metrics.get("phases", {}).values() if "ready" in v]
                records.append(
                    dict(
                        **resources,
                        process=metrics["process"],
                        core=metrics["elapsed"],
                        cpu=metrics["cpu"],
                        first=min(ready) if ready else None,
                        cache_bytes=cache_size,
                        hits=log.count("hit=True"),
                        lookups=log.count("Search lookup hit="),
                    )
                )
            sides[arm] = records
        rows[name] = dict(
            measurements=sides,
            fractions=study["fractional_savings"],
            differences=study["differences"],
            status=study["status"],
            noise=study["noise"],
            median=study["median"],
            limits=[min(study["differences"]), max(study["differences"])],
        )
    return rows


def markdown(summary):
    rows = [
        "# v1.5.0 与候选配对计时",
        "",
        "核心秒为进入离线调用后至返回。进程秒含进程启动与输入准备，模拟重跑的进程秒含建立初始状态。RSS 为 200 ms 采样峰值，可能重复计共享页。读写字节为 /proc 采样，含计时外准备及证据导出。",
        "",
        "| 场景 | 对 | 核心秒 A→B | 配对节省中位数 [范围] | 进程秒 A→B | CPU 秒 A→B | 峰值 MiB A→B | B 命中 | 结论 |",
        "|---|---:|---|---|---|---|---|---|---|",
    ]
    for name, row in summary["timing"].items():
        both = row["measurements"]

        def show(metric, stat=median, scale=1, sides=both):
            return "→".join(
                f"{stat(x[metric] for x in side) / scale:.2f}" for side in sides.values()
            )

        b = both["B"]
        hits = sum(x["hits"] for x in b)
        queries = sum(x["lookups"] for x in b)
        lower, upper = row["limits"]
        rows.append(
            f"| {name} | {len(b)} | {show('core')} | {row['median']:.3f} [{lower:.2f}, {upper:.2f}] | {show('process')} | {show('cpu')} | {show('rss_kib', max, 1024)} | {hits}/{queries} | {row['status']} |"
        )
    rows += [
        "",
        "## 逐对计时和资源",
        "",
        "读写为进程树 rchar、wchar 采样最大值，含页缓存，实际块设备字节另存 summary.json。缓存为该侧运行后可丢弃计算文件合计。复式模拟包含场景内的初始调用。",
        "",
        "| 场景 | 次序 | 核心秒 A→B | 节省秒 | 节省比例 | 读 MiB A→B | 写 MiB A→B | B 缓存 MiB |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, row in summary["timing"].items():
        sides = row["measurements"]
        for i, (a, b) in enumerate(zip(sides["A"], sides["B"], strict=True)):
            rows.append(
                f"| {name} | {'BA' if i % 2 else 'AB'} | {a['core']:.3f}→{b['core']:.3f} | "
                f"{row['differences'][i]:.3f} | {row['fractions'][i]:.1%} | "
                f"{a['rchar'] / 2**20:.2f}→{b['rchar'] / 2**20:.2f} | "
                f"{a['wchar'] / 2**20:.2f}→{b['wchar'] / 2**20:.2f} | {b['cache_bytes'] / 2**20:.2f} |"
            )
    rows.extend(["", f"失败尝试共 {len(summary['failures'])} 次（包括重试前的失败）。"])
    for r in summary["failures"]:
        rows.append(
            f"- {r['case']} · {r.get('role', '')} · 退出码 {r.get('exit_code')} · 超时 {r.get('timeout')} · {r.get('error', '')}"
        )
    return "\n".join(rows) + "\n"


def finalize(out, grid, check):
    from _performance_chain import WINDOWS, daily_attempts

    passed = daily_attempts(out)

    for role in ("candidate", "reference"):
        base = out / "cells" / role / "S5"
        for sym in WINDOWS:
            for n in range(5, 61, 5):
                step = read(base / sym / f"segment-{n}.json")
                require(
                    passed.get(step["attempt"]) == (role, f"S5-{sym}-{n}"), "missing daily attempt"
                )
        stamp = read(base / "seal.json")
        active = identity(out, role)
        require(
            stamp["code"] == active["code"]
            and stamp["environment"] == active["environment"]
            and stamp["role"] == role
            and stamp["inputs"] == sha(out / "manifest.json")
            and stamp["windows"] == WINDOWS
            and stamp["script"] == sha(ROOT / "scripts/_performance_daily.py"),
            "day seal",
        )
    for market in ("cn", "us"):
        root = out / "experiments"
        traces = [
            read(root / f"trace-S1-{market}-intraday-{role}" / "trace.json")
            for role in ("E", "E-retry")
        ]
        require(
            traces[0]
            and traces[0] == traces[1]
            and all(0 <= r["charged"] <= r["grant"] for r in traces[0]),
            "retry accounting",
        )
    ledger = [json.loads(row) for row in (out / "attempts.jsonl").read_text().splitlines()]
    extras = {}
    terminals = ("interactive", "interactive2", "interactive3")
    for label in ("wheel", *terminals, "browser"):
        folder = out / "delivery" / label
        stamp = read(folder / "complete.json")
        require(
            stamp["code"] == tree(ROOT / "src") and stamp["files"] == tree(folder / "result"),
            label,
            "delivery changed",
        )
        extras[label] = stamp["metrics"]
        if label in terminals:
            for arm, times in extras[label].items():
                require(times == read(folder / "result" / arm / "times.json"), label, arm)
                emissions = [t for t, msg in times["events"] if "已发行" in msg]
                require(
                    (len(emissions) == 4 and emissions[0] == times["first"] < times["board"])
                    if arm == "candidate"
                    else (not emissions and times["first"] == times["board"]),
                    label,
                    arm,
                    "progress",
                )
    require(
        extras["wheel"]["verified"]
        and extras["browser"]["widths"] == [1360, 390]
        and all(set(extras[k]) == {"reference", "candidate"} for k in terminals),
        "delivery",
    )
    report = dict(
        source=identity(out, "candidate"),
        offline=offline(out / "offline"),
        delivery=extras,
        days=240,
        labels=480,
        grid=len(grid["order"]),
        timing=comparison(out, grid),
        failures=[r for r in ledger if r.get("status") == "FAILED"],
        attempts=sha(out / "attempts.jsonl"),
        tools=tree(ROOT / "scripts"),
    )
    if check:
        require(
            report == read(out / "summary.json")
            and markdown(report) == (out / "report.md").read_text(),
            "final summary mismatch",
        )
    else:
        save(out / "summary.json", report)
        (out / "report.md").write_text(markdown(report))
    print(
        "Verified",
        report["grid"],
        "cells, 240 days, 480 labels,",
        report["offline"],
        "offline tests",
    )
