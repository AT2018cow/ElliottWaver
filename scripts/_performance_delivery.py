"""Validate outside the source checkout and retain the local output evidence."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from _performance_check import require
from verify_analysis_performance import ROOT, read, save, sha, tree, verify_environment


def run(folder, cmd, env, log, limit=480):
    with log.open("w") as stream:
        subprocess.run(
            ["timeout", "-k", "5s", str(limit) + "s", "prlimit", "--as=2684354560", "--", *cmd],
            cwd=folder,
            env=env,
            check=True,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )


def wheel(out, result, env):
    with tempfile.TemporaryDirectory(prefix="wave-performance-") as tmp:
        base = Path(tmp)
        src = base / "build"
        src.mkdir()
        for name in ("pyproject.toml", "README.md", "LICENSE"):
            shutil.copyfile(ROOT / name, src / name)
        shutil.copytree(
            ROOT / "src/elliottwaver",
            src / "src/elliottwaver",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copytree(
            ROOT / "scripts", base / "scripts", ignore=shutil.ignore_patterns("__pycache__")
        )
        pip = [sys.executable, "-m", "pip", "--disable-pip-version-check"]
        run(
            src,
            [
                *pip,
                "wheel",
                "--no-index",
                "--no-deps",
                "--no-build-isolation",
                "--wheel-dir",
                result,
                ".",
            ],
            env,
            result / "build.log",
        )
        (package,) = result.glob("*.whl")
        run(base, [sys.executable, "-m", "venv", "--without-pip", "env"], env, result / "venv.log")
        python = base / "env/bin/python"
        run(
            base,
            [*pip, "--python", python, "install", "--no-index", "--no-deps", package],
            env,
            result / "install.log",
        )
        (site,) = list((base / "env/lib").glob("python*/site-packages"))
        old = next(
            p
            for p in sys.path
            if p.endswith("site-packages") and Path(p).is_relative_to(ROOT / ".venv")
        )
        (site / "local-dependencies.pth").write_text(old + "\n")
        env = {**env, "PYTHONPATH": os.pathsep.join([str(base), str(base / "scripts")])}
        run(base, [base / "env/bin/elliottwaver", "--help"], env, result / "help.log")
        metrics = {}
        for mode in ["cold", "warm", "clear", "pair"]:
            folder = base / ("pair" if mode == "pair" else "single")
            folder.mkdir(exist_ok=True)
            if mode == "clear":
                shutil.rmtree(folder / "cache/analysis-facts-v1")
            log = result / (mode + ".log")
            run(folder, [python, "-m", "_performance_installed", out, mode], env, log)
            require(("hit=True" in log.read_text()) == (mode == "warm"), mode, "wheel hit")
            shutil.copyfile(folder / (mode + ".json"), result / (mode + ".json"))
            metrics[mode] = read(result / (mode + ".json"))["costs"]["elapsed"]
        return dict(verified=True, wheel=sha(package), elapsed=metrics)


def interactive(out, result, env):
    metrics = {}
    order = [("reference", out / "reference"), ("candidate", ROOT)]
    if result.parent.name == "interactive2":
        order.reverse()
    for role, source in order:
        folder = result / role
        folder.mkdir()
        path = os.pathsep.join(map(str, (source / "src", source, ROOT / "scripts")))
        run(
            folder,
            [sys.executable, "-m", "_performance_terminal", out],
            {**env, "PYTHONPATH": path},
            folder / "run.log",
        )
        metrics[role] = read(folder / "times.json")
    return metrics


class Links(HTMLParser):
    def __init__(self, folder):
        super().__init__()
        self.folder = folder
        self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag == "a" and (href := dict(attrs).get("href")):
            url = urlsplit(href)
            if url.path:
                dest = (self.folder / unquote(url.path)).resolve()
                require(
                    not url.scheme
                    and not url.netloc
                    and not Path(url.path).is_absolute()
                    and dest.is_file(),
                    href,
                )
                self.count += 1


def browser(out, result, env):
    sys.path.append(str(ROOT))
    from _wave_pages import browser as check

    folder = out / "cells/candidate/S4-pair"
    base = folder / read(folder / "complete.json")["attempt"]
    reports = base / "reports"
    # Detached copy only. No generated files inside the sealed cells.
    shutil.copytree(reports, result / "reports")
    page = result / "reports/index.html"
    links = Links(page.parent)
    links.feed(page.read_text())
    require(links.count > 0, "no portable links")
    members = read(base / "result.json")["facts"]["members"]
    save(result / "pages.json", {"reports/index": {"members": members, "fixture": False}})
    check(result)
    pdf = result / "reports/index.pdf"
    require(pdf.read_bytes().startswith(b"%PDF-") and pdf.stat().st_size > 10000, "print artifact")
    return dict(
        widths=[r["width"] for r in read(result / "browser.json")["results"]],
        links=links.count,
        pdf=sha(pdf),
    )


if __name__ == "__main__":
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "task", choices=("wheel", "browser", "interactive", "interactive2", "interactive3")
    )
    args = parser.parse_args()
    out = args.out.resolve()
    require(
        out.is_relative_to(ROOT / "reports/audit-evidence/analysis-performance"),
        "isolated destination",
    )
    verify_environment(out)
    folder = out / "delivery" / args.task
    folder.mkdir(parents=True, exist_ok=True)
    with (out / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = folder / "result"
        if (folder / "complete.json").exists():
            raise ValueError("already installed")
        if result.exists():
            result.rename(folder / f"failed-{len(list(folder.glob('failed-*'))) + 1}")
        result.mkdir()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("ELLIOTTWAVER_", "PYTHONPATH", "PIP_"))
        }
        env.update(PYTHONDONTWRITEBYTECODE="1", PIP_NO_INDEX="1")
        code = tree(ROOT / "src")
        action = interactive if args.task.startswith("interactive") else globals()[args.task]
        metrics = action(out, result, env)
        require(code == tree(ROOT / "src"), "changed product")
        save(folder / "complete.json", dict(metrics=metrics, code=code, files=tree(result)))
        print(metrics, flush=True)
