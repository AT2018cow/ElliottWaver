"""Redirect only disposable facts across benchmark processes. Do not share history."""

import logging
import os
import runpy
from pathlib import Path

if __name__ == "__main__":
    from elliottwaver import analysis_cache

    log = logging.getLogger(analysis_cache.__name__)
    log.setLevel(logging.DEBUG)
    log.addHandler(logging.StreamHandler())
    if root := os.environ.get("ELLIOTTWAVER_PERF_FACT_ROOT"):
        analysis_cache.directory = lambda settings: Path(root) / "closed"
    runpy.run_module("_performance_worker", run_name="__main__")
