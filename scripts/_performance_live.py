"""Simulated business clocks with a local, verified provider tape. No network access."""

import json
import resource
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter, process_time
from unittest.mock import patch
from uuid import UUID

from typer.testing import CliRunner

from elliottwaver.cli import main
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.multi_archive import Archive
from elliottwaver.util import digest
from elliottwaver.visualization.brief_formatter import read_brief_report, read_issuance


def provider_tape(inputs, stamp):
    root = inputs / "reports"
    archive = Archive(root)
    (key,) = [k for k in archive.entries() if k.startswith(stamp)]
    batch = archive.load(key)
    data = {}
    for row in batch.rows:
        for tf in ("1d", "15m"):
            period = row.periods[tf]
            if period.state != "PUBLISHED":
                continue
            path = root / row.symbol / "archive/brief" / Path(period.path).name
            b, _ = read_brief_report(path, expected_digest=period.archive)
            if read_issuance(path, b) != period.issued:
                raise ValueError("source receipt mismatch")
            source = SnapshotStore.read_archive(
                inputs / "live/snapshots" / b.source_snapshot_id, b.source_snapshot_id
            )
            data[(row.symbol, tf)] = (source, period.evidence)
    return batch, data


def daily_variant(source, variant):
    """Synthetic correction on a known unadjusted, aligned index snapshot."""
    if variant != "revision":
        return source
    if source.bars != source.raw_bars or source.provenance.adjustment != "none":
        raise ValueError("need unadjusted tape")
    rows = list(source.bars)
    rows[-10] = rows[-10].model_copy(
        update={"high": rows[-10].high + 1, "source_revision": digest(["test", rows[-10].bar_id])}
    )
    return source.model_copy(update={"bars": tuple(rows), "raw_bars": tuple(rows)})


def measure(inputs, case, dest, spec):
    # The simulated CLI runs in a blank working directory. Make paths relative
    # there, and never read a watchlist, model registry or .env from the checkout.
    if Path.cwd() != dest:
        raise RuntimeError("simulation needs isolated working directory")
    batch, tape = provider_tape(inputs, spec["simulate"])
    clock = batch.cutoff
    calls = []
    ready = []
    timing = {}
    seq = iter(UUID(digest([batch.run_id, i])[:32]) for i in range(512))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    def fetch(req, settings, **kwargs):
        nonlocal clock
        key = (req.symbol, req.timeframe)
        source, received = tape[key]
        if req.as_of != batch.cutoff:
            raise ValueError("batch decision cutoff")
        calls.append(key)
        clock = received
        return source

    def core(*a, **kw):
        before = perf_counter()
        run, path = original(*a, **kw)
        elapsed = perf_counter() - start
        b = run.brief
        observed = read_issuance(path, b)
        if not observed:
            raise ValueError("missing issuance")
        ready.append(
            dict(
                symbol=b.symbol,
                tf=b.timeframe,
                archive=b.brief_digest,
                signal=b.last_bar_id,
                source=b.source_snapshot_id,
                receipt=observed.isoformat(),
                pool=digest(run.ranked_before_display),
                proof=digest(run.assessments),
                path=str(path.resolve().relative_to(dest)),
            )
        )
        timing[b.symbol + ":" + b.timeframe] = dict(
            seconds=elapsed - (before - start), ready=elapsed
        )
        return run, path

    original = main._run_brief_core
    runner = CliRunner()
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
        stack.enter_context(patch.object(main, "fetch_bundle", fetch))
        stack.enter_context(patch.object(main, "_run_brief_core", core))
        start = perf_counter()
        cpu = process_time()
        if "variant" in spec:
            symbol = spec["symbol"]
            variant = spec["variant"]
            opts = {}
            src, at = tape[symbol, "1d"]
            if variant == "receipt":
                _, previous = provider_tape(inputs, "6f9576d0")
                old, _ = previous[symbol, "1d"]
                if [b.bar_id for b in old.bars] != [b.bar_id for b in src.bars]:
                    raise ValueError("different geometry")
                earlier = tuple(
                    b.model_copy(update={"observed_at": o.observed_at})
                    for b, o in zip(src.bars, old.bars, strict=True)
                )
                tape[symbol, "1d"] = (
                    src.model_copy(update={"bars": earlier, "raw_bars": earlier}),
                    at,
                )
            from scripts.verify_multi_index import isolated

            cfg = isolated(dest)
            core(symbol, timeframe="1d", market_cutoff=batch.cutoff, settings=cfg)
            first = ready[-1]
            if variant == "top":
                opts["top_k"] = 1
            if variant == "start":
                opts["start"] = src.bars[-200].session_date.isoformat()
            if variant == "cutoff":
                batch = batch.model_copy(update={"cutoff": batch.cutoff + timedelta(seconds=1)})
                src = src.model_copy(update={"as_of": batch.cutoff})
            tape[symbol, "1d"] = (daily_variant(src, variant), at)
            start = perf_counter()
            cpu = process_time()
            core(symbol, timeframe="1d", market_cutoff=batch.cutoff, settings=cfg, **opts)
            if variant == "repeat" and first != ready[-1]:
                raise ValueError("duplicate issuance")
            if variant == "revision" and first["source"] == ready[-1]["source"]:
                raise ValueError("correction ignored")
            members = [symbol]
            code = 0
            board = None
        else:
            members = batch.members
            cli = runner.invoke(main.app, [*members, "--json"])
            (dest / "console.txt").write_text(cli.output)
            if cli.exit_code:
                raise ValueError(
                    ("unexpected CLI failure", cli.exit_code, cli.output[-500:])
                ) from cli.exception
            code = cli.exit_code
            board = json.loads(cli.stdout)["run_id"]
        costs = dict(
            elapsed=perf_counter() - start,
            cpu=process_time() - cpu,
            phases=timing,
            rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        )
    facts = dict(rows=ready, members=members, calls=calls, code=code, board=board)
    if board:
        published = Archive(dest / "reports").load(board)
        if published.members != members or len(ready) != 2 * len(members):
            raise ValueError("partial board")
        facts["board_digest"] = digest(published.model_dump_json().replace(str(dest), "<sandbox>"))
    return dict(case=case, costs=costs, facts=facts)
