"""Replay evidence checks. Never trust a summary without its signed inputs."""

import json
from datetime import datetime
from pathlib import Path

from verify_analysis_performance import read, sha

from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.util import canonical_json
from elliottwaver.visualization.brief_formatter import read_brief_report


def require(condition, *detail):
    if not condition:
        raise ValueError(detail)


def evidence(inputs, case, dest, spec):
    row = read(dest / "result.json")
    require(row["case"] == case and read(dest / "spec.json") == spec, case, "identity")
    facts = row["facts"]
    if "batch" in spec:
        from _performance_worker import archived

        actual = json.loads(canonical_json(archived(inputs, spec["batch"])))
        require(
            facts == actual and len(facts["members"]) == (3 if spec["batch"] == "d0a0aa3f" else 2),
            case,
            "batch",
        )
        return facts
    if "legacy" in spec:
        require(facts == legacy(inputs), case, "old data")
        return facts
    if "operation" in spec:
        require(row["costs"]["elapsed"] > 0, case, "operation")
        if spec["operation"] == "directory":
            require(
                len(facts["remaining"]) + len(facts["removed"]) >= 100, case, "directory sample"
            )
            require(
                facts["remaining"]
                == sorted(
                    str(p.relative_to(dest / "reports"))
                    for p in (dest / "reports").glob("*/archive/brief/*/brief.json")
                ),
                case,
                "directories",
            )
        elif spec["operation"] == "parents":
            require(len(facts) == 2 and all(v[0] for v in facts.values()), case, "parents")
        else:
            require(len(facts) == 4 and not any(facts.values()), case, "cross-feed")
        return facts
    if "faults" in spec:
        require(
            facts == read(dest / "faults/cases.json")
            and set(facts) == set(spec["faults"])
            and all(x["passed"] for x in facts.values()),
            case,
            "faults",
        )
        require(
            facts["active"]["info"] == [["EXPIRED", "TRIGGERED"], ["EXPIRED", "TARGET_REACHED"]],
            case,
            "swing plan",
        )
        return facts
    if "simulate" in spec:
        from elliottwaver.multi_archive import Archive
        from elliottwaver.util import digest
        from elliottwaver.visualization.brief_formatter import read_issuance

        require(facts["code"] == 0 and row["costs"]["elapsed"] > 0, case, "command")
        for receipt in facts["rows"]:
            path = (dest / receipt["path"]).resolve()
            require(path.is_relative_to(dest.resolve() / "reports"), case, "report path")
            b, _ = read_brief_report(path, expected_digest=receipt["archive"])
            require(
                read_issuance(path, b) == datetime.fromisoformat(receipt["receipt"])
                and b.last_bar_id == receipt["signal"]
                and b.source_snapshot_id == receipt["source"],
                case,
                "issuance",
            )
        if "variant" in spec:
            require(
                facts["calls"] == [[spec["symbol"], "1d"]] * 2 and len(facts["rows"]) == 2,
                case,
                "daily rerun",
            )
            if spec["variant"] == "repeat":
                require(facts["rows"][0] == facts["rows"][1], case, "retry")
        else:
            batch = Archive(dest / "reports").load(facts["board"])
            require(
                batch.members == ["000688.SH", "000698.SH"] and len(facts["rows"]) == 4,
                case,
                "roster",
            )
            require(
                digest(batch.model_dump_json().replace(str(dest), "<sandbox>"))
                == facts["board_digest"],
                case,
                "board",
            )
            require((dest / "reports/index.html").exists(), case, "homepage")
        return facts
    if "modules" in spec:
        nodes = read(dest / "nodes.json")
        require(
            nodes
            and len(nodes) == len(set(nodes))
            and set(x.split("::")[0] for x in nodes) == set(spec["modules"]),
            case,
            "suite",
        )
        require(facts == nodes, case, "test results")
        require(
            read(dest / "phases.json")
            == {n: {"setup": True, "call": True, "teardown": True} for n in nodes},
            case,
            "fixture phases",
        )
        return facts
    cost = row["costs"]
    require(min(cost["elapsed"], cost["cpu"], cost["rss_kib"]) > 0, case, "timing")
    require({"build", "publish", "prev"} <= cost["phases"].keys(), case, "timing coverage")
    main = "main-" + ("1d" if spec["background"] is None else "15m")
    if main not in cost["phases"]:
        # Only a paired same-bar run may omit the search phase. Independently
        # reopen the seed and the stored group, not just the worker's hit line.
        import re

        from elliottwaver.analysis_cache import ClosedSearch, Store

        require(
            dest.name == "measurement" and case in {"S1-cn-intraday", "S1-us-intraday"},
            case,
            "missing cold search",
        )
        seed = dest.parent / "seed"
        recorded = (dest / "worker.log").read_text()
        require(
            "Search lookup hit=True" in recorded and read(seed / "result.json")["facts"] == facts,
            case,
            "not a repeat",
        )
        (key,) = re.findall(r"Read \d+ bytes for ([a-f0-9]{64})", recorded)
        group = ClosedSearch.model_validate_json(Store(dest.parent / "facts/closed").read(key))
        ctx = group.restore()
        require(
            group.key == key
            and ctx.result.input_snapshot_id == facts["input"]
            and ctx.result.result_digest == facts["analysis"]
            and canonical_json(ctx.ranked_before_display) == (dest / "pool.json").read_text(),
            case,
            "repeat proof",
        )
    for name, value in cost["phases"].items():
        require(
            0 <= value["exclusive_s"] <= value["inclusive_s"] <= cost["elapsed"]
            and value["calls"] > 0,
            case,
            name,
        )
    path = (dest / row["path"]).resolve()
    require(path.is_relative_to(dest.resolve() / "reports"), case, "path")
    brief, analysis = read_brief_report(path, expected_digest=facts["archive"])
    require(brief.mode == "FROZEN_DATA_REPLAY" and not brief.retrospective, case, "mode")
    require(
        brief.result_digest == facts["analysis"] == analysis.result_digest
        and brief.status == facts["status"],
        case,
        "analysis",
    )
    require(
        sha(dest / "pool.json") == facts["pool"] and sha(dest / "proof.json") == facts["proof"],
        case,
        "full pool",
    )
    for key in ("rows", "gaps", "signal", "background", "cutoff"):
        require(spec[key] == facts[key], case, key, facts[key], spec[key])
    require(brief.as_of == datetime.fromisoformat(spec["cutoff"]), case, "cutoff")
    require(
        brief.source_snapshot_id == facts["source"] and brief.input_snapshot_id == facts["input"],
        case,
        "source",
    )
    if spec.get("arm") not in ("physical", "advance"):
        require(brief.source_snapshot_id == spec["snapshot"], case, "registered snapshot")
    data = SnapshotStore.read_archive(dest / "cache/snapshots" / facts["input"], facts["input"])
    require(
        len(data.bars) == spec["rows"] and len(missing_intervals(data)) == spec["gaps"],
        case,
        "coverage",
    )
    require(
        brief.last_bar_end_at == datetime.fromisoformat(spec["signal"]) == data.bars[-1].end_at,
        case,
        "signal time",
    )
    require(
        brief.last_bar_id
        == data.bars[-1].bar_id
        == facts["signal_id"]
        == spec.get("signal_id", facts["signal_id"]),
        case,
        "signal id",
    )
    if spec["background"]:
        require(
            brief.background
            and brief.background.timeframe == "60m"
            and brief.background.reading.market.last_end_at
            == datetime.fromisoformat(spec["background"])
            <= brief.last_bar_end_at,
            case,
            "hourly",
        )
    return facts


def verify_days(out, role):
    from _performance_chain import WINDOWS, artifacts
    from _performance_daily import load_day, material

    from elliottwaver.util import digest

    base = out / "cells" / role / "S5"
    rows = labels = 0
    for sym, window in WINDOWS.items():
        data = material(out / "inputs", sym)
        dates = [b.session_date for b in data.bars[-81:-1]]
        require(
            [str(dates[i]) for i in [0, 59, 79]] == ["2026-" + s for s in window],
            sym,
            "wrong window",
        )
        root = base / sym
        for limit in range(5, 61, 5):
            require(
                artifacts(root, limit) == read(root / f"segment-{limit}.json")["files"],
                sym,
                limit,
                "segment",
            )
        prior = []
        for n in range(1, 61):
            name = f"day-{n:02d}.json"
            result = read(root / name)
            row = result["row"]
            require(result["upstream"] == digest(prior), sym, n, "chain")
            require(
                row["day"] == str(dates[n - 1]) and row["signal"] == data.bars[n - 82].bar_id,
                sym,
                n,
                "signal",
            )
            load_day(root / "five", row, n <= 55)
            if role == "candidate":
                expected = read(out / "cells/reference/S5" / sym / name)["row"]
                require(
                    expected == row, sym, n, [key for key in row if row[key] != expected.get(key)]
                )
            prior.append(row)
            rows += 1
            for horizon in [5, 20]:
                path = Path("score") / f"{n:02d}-{horizon}.json"
                score = read(root / path)
                require(
                    score["due"] == str(dates[n + horizon - 1])
                    and score["rows"]["digest"] == row["digest"],
                    sym,
                    n,
                    horizon,
                )
                if role == "candidate":
                    require(
                        score == read(out / "cells/reference/S5" / sym / path),
                        sym,
                        n,
                        horizon,
                        "settlement",
                    )
                labels += 1
    require((rows, labels) == (240, 480), "daily denominators")
    return dict(days=rows, labels=labels)


def reject_corruptions(inputs, case, dest, spec):
    """Attack a disposable copy, with no certificate file to catch the edit for us."""
    import shutil
    import tempfile

    from verify_analysis_performance import save

    evidence(inputs, case, dest, spec)
    rejected = []
    with tempfile.TemporaryDirectory(dir=dest.parent) as temporary:
        root = Path(temporary) / "probe"
        shutil.copytree(dest, root)
        initial = read(root / "result.json")
        path = root / initial["path"]
        for name in ["manifest", "missing", "hidden", "cutoff", "timing", "gap", "archive"]:
            row = read(root / "result.json")
            if name == "manifest":
                (path / "manifest.json").write_text("{}")
            elif name == "missing":
                (path / "brief.json").unlink()
            elif name == "hidden":
                pool = read(root / "pool.json")
                require(len(pool) > 3, "need a hidden candidate")
                pool[3] = pool[0]
                save(root / "pool.json", pool)
            elif name == "cutoff":
                row["facts"]["signal"] = "2026-01-01T00:00:00+00:00"
            elif name == "timing":
                del row["costs"]["phases"]["publish"]
            elif name == "gap":
                row["facts"]["gaps"] += 1
            elif name == "archive":
                row["facts"]["archive"] = "0" * 64
            save(root / "result.json", row)
            from elliottwaver.errors import ElliottWaverError

            try:
                evidence(inputs, case, root, spec)
            except (ValueError, OSError, ElliottWaverError):
                rejected.append(name)
            else:
                raise ValueError(("missed corruption", name))
            save(root / "result.json", initial)
            for item in (
                "pool.json",
                initial["path"] + "/manifest.json",
                initial["path"] + "/brief.json",
            ):
                shutil.copyfile(dest / item, root / item)
        evidence(inputs, case, root, spec)
    return rejected


def legacy(inputs):
    """Reopen ten legacy live briefs and five frozen equity desks, and rebind H2/H4 signals."""
    from elliottwaver.visualization.brief_formatter import read_issuance

    root = inputs.parent / "oracle/legacy/originals"
    prereg = read(inputs / "inputs.json")
    results = {}
    for row in prereg["M1"]:
        directory = root / row["path"]
        require(directory.resolve().is_relative_to(root), directory)
        b, _ = read_brief_report(directory, expected_digest=row["digest"])
        require(
            read_issuance(directory, b) and sha(directory / "issuance.json") == row["receipt"],
            directory,
            "receipt",
        )
        results[str(directory.relative_to(root))] = b.brief_digest
    require(len(results) == 10, "M1 denominator")
    for p in root.rglob("SPY/archive/brief/*/brief.json"):
        b, _ = read_brief_report(p.parent)
        require(b.mode == "FROZEN_DATA_REPLAY" and b.symbol == "SPY", p)
        results[str(p.parent.relative_to(root))] = b.brief_digest
    require(len(results) == 15, "H5 denominator")
    study = read(inputs / "manifest.json")
    count = {}
    for key in ("H2", "H4"):
        items = study[key]
        for sid in sorted({r["snapshot"] for r in items}):
            bundle = SnapshotStore.read_archive(inputs / "cache/snapshots" / sid, sid)
            tape = {b.bar_id: b for b in bundle.raw_bars}
            for item in items:
                if item["snapshot"] != sid:
                    continue
                signal = tape[item["signal"]]
                require(
                    signal.end_at == datetime.fromisoformat(item["bar_end_at"])
                    and signal.usable_at <= datetime.fromisoformat(item["as_of"]),
                    item,
                )
        count[key] = len(items)
    require(count == {"H2": 20, "H4": 240}, count)
    return {"legacy": results, "registered_signals": count}
