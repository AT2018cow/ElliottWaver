"""Close the offline evidence chain. Final reads never manufacture absent cells."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from scripts import _wave_candidate, _wave_chain, _wave_disagreements, _wave_legs
from scripts._wave_board import board_root, boards, data_for, read, verify
from scripts._wave_cli import cli_cases
from scripts._wave_expiry import exercise
from scripts._wave_oracle import calendar_oracle
from scripts._wave_pages import check_pages
from scripts._wave_reference import release_files
from scripts._wave_score import evaluate
from scripts._wave_storage import audit_storage
from scripts.verify_multi_index import require, sha
from scripts.verify_search_usability_offline import _identity, _outcomes


def reopen_controls(run, seal):
    import importlib.metadata
    import platform
    from datetime import datetime

    from elliottwaver.data.calendar import load_calendar
    from elliottwaver.data.router import route_symbol
    from elliottwaver.retention import window_start
    from elliottwaver.visualization.brief_formatter import read_brief_report
    from scripts._wave_oracle import h1_oracle, maturity_grid
    from scripts._wave_reference import validate_h2
    from scripts.verify_multi_index import check_minutes

    receipt = read(run / "baseline-seal.json")
    require(
        read(run / "checkpoint.json")["baseline"] == sha(run / "baseline-seal.json"),
        "control receipt",
    )
    for key, value in receipt["versions"].items():
        require(
            (platform.python_version() if key == "python" else importlib.metadata.version(key))
            == value,
            key,
        )
    baseline = run / "baseline"
    original = read(baseline / "verified.json")
    require(validate_h2(run, seal) == original["H2"], "control H2")
    require(sha(baseline / "M2.json") == original["M2"], "control M2")
    require(
        canonical_json(maturity_grid(run, seal)) == (baseline / "H4.json").read_text(), "maturity"
    )
    check_minutes(baseline / "M3", data_for(run))
    for key in seal["policy"]["H1"]:
        ref = original["CLI"][key]
        b, _ = read_brief_report(run / ref["path"], expected_digest=ref["digest"])
        case = seal["fixed"][key]["case"]
        require(b.last_bar_id == case["signal_bar_id"], key)
        for limit in seal["policy"]["limits"]:
            scope = f"{key}-{limit}"
            path = baseline / scope / "cell.json"
            require(sha(path) == original[scope]["sha"], key)
            control = read(path)
            for output in control["paths"].values():
                directory = run / output["folder"]
                prior, _ = read_brief_report(directory)
                require(
                    prior.last_bar_id == case["signal_bar_id"]
                    and output["sizes"] == {p.name: p.stat().st_size for p in directory.iterdir()},
                    key,
                )
            if limit == 6000:
                book = _wave_candidate.frozen_source(run, case["source"]["snapshot_id"])
                result = h1_oracle(book, control, prior, seal["policy"]["expectations"][b.symbol])
                require(digest(result) == digest(original[scope]["expected"]), key)
    require(len(original["H5"]) == 5, "legacy sample count")
    for key, ref in original["H5"].items():
        folder = run / ref["path"]
        b, _ = read_brief_report(folder, expected_digest=ref["digest"])
        require(
            b.symbol == "SPY"
            and b.mode == "FROZEN_DATA_REPLAY"
            and b.last_bar_id == ref["raw"]
            and sha(folder / "manifest.json") == ref["manifest"],
            key,
        )
    policy = read(baseline / "storage.json")
    for row in policy["retention"]:
        now = datetime.fromisoformat(row["cutoff"])
        for market, symbol in [("CN", "000688.SH"), ("US", "SPX")]:
            instrument = route_symbol(symbol)
            start = window_start(instrument, now)
            sessions = load_calendar(instrument, start.date(), now.date()).sessions
            days = [
                s.date.strftime("%m-%d")
                for s in sessions
                if s.trading_segments and start <= s.first_trade_at <= now
            ]
            require(days == row[market], (market, days, row))
    print("Controls H1 4 H2 20 H3 3 H4 480 H5 5 calendars 6", flush=True)


def check_suite(directory):
    suite = read(directory / "suite.json")
    summary = read(directory / "summary.json")
    actual = _identity()
    for k, v in actual.items():
        require(suite[k] == summary[k] == v, k)
    nodes = suite["nodes"]
    require(nodes and len(nodes) == len(set(nodes)), "invalid discovery")
    require(summary["complete"] and summary["passed"] == summary["total"] == len(nodes), "offline")
    require(_outcomes(directory, suite) == dict.fromkeys(nodes, "PASSED"), "offline node coverage")
    return dict(count=len(nodes), discovery=digest(suite))


def check_existing(args):
    def compare(path, value):
        require(Path(path).read_text() == value, path)

    args.resume = True
    for module, action in [
        (_wave_candidate, _wave_candidate.run_current),
        (_wave_chain, _wave_chain.run_chain),
        (_wave_legs, _wave_legs.check_legs),
        (_wave_disagreements, lambda a: _wave_disagreements.verify_counterexample(a.run)),
    ]:
        with (
            patch.object(module, "atomic_write", compare),
            patch.object(
                module, "build_brief", side_effect=ValueError("missing evidence"), create=True
            ),
        ):
            action(args)


def deliver(args, plan, final=False):
    run = args.run = args.run.resolve()
    seal = read(run / "manifest.json")
    require(seal["policy"] == read(args.protocol) and seal["plan"] == sha(plan), "registration")
    require(
        seal["config"] == sha(run / "replay.yaml") and seal["multi"] == sha(run / "inputs.json"),
        "inputs",
    )
    for key, value in seal["H5"].items():
        require(sha(Path("docs/reviews") / (key + ".md")) == value, key)
    calendar_oracle(seal)
    release_files(run, seal["policy"]["baseline"])
    package = package_source_digest()
    if final:
        reopen_controls(run, seal)
        check_existing(args)
    if final or args.batch == "F":
        evaluate(SimpleNamespace(action="check", run=run, split=None), seal)
        if not final:
            return
    out = board_root(run)
    data = data_for(run)
    if final:
        verify(run, out, data)
        require((out / "expiry/retention-22.json").is_file(), "missing retention")
    else:
        boards(run, out, data, smoke=args.limit == 1)
        if args.limit:
            return
    evidence = dict(
        baseline=sha(run / "baseline-seal.json"),
        package=package,
        cli=cli_cases(run, out, checking=final),
        browser=check_pages(out, checking=final),
        storage=audit_storage(run, out, checking=final),
        expiry=exercise(out / "expiry"),
        study=sha(out / "study/observations.json"),
        minutes=sha(out / "minutes/evidence.json"),
        scripts={f.name: sha(f) for f in Path("scripts").glob("*wave*.py")},
    )
    require(package == package_source_digest(), "changed while running")
    if final:
        require(canonical_json(evidence) == (out / "verified.json").read_text(), "G receipt")
        evidence["offline"] = check_suite(run / "offline-final")
        atomic_write(out / "final.json", canonical_json(evidence))
        summarize_run(run, out, evidence)
    else:
        atomic_write(out / "verified.json", canonical_json(evidence))
    print("FINAL" if final else "G", out, digest(evidence), flush=True)


def summarize_run(run, out, evidence):
    from scripts._wave_freeze import paper_root
    from scripts._wave_score import score_root

    scores = score_root(paper_root(run)) / "all"
    study = read(scores / "summary.json")
    payments = read(out / "expiry/retention-22.json")
    count = evidence["offline"]["count"]
    cases = read(out / "study/observations.json")
    times = [read(Path(name)) for name in sorted({s["receipt"] for s in cases})]
    summaries = read(scores / "metrics.json")
    size = evidence["storage"]
    lines = [
        "# 当前浪段与证据 · 离线验收",
        "",
        f"源码摘要 `{evidence['package']}`。完整离线测试 {count}/{count}。未发行新版本。",
        "",
        f"原始发行及日历对照见 baseline。单项对照 H1 8 组、H2 20 组双路径、H3 3 组、H5 5 份旧档。组合 M1 5 项、M2 32 对、M3 3 组、M4 13 组模拟。组合冷算 {sum(r['first'] for r in times):.1f} 秒，复用 {sum(r['reuse'] for r in times):.1f} 秒。串行回放峰值 {max(r['peak'] for r in times)} KiB。",
        "",
        "## 可打开的离线样例",
        "",
    ]
    for name, label in [
        ("originals", "原始归档汇编"),
        ("day-3", "9 月 3 日"),
        ("day-4", "9 月 4 日"),
        ("fixture-20", "模拟扩容 20 项"),
    ]:
        page = (out / "examples" / name).relative_to(run)
        lines.append(f"- [{label}]({page}.html) · [打印]({page}.pdf)")
    for key, case in evidence["cli"].items():
        lines.append(f"- [{key} 详情]({Path(case['file']).relative_to(run)})")
    lines.extend(
        [
            "",
            "## 同输入体积",
            "",
            "| 版本 | 份数 | 中位字节 | 最大字节 | 总字节 | 已分配字节 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for key in ["release", "light", "chart", "json", "copies"]:
        row = size[key]
        lines.append(
            f"| {key} | {row['n']} | {row['median']} | {row['peak']} | {row['total']} | {row['allocated']} |"
        )
    lines.extend(
        [
            "",
            f"另建渲染缓存 {size['extra_render_input_cache'][1]} 字节。模拟连续 22 日发行，删除 17 份，含历史和缓存的已分配字节从 {payments['storage']['all'][1]} 降到 {payments['storage']['five'][1]}。仅在隔离副本核对。",
            "",
            "## 冻结研究",
            "",
            f"[历史报告]({scores.relative_to(run)}/summary.md) 有 2880 条主实验记录和 480 条消融记录。按每月前五个交易日取样。以下仅列评价段，不能视作前向证据或当前胜率。",
            "",
        ]
    )
    for h in (5, 20):
        group = summaries[f"evaluation-{h}"]["all"]
        for arm in ("R0", "R4", "P"):
            row = group[arm]
            price = row["price"]
            label = f"{price['correct']}/{price['n']}" if price["n"] else "无可评分方向"
            lines.append(
                f"- {h} 日 {arm} 方向先达为{label}，与 P 共同可评 {row['pairs']['P']['price_hit']['n']} 个。"
            )
    lines.append("\n新解释的方向效果证据不足。未验证真实发行、预测增益或交易收益。")
    atomic_write(run / "summary.md", "\n".join(lines) + "\n")
    checkpoint = read(run / "checkpoint.json")
    checkpoint.update(
        last="G",
        next=None,
        package=evidence["package"],
        final=str(out.relative_to(run) / "final.json"),
    )
    atomic_write(
        run / "summary.json",
        canonical_json(
            dict(
                evidence=evidence,
                study=study,
                summary=sha(run / "summary.md"),
                final=sha(out / "final.json"),
            )
        ),
    )
    atomic_write(run / "checkpoint.json", canonical_json(checkpoint))
