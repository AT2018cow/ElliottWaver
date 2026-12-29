"""Measure interactive feedback on the same four archived responses as S4."""

import json
import socket
import sys
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from uuid import UUID

from _performance_live import provider_tape
from typer.testing import CliRunner

from elliottwaver.cli import main
from elliottwaver.multi_archive import Archive
from elliottwaver.util import digest
from elliottwaver.visualization.brief_formatter import read_brief_report
from elliottwaver.visualization.multi_index import text_report


def interactive(out):
    folder = out / "cells/reference/S4-pair"
    spec = json.loads((out / "oracle/grid.json").read_text())["cases"]["S4-pair"]
    ref = json.loads(
        (
            folder / json.loads((folder / "complete.json").read_text())["attempt"] / "result.json"
        ).read_text()
    )["facts"]
    batch, tape = provider_tape(out / "inputs", spec["simulate"])
    clock = batch.cutoff
    seq = iter(UUID(digest([batch.run_id, i])[:32]) for i in range(512))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    def fetch(req, settings, **kw):
        nonlocal clock
        source, clock = tape[req.symbol, req.timeframe]
        return source

    def denied(*args, **kwargs):
        raise OSError("offline")

    moments = []
    original = main.typer.echo

    def measured(message=None, *args, **kw):
        original(message, *args, **kw)
        moments.append([perf_counter() - start, str(message)[:120]])

    with ExitStack() as stack:
        for mod in (
            "cli.main",
            "brief",
            "service",
            "multi_archive",
            "cli.multi_index",
            "visualization.brief_formatter",
        ):
            stack.enter_context(patch(f"elliottwaver.{mod}.datetime", Clock))
        for mod in ("cli.multi_index", "service"):
            stack.enter_context(patch(f"elliottwaver.{mod}.uuid4", lambda: next(seq)))
        stack.enter_context(patch.object(socket.socket, "connect", denied))
        stack.enter_context(patch.object(main, "fetch_bundle", fetch))
        stack.enter_context(patch.object(main.typer, "echo", measured))
        # CLI runner mirrors output into local buffers. Give the two output
        # streams terminal capabilities only for this interactive simulation.
        from typer.testing import _NamedTextIOWrapper

        stack.enter_context(patch.object(_NamedTextIOWrapper, "isatty", lambda self: True))
        start = perf_counter()
        result = CliRunner().invoke(
            main.app, list(batch.members), env={"COLUMNS": "48", "NO_COLOR": "1"}
        )
        elapsed = perf_counter() - start
    if result.exit_code:
        raise ValueError(result.output[-500:]) from result.exception
    board = Archive(Path("reports")).load(ref["board"])
    if digest(board.model_dump_json().replace(str(Path.cwd()), "<sandbox>")) != ref["board_digest"]:
        raise ValueError("terminal changed the batch")
    if text_report(board).strip() not in result.stdout:
        raise ValueError("missing self-contained output")
    for row in ref["rows"]:
        read_brief_report(Path(row["path"]), expected_digest=row["archive"])
    ready = [t for t, s in moments if "已发行" in s]
    if ready and len(ready) != 4:
        raise ValueError(("incomplete progress", moments))
    board_at = next(t for t, s in moments if s.startswith(board.title))
    times = dict(
        first=ready[0] if ready else board_at, board=board_at, total=elapsed, events=moments
    )
    Path("times.json").write_text(json.dumps(times, ensure_ascii=False))
    Path("console.txt").write_text(result.output)
    print(times["first"], board_at, elapsed)


if __name__ == "__main__":
    interactive(Path(sys.argv[1]))
