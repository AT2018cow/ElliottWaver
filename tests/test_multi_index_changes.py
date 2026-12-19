from datetime import UTC, datetime, timedelta

from elliottwaver.multi_index import compare_period
from elliottwaver.schemas.multi_index import Close, PeriodResult


def test_revision_and_scope_precede_count():
    end = datetime(2026, 1, 16, tzinfo=UTC)
    c = Close(day=end.date(), end=end, known=end, value=15, fingerprint="old")
    old = PeriodResult(
        timeframe="1d",
        state="PUBLISHED",
        archive="one",
        quality="CHECKED",
        end=end,
        as_of=end,
        evidence=end,
        closes=[c],
    )
    assert compare_period(old, None) == ["首次记录"]
    assert compare_period(old, old) == ["沿用同一根行情"]
    current = old.model_copy(
        update={"closes": [c.model_copy(update={"fingerprint": "new"})], "archive": "two"}
    )
    assert compare_period(current, old)[0] == "重叠行情修订 1 栏"
    assert "不可比" in compare_period(current.model_copy(update={"feed": "other"}), old)[0]
    assert "政策" in compare_period(current.model_copy(update={"policy": "other"}), old)[0]
    assert (
        "时间"
        in compare_period(current.model_copy(update={"end": end - timedelta(days=1)}), old)[0]
    )


def test_frozen_reuse_skips_analysis_and_refresh_invalidates(tmp_path, monkeypatch):
    from elliottwaver.cli import main
    from elliottwaver.cli.multi_replay import replay
    from elliottwaver.cli.watchlists import Lists, expand
    from elliottwaver.config import Settings
    from elliottwaver.data.demo import demo_bundle

    sources = {k: demo_bundle(k) for k in ("SPX", "NDX")}
    cfg = Settings(
        analysis={"engine_profile": "classical_v1"},
        cache={"directory": tmp_path / "cache"},
        output={"directory": tmp_path / "reports"},
    )
    sel = expand(list(sources), Lists(), cfg)
    actual = main._run_brief_core
    calls = []

    def run(symbol, **kwargs):
        calls.append(symbol)
        return actual(symbol, **kwargs)

    monkeypatch.setattr(main, "_run_brief_core", run)
    cutoff = sources["SPX"].as_of
    cold = replay(sel, sources, cfg, cutoff)
    warm = replay(sel, sources, cfg, cutoff)
    assert calls == ["SPX", "NDX"]
    assert [r.periods["1d"].archive for r in cold.rows] == [
        r.periods["1d"].archive for r in warm.rows
    ]
    assert all(r.periods["1d"].state == "REUSED" for r in warm.rows)
    a = sources["SPX"]
    bars = list(a.bars)
    bars[-4] = bars[-4].model_copy(update={"source_revision": "revised"})
    sources["SPX"] = a.model_copy(update={"raw_bars": tuple(bars)})
    replay(sel, sources, cfg, cutoff)
    assert calls == ["SPX", "NDX", "SPX"]
    replay(sel, sources, cfg, cutoff, refresh=True)
    assert calls[-2:] == ["SPX", "NDX"]


def test_visible_membership_change_and_other_lineage():
    import pytest

    from elliottwaver.cli.multi_index import Period, Task, assemble, project
    from elliottwaver.cli.watchlists import Lists, expand
    from elliottwaver.config import Settings

    stamp = datetime(2025, 1, 2, tzinfo=UTC)

    def build(symbols, last=None):
        book = Lists(default=symbols, names={s: s for s in symbols})
        selection = expand([], book, Settings())
        rows = [
            project(Task(s, stamp, periods={"1d": Period("FAILED", 1, "资料待核")}), selection)
            for s in symbols
        ]
        return assemble(selection, rows, stamp, "LIVE", "policy", last)

    old = build(["SPX", "NDX"])
    new = build(["SPX", "DJI"], old)
    assert new.removed == ["NDX"] and new.added == ["DJI"]
    assert new.rows[0].periods["1d"].changes == ["上次未取得 · 资料待核"]
    assert new.rows[1].periods["1d"].changes == ["首次记录"]
    with pytest.raises(ValueError):
        build(["SPX"], old.model_copy(update={"mode": "FROZEN_DATA_REPLAY"}))
