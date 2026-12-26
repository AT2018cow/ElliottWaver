"""Self-contained examples and marked presentation-only variants for offline review."""

import os
import signal
import subprocess
import time
from pathlib import Path

from elliottwaver.cli.multi_index import assemble
from elliottwaver.cli.watchlists import Selection
from elliottwaver.multi_archive import Archive
from elliottwaver.schemas.multi_index import PeriodResult
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.multi_index import html
from scripts._wave_board import read
from scripts._wave_storage import measure
from scripts.verify_multi_index import require, sha


def m4(out):
    records = read(out / "study/observations.json")
    batch = []
    for day in (3, 4):
        p = Path(
            next(
                row["archive"] for row in records if row["variant"] == "batch" and row["day"] == day
            )
        )
        batch.append(Archive(p.parents[2]).load(p.name))
    base = out / "examples"
    archive = Archive(base / "simulated")
    rows = []
    sizes = {}
    for n in (1, 5, 20):
        current = None
        for label in ["first", "repeat", "one"] + (
            ["partial", "failed", "intraday", "membership"] if n == 5 else []
        ):
            entries = []
            for i in range(n):
                source = batch[int(i == 0 and label == "one")]
                row = source.rows[i % 4].model_copy(deep=True)
                row.name = f"模拟 {i + 1} · " + row.name
                row.symbol = f"SIM-{i + 1:02}" if i or label != "membership" else "SIM-21"
                row.origins = ["@工程模拟"]
                for value in row.periods.values():
                    value.path = ""
                if label == "failed" or (i == 1 and label == "partial"):
                    row.periods = {
                        "1d": PeriodResult(
                            timeframe="1d", state="FAILED", reason="模拟行情不可用", code=3
                        )
                    }
                if i == 1 and label == "intraday":
                    row.periods["15m"] = PeriodResult(
                        timeframe="15m", state="FAILED", reason="模拟盘中失败", code=3
                    )
                entries.append(row)
            selection = Selection(
                identity="default",
                title="模拟扩容 · 不代表实际名单 · " + label,
                inputs=["@工程模拟"],
                origins={r.symbol: r.origins for r in entries},
                errors={},
                groups={},
            )
            cutoff = batch[1].cutoff
            trial = assemble(
                selection, entries, cutoff, "FROZEN_DATA_REPLAY", "SIMULATION", current
            )
            if label == "first":
                current = trial
            if label == "membership":
                require(trial.added == ["SIM-21"] and trial.removed == ["SIM-01"], label)
            folder = archive.install(trial)
            loaded = archive.load(trial.run_id)
            require(loaded == trial and loaded.counts["rows"] == n, label)
            require(
                trial.counts["failed"] == {"partial": 1, "failed": 5, "intraday": 1}.get(label, 0),
                label,
            )
            if label in {"repeat", "one"}:
                changed = [
                    r.symbol
                    for r in trial.rows
                    if r.periods["1d"].prior["archive"] != r.periods["1d"].archive
                ]
                require(len(changed) == int(label == "one"), label)
            key = f"fixture-{n}-{label}"
            sizes[key] = measure(folder)
            rows.append(
                dict(key=key, id=trial.run_id, count=n, manifest=sha(folder / "manifest.json"))
            )
            if label == "first":
                atomic_write(base / f"fixture-{n}.html", html(trial, base, base))
    pages = {
        f"fixture-{n}": dict(fixture=True, members=[f"SIM-{i + 1:02}" for i in range(n)])
        for n in (1, 5, 20)
    }
    for i, b in enumerate(batch, 3):
        pages[f"day-{i}"] = dict(fixture=False, members=b.members)
        atomic_write(base / f"day-{i}.html", html(b, base, base))
    (folder,) = list((out / "M1/multi/runs").iterdir())
    m1 = Archive(out / "M1").load(folder.name)
    pages["originals"] = dict(fixture=False, members=m1.members)
    atomic_write(base / "originals.html", html(m1, base, base))
    atomic_write(base / "pages.json", canonical_json(pages))
    atomic_write(base / "trials.json", canonical_json(dict(rows=rows, sizes=sizes)))


def browser(base):
    # Browser engines reserve a very large virtual address space. Limit total resident
    # memory by process group and elapsed time, including every Chromium subprocess.
    env = dict(os.environ)
    if not env.get("NODE_PATH"):
        candidates = list((Path.home() / ".npm/_npx").glob("*/node_modules/playwright"))
        if candidates:
            env["NODE_PATH"] = str(candidates[0].parent)
    if not env.get("WAVE_CHROMIUM"):
        engines = list(
            (Path.home() / ".cache/ms-playwright").glob(
                "chromium_headless_shell-*/chrome-linux/headless_shell"
            )
        )
        if engines:
            env["WAVE_CHROMIUM"] = str(engines[-1])
    process = subprocess.Popen(
        [
            "node",
            "--max-old-space-size=192",
            str(Path(__file__).with_name("wave_browser.cjs")),
            str(base),
        ],
        env=env,
        start_new_session=True,
    )
    peak = 0
    start = time.monotonic()
    try:
        while process.poll() is None:
            children = {process.pid}
            usage = {}
            parents = {}
            for path in Path("/proc").glob("[0-9]*/stat"):
                try:
                    stat = path.read_text().rsplit(")", 1)[1].split()
                    pid = int(path.parent.name)
                    parents[pid] = int(stat[1])
                    usage[pid] = int(stat[21]) * os.sysconf("SC_PAGE_SIZE")
                except (ValueError, IndexError, OSError):
                    continue
            while extra := {p for p, v in parents.items() if v in children} - children:
                children.update(extra)
            peak = max(peak, sum(usage.get(k, 0) for k in children))
            require(
                peak < 2048 * 1024**2 and time.monotonic() - start < 210, "browser resource limit"
            )
            time.sleep(0.25)
        require(process.returncode == 0, "offline browser failure")
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    atomic_write(
        base / "browser-rss.json",
        canonical_json(dict(peak=peak, script=sha(Path(__file__).with_name("wave_browser.cjs")))),
    )


def check_pages(out, checking=False):
    base = out / "examples"
    if not checking and not (base / "trials.json").exists():
        m4(out)
    if not checking and not (base / "evidence.json").exists():
        browser(base)
        atomic_write(
            base / "evidence.json",
            canonical_json({x.name: sha(x) for x in base.iterdir() if x.is_file()}),
        )
    inventory = read(base / "evidence.json")
    require(
        inventory
        == {x.name: sha(x) for x in base.iterdir() if x.is_file() and x.name != "evidence.json"},
        "browser asset mismatch",
    )
    require(
        read(base / "browser-rss.json")["script"]
        == sha(Path(__file__).with_name("wave_browser.cjs")),
        "browser change",
    )
    pages = read(base / "pages.json")
    results = read(base / "browser.json")["results"]
    require(
        set(pages) == {"day-3", "day-4", "originals", "fixture-1", "fixture-5", "fixture-20"},
        "missing pages",
    )
    require(len(results) == 15, "browser grid")
    for key, item in pages.items():
        content = (base / f"{key}.html").read_text()
        n = len(item["members"])
        require(content.count("<article ") == n and all(s in content for s in item["members"]), key)
        require((base / f"{key}.pdf").read_bytes().startswith(b"%PDF"), key)
        for width in [1360, 1024, 390] if item["fixture"] else [1360, 390]:
            require(dict(id=key, width=width, count=n) in results, key)
            for suffix in ("", "-cards"):
                name = base / f"{key}-{width}{suffix}.png"
                require(name.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", name)
    data = read(base / "trials.json")
    require(len(data["rows"]) == len(data["sizes"]) == 13, "fault fixtures")
    archive = Archive(base / "simulated")
    required = {f"fixture-{n}-{label}" for n in (1, 5, 20) for label in ("first", "one", "repeat")}
    required.update(
        "fixture-5-" + label for label in ("partial", "failed", "intraday", "membership")
    )
    require(
        set(data["sizes"]) == {x["key"] for x in data["rows"]} == required,
        "simulated cases changed",
    )
    for x in data["rows"]:
        b = archive.load(x["id"])
        folder = archive.folder(b.run_id)
        _, count, label = x["key"].split("-")
        require(
            x["count"] == int(count) and b.config_hash == "SIMULATION" and b.title.endswith(label),
            x,
        )
        require(b.counts["failed"] == {"partial": 1, "failed": 5, "intraday": 1}.get(label, 0), x)
        if label == "first":
            require((base / f"fixture-{count}.html").read_text() == html(b, base, base), x)
        if label == "membership":
            require(b.added == ["SIM-21"] and b.removed == ["SIM-01"], x)
        if label in {"one", "repeat"}:
            require(
                sum(r.periods["1d"].prior["archive"] != r.periods["1d"].archive for r in b.rows)
                == int(label == "one"),
                x,
            )
        require(
            x["count"] == len(b.rows)
            and x["manifest"] == sha(folder / "manifest.json")
            and measure(folder) == data["sizes"][x["key"]],
            x,
        )
    return digest(inventory)
