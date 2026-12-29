"""Cache hits must be narrower than data compatibility and cannot issue reports."""

import json
from datetime import timedelta

import pytest

from elliottwaver import analysis_cache as cache
from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.util import digest


@pytest.fixture
def sample(tmp_path):
    source = demo_bundle("SPX")
    req = AnalysisRequest(symbol="SPX", as_of=source.bars[170].usable_at, mode="FROZEN_DATA_REPLAY")
    cfg = Settings(
        analysis={"engine_profile": "classical_v1", "scales": (1.4,)}, cache={"directory": tmp_path}
    )
    return req, source, cfg


def test_repeat_restamps_and_rechecks_business_facts(sample, monkeypatch, caplog):
    req, source, cfg = sample
    caplog.set_level("DEBUG", logger=cache.__name__)
    cold = build_brief(req, source, cfg, cache_scope="brief")

    def forbidden(*args, **kwargs):
        pytest.fail("cache did not answer daily search")

    original = AnalysisService.analyze_with_context

    def engine(self, req, *args, **kwargs):
        if req.timeframe == "1d":
            return forbidden()
        return original(self, req, *args, **kwargs)

    monkeypatch.setattr(AnalysisService, "analyze_with_context", engine)
    hit = build_brief(req, source, cfg, cache_scope="brief")
    assert hit.result.run_id != cold.result.run_id
    assert hit.result.result_digest == cold.result.result_digest
    assert hit.ranked_before_display == cold.ranked_before_display
    assert hit.brief.generated_at > cold.brief.generated_at
    assert hit.brief == cold.brief.model_copy(update={"generated_at": hit.brief.generated_at})
    if cold.alternate_result:
        assert hit.alternate_result.result_digest == cold.alternate_result.result_digest
        assert hit.alternate_result.run_id != cold.alternate_result.run_id


def test_new_receipt_revision_or_config_cannot_reuse_complete_proof(sample):
    req, src, cfg = sample
    tape = prepare_bundle(req, src)

    def key(r=req, b=tape, c=cfg, scope="brief", windows=True):
        return cache.Reuse.open(r, b, c, windows, scope).key

    original = key()
    bar = tape.bars[-1]
    for delta in (
        {"observed_at": bar.observed_at + timedelta(seconds=1)},
        {"high": bar.high + 1},
        {"source_revision": "changed"},
    ):
        revised = bar.model_copy(update=delta)
        for side in ("bars", "raw_bars"):
            assert (
                key(b=tape.model_copy(update={side: (*getattr(tape, side)[:-1], revised)}))
                != original
            )
    for delta in (
        {"start": bar.session_date},
        {"top_k": 1},
        {"mode": "LIVE"},
        {"as_of": req.as_of + timedelta(seconds=1)},
    ):
        assert key(r=req.model_copy(update=delta)) != original
    assert (
        key(
            c=cfg.model_copy(
                update={"search": cfg.search.model_copy(update={"max_expansions": 90})}
            )
        )
        != original
    )
    assert key(scope="recap") != original
    assert key(windows=False) != original


def test_corruption_and_swapped_identity(sample):
    r, b, c = sample
    first = build_brief(r, b, c, cache_scope="brief", include_weekly=False)

    def read():
        return cache.Reuse.open(r, first.prepared, c, True, "brief")

    reuse = read()
    assert reuse.hit is not None
    target = reuse.store.root / (reuse.key + ".fact")
    raw = target.read_bytes()
    target.write_bytes(raw[:-1])
    assert read().hit is None
    for field in ("key", "selected", "context"):
        values = json.loads(raw[32:])
        if field == "context":
            values[field]["result"]["latest_price"] += 1
        else:
            values[field] = 10
        reuse.store.write(reuse.key, json.dumps(values).encode())
        assert read().hit is None
    target.write_bytes(raw)
    assert read().hit is not None


def test_atomic_update_failure_and_eviction(tmp_path, monkeypatch):
    store = cache.Store(tmp_path)
    keys = [digest(i) for i in range(4)]
    monkeypatch.setattr(cache, "MAX_ENTRY", 10)
    monkeypatch.setattr(cache, "MAX_COUNT", 2)
    for key in keys:
        store.write(key, b"x")
    assert len(list(tmp_path.glob("*.fact"))) == 2
    store.write(keys[-1], b"x" * 11)
    assert store.read(keys[-1]) == b"x"
    monkeypatch.setattr(cache, "MAX_TOTAL", 70)
    store.write(keys[-1], b"123456789")
    assert len(list(tmp_path.glob("*.fact"))) == 1
    with pytest.raises(OSError):
        with monkeypatch.context() as m:

            def fail(*args):
                raise OSError("full")

            m.setattr(cache.os, "replace", fail)
            store.write(keys[-1], b"changed")
    assert not list(tmp_path.glob("*.tmp"))
    assert store.read(keys[-1]) == b"123456789"


def test_writer_lock_and_no_access_do_not_block_publication(sample, monkeypatch):
    fcntl = pytest.importorskip("fcntl")
    r, b, c = sample
    directory = cache.directory(c)
    directory.mkdir()
    with (directory / ".lock").open("wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        first = build_brief(r, b, c, cache_scope="brief", include_weekly=False)
        assert not list(directory.glob("*.fact"))

    def denied(*args):
        raise PermissionError

    with monkeypatch.context() as m:
        m.setattr(cache.Store, "write", denied)
        second = build_brief(r, b, c, cache_scope="brief", include_weekly=False)
    assert first.brief.brief_digest == second.brief.brief_digest
    assert not list(directory.glob("*.fact"))


def test_cross_process_roundtrip_and_eviction(sample, tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    r, b, c = sample
    first = build_brief(r, b, c, cache_scope="brief", include_weekly=False)
    (tmp_path / "bundle.json").write_text(b.model_dump_json())
    (tmp_path / "req.json").write_text(r.model_dump_json())
    worker = """
from pathlib import Path
from elliottwaver.config import Settings
from elliottwaver.analysis_cache import Reuse
from elliottwaver.service import prepare_bundle
from elliottwaver.schemas.market import AnalysisRequest,MarketDataBundle
r=AnalysisRequest.model_validate_json(Path('req.json').read_bytes())
b=MarketDataBundle.model_validate_json(Path('bundle.json').read_bytes())
cfg=Settings(analysis={"engine_profile":"classical_v1","scales":(1.4,)},cache={"directory":Path.cwd()})
reuse=Reuse.open(r,prepare_bundle(r,b),cfg,True,'brief')
print(reuse.hit.context.result.result_digest if reuse.hit else 'cold')
"""

    def check():
        return subprocess.check_output(
            [sys.executable, "-c", worker],
            cwd=tmp_path,
            text=True,
            env={**os.environ, "PYTHONPATH": str(Path(cache.__file__).parents[1])},
        ).strip()

    assert check() == first.result.result_digest
    for p in cache.directory(c).glob("*.fact"):
        p.unlink()
    assert check() == "cold"


def test_intraday_repeat_needs_same_background_and_rebuilds_its_voice(sample, monkeypatch):
    from elliottwaver import brief

    _, _, cfg = sample
    src = demo_bundle("SPX", timeframe="15m")
    req = AnalysisRequest(symbol="SPX", timeframe="15m", as_of=src.as_of, mode="FROZEN_DATA_REPLAY")
    first = build_brief(req, src, cfg, cache_scope="recap")
    background = first.background_prepared
    assert background is not None
    changed = background.model_copy(update={"as_of": background.as_of + timedelta(seconds=1)})
    assert not cache.Reuse.open(req, first.prepared, cfg, True, "recap", changed).hit
    assert not cache.Reuse.open(req, first.prepared, cfg, True, "brief", background).hit
    with monkeypatch.context() as m:

        def unexpected(*a, **kw):
            pytest.fail("a closed alignment should have been reused")

        m.setattr(brief, "link_intraday_timeframes", unexpected)
        again = build_brief(req, src, cfg, cache_scope="recap")
    assert first.brief.brief_digest == again.brief.brief_digest
    assert first.ranked_before_display == again.ranked_before_display
    assert first.result.run_id != again.result.run_id


def test_forced_refresh_never_consumes_closed_search(sample, tmp_path, monkeypatch):
    from elliottwaver.cli import main

    req, src, cfg = sample
    cfg = cfg.model_copy(
        update={"output": cfg.output.model_copy(update={"directory": tmp_path / "reports"})}
    )
    monkeypatch.chdir(tmp_path)

    def forbidden(*a, **kw):
        pytest.fail("forced refresh used the cache")

    monkeypatch.setattr(cache.Reuse, "open", forbidden)
    run, _ = main._run_brief_core(
        "SPX",
        snapshot=src.snapshot_id,
        snapshot_bundle=src,
        as_of=req.as_of.isoformat(),
        offline=True,
        refresh=True,
        settings=cfg,
        timeframe="1d",
    )
    assert run.brief.mode == "FROZEN_DATA_REPLAY"
