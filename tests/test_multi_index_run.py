from datetime import UTC, datetime
from types import SimpleNamespace

from elliottwaver.cli import main
from elliottwaver.cli.multi_index import schedule
from elliottwaver.cli.watchlists import Lists, expand
from elliottwaver.config import Settings
from elliottwaver.errors import SourceError


def test_independent_markets_and_failures(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = Settings()
    cutoff = datetime(2025, 1, 31, 16, tzinfo=UTC)
    calls = []

    def run(symbol, *, timeframe, market_cutoff, refresh, **kwargs):
        assert market_cutoff == cutoff and refresh
        calls.append((symbol, timeframe))
        if symbol == "000001.SH" and timeframe == "15m":
            assert kwargs["recap"]
            raise SourceError("fixture")
        if (symbol, timeframe) == ("SPX", "15m"):
            raise TimeoutError("secret")
        if (symbol, timeframe) == ("NDX", "1d"):
            raise SourceError("secret")
        return SimpleNamespace(brief=SimpleNamespace(status="OK")), tmp_path

    monkeypatch.setattr(main, "_run_brief_core", run)
    selection = expand(["SPX", "沪指", "SPX", "NDX", "@bad"], Lists(), settings)
    us, cn, ndx, invalid = schedule(selection, settings, cutoff, refresh=True)
    assert calls == [
        ("SPX", "1d"),
        ("SPX", "15m"),
        ("000001.SH", "1d"),
        ("000001.SH", "15m"),
        ("NDX", "1d"),
        ("NDX", "15m"),
    ]
    assert us.periods["1d"].code == 0 and us.periods["15m"].reason == "TimeoutError"
    assert ndx.periods["15m"].code == 0 and ndx.periods["1d"].state == "FAILED"
    assert cn.periods["15m"].state == "FAILED"
    assert invalid.periods["1d"].state == "INVALID"


def test_normal_automatic_group_history_and_show(tmp_path, monkeypatch):
    import json
    from datetime import timedelta
    from pathlib import Path

    from typer.testing import CliRunner

    from elliottwaver import brief
    from elliottwaver.data.demo import demo_bundle
    from elliottwaver.multi_archive import Archive
    from elliottwaver.visualization import brief_formatter

    monkeypatch.chdir(tmp_path)
    source = demo_bundle("SPX")
    now = source.as_of + timedelta(minutes=1)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    calls = []

    def fetch(request, settings, **kwargs):
        calls.append((request.symbol, request.as_of, kwargs["refresh"]))
        if request.symbol != "SPX":
            raise SourceError("do-not-log")
        bars = tuple(b.model_copy(update={"observed_at": b.usable_at}) for b in source.bars)
        return source.model_copy(update={"bars": bars, "raw_bars": bars, "as_of": now})

    monkeypatch.setattr(main, "fetch_bundle", fetch)
    monkeypatch.setattr(main, "datetime", Clock)
    monkeypatch.setattr(brief, "datetime", Clock)
    monkeypatch.setattr(
        main, "publish_brief", lambda *args: brief_formatter.publish_brief(*args, clock=lambda: now)
    )
    runner = CliRunner()
    assert runner.invoke(main.app, ["add", "SPX", "NDX"]).exit_code == 0
    first = runner.invoke(main.app, [])
    assert first.exit_code == 1, first.output
    assert "do-not-log" not in first.output
    archive = Archive(Path("reports"))
    saved = archive.latest("default", "LIVE")
    assert saved.members == ["SPX", "NDX"]
    one = saved.rows[0].periods["1d"]
    assert one.archive and one.issued == now
    assert runner.invoke(main.app, ["SPX"]).exit_code == 0
    temp = runner.invoke(main.app, ["NDX", "SPX", "SPX", "--json", "--refresh"])
    assert json.loads(temp.stdout)["members"] == ["NDX", "SPX"]
    assert calls[-4:] == [("NDX", now, True)] * 2 + [("SPX", now, True)] * 2
    assert archive.latest("default", "LIVE") == saved
    n = len(calls)
    result = runner.invoke(main.app, ["show", "--json"])
    assert json.loads(result.stdout)["run_id"] == saved.run_id
    assert len(calls) == n
