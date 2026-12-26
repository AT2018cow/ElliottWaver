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


def test_explicit_auxiliary_prefix_changes_only_bound_replay(tmp_path):
    from pathlib import Path

    import pytest

    from elliottwaver.cli.multi_replay import frozen_row
    from elliottwaver.cli.watchlists import Lists, expand
    from elliottwaver.config import Settings
    from elliottwaver.data.demo import demo_bundle
    from elliottwaver.visualization.brief_formatter import read_brief_report

    symbol = "000688.SH"
    daily = demo_bundle(symbol)
    hourly = demo_bundle(symbol, timeframe="60m")
    cfg = Settings(
        analysis={"engine_profile": "classical_v1"},
        cache={"directory": tmp_path / "cache"},
        output={"directory": tmp_path / "reports"},
    )
    sel = expand([symbol], Lists(), cfg)

    def cell(*aux, cutoff=daily.as_of, opts=cfg):
        return frozen_row(symbol, daily, opts, cutoff, sel, parent="", auxiliary=aux).periods["1d"]

    a = cell()
    b = cell(hourly)
    assert a.state == b.state == "PUBLISHED"
    assert cell(hourly).state == cell().state == "REUSED"
    assert a.archive != b.archive
    orig = read_brief_report(Path(a.path))[0]
    changed = read_brief_report(Path(b.path))[0]
    assert hourly.snapshot_id in changed.leg_review.sources
    assert (
        orig.wave_evidence == changed.wave_evidence
        and orig.index_guidance == changed.index_guidance
    )
    assert orig.previous == changed.previous
    assert (
        cell(
            opts=cfg.model_copy(
                update={"output": cfg.output.model_copy(update={"formats": ("md",)})}
            )
        ).state
        == "REUSED"
    )
    with pytest.raises(ValueError, match="物理前缀"):
        cell(hourly, cutoff=hourly.bars[-1].end_at - timedelta(seconds=1))
    with pytest.raises(ValueError, match="物理前缀"):
        cell(demo_bundle("SPX", timeframe="60m"))
    (cfg.cache.directory / "snapshots" / hourly.snapshot_id).rename(tmp_path / "removed")
    assert cell().state == "REUSED" and cell(hourly).state == "PUBLISHED"
