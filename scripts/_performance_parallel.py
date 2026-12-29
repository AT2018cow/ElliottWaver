"""Two pure daily searches on an already recorded tape, never live dispatch."""

import json
import resource
import runpy
import subprocess
import sys
import time
from pathlib import Path


def memory_bound():
    line = next(
        line
        for line in Path("/proc/self/cgroup").read_text().splitlines()
        if line.startswith("0::")
    )
    root = Path("/sys/fs/cgroup") / line[3:].lstrip("/")
    maximum = (root / "memory.max").read_text().strip()
    if (
        maximum == "max"
        or int(maximum) > 3 * 1024**3
        or int((root / "memory.swap.max").read_text()) != 0
    ):
        raise RuntimeError("isolated scope required")
    return root


def search():
    # Read a sealed request supplied by the parent and emit pure facts only.
    from elliottwaver import analysis_cache
    from elliottwaver.brief import _advanced_windows
    from elliottwaver.config import Settings
    from elliottwaver.engine.matcher import SearchBudget
    from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
    from elliottwaver.service import AnalysisService, prepare_bundle

    memory_bound()
    cfg = Settings.model_validate_json(Path("settings.json").read_bytes())
    req = AnalysisRequest.model_validate_json(Path("request.json").read_bytes())
    src = MarketDataBundle.model_validate_json(Path("source.json").read_bytes())
    analysis_cache.directory = lambda _: Path.cwd() / "scratch"
    prepared = prepare_bundle(req, src)
    engine = AnalysisService(cfg)
    store = analysis_cache.Reuse.open(req, prepared, cfg, True, "brief")
    budget = SearchBudget(cfg.search.max_expansions, live_evidence=True)
    ctx = engine.analyze_with_context(req, prepared, shared_budget=budget)
    if len(set(ctx.result.diagnostics.anchors)) < 2:
        return
    trace = []
    summary, other, _ = _advanced_windows(req, prepared, ctx, engine, budget, trace)
    store.save(ctx, summary, trace, other)
    print(store.key, flush=True)


def join(job, timeout):
    try:
        return job.wait(timeout=timeout) == 0
    except subprocess.TimeoutExpired:
        job.kill()
        job.wait()
        return False


def precompute(selection, settings, cutoff, tape):
    from elliottwaver import analysis_cache
    from elliottwaver.cli import main
    from elliottwaver.schemas.market import AnalysisRequest
    from elliottwaver.service import AnalysisService

    if len(selection.origins) != 2:
        raise ValueError("only the registered pair")
    group = memory_bound()
    starts = time.perf_counter()
    jobs = []
    results = {}
    try:
        for symbol in selection.origins:
            src, at = tape[symbol, "1d"]
            cfg = main.with_index_feed_defaults(settings, src.instrument)
            cfg = main._effective_daily_rules(cfg, src.instrument)
            req = AnalysisRequest(symbol=symbol, as_of=cutoff, timeframe="1d")
            req = AnalysisService(cfg).with_receipt_cutoff(req, at, bundle=src)
            folder = Path.cwd() / "pure" / symbol
            folder.mkdir(parents=True)
            for key, obj in [("source", src), ("request", req), ("settings", cfg)]:
                (folder / (key + ".json")).write_text(obj.model_dump_json())
            with (folder / "key").open("w") as stream:
                job = subprocess.Popen(
                    [sys.executable, "-m", "_performance_parallel", "search"],
                    cwd=folder,
                    stdout=stream,
                )
            jobs.append((symbol, job, folder))
        # Keep dispatch and installation in registration order. Missing or
        # corrupt child output always goes to the parent's ordinary cold path.
        for symbol, job, folder in jobs:
            if not join(job, max(0, 180 + starts - time.perf_counter())):
                results[symbol] = "cold"
                continue
            key = (folder / "key").read_text().strip()
            try:
                if len(key) != 64 or not all(c in "0123456789abcdef" for c in key):
                    raise ValueError("missing fact")
                data = analysis_cache.Store(folder / "scratch").read(key)
                analysis_cache.Store(analysis_cache.directory(settings)).write(key, data)
                results[symbol] = key
            except (OSError, ValueError):
                results[symbol] = "cold"
    finally:
        for _, job, _ in jobs:
            if job.poll() is None:
                job.kill()
            job.wait()
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    Path("dispatch.json").write_text(
        json.dumps(
            dict(
                results=results,
                seconds=time.perf_counter() - starts,
                child_cpu=usage.ru_utime + usage.ru_stime,
                child_maxrss=usage.ru_maxrss,
                scope_peak=int((group / "memory.peak").read_text()),
            )
        )
    )


def run():
    import _performance_live as simulated

    from elliottwaver.cli import multi_index

    original = simulated.provider_tape
    schedule = multi_index.schedule

    def recorded(*args):
        batch, tape = original(*args)

        def both(selection, settings, cutoff, **kw):
            if cutoff != batch.cutoff:
                raise ValueError("unexpected clock")
            precompute(selection, settings, cutoff, tape)
            yield from schedule(selection, settings, cutoff, **kw)

        multi_index.schedule = both
        return batch, tape

    simulated.provider_tape = recorded
    runpy.run_module("_performance_cached", run_name="__main__")


if __name__ == "__main__":
    if sys.argv[1] == "search":
        search()
    else:
        run()
