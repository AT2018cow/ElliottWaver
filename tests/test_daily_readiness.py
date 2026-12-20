import sqlite3
from contextlib import ExitStack, closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from elliottwaver import brief as brief_module
from elliottwaver.cli import main as cli
from elliottwaver.config import DataConfig
from elliottwaver.data import sina_provider
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.daily_readiness import (
    DailyBarUnavailable,
    DailyReadiness,
    DailySourceFailed,
    waiting_for_cn_index_daily,
)
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.router import route_symbol
from elliottwaver.data.sina_provider import SinaProvider, SinaTransportError
from elliottwaver.errors import SourceError
from elliottwaver.history import HistoryStore
from elliottwaver.visualization import brief_formatter

SYMBOL = "000688.SH"
ZONE = ZoneInfo("Asia/Shanghai")
FRIDAY = date(2024, 4, 12)
MONDAY = date(2024, 4, 15)


def _clock(value):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return value().astimezone(tz)

    return Clock


def _payload(days):
    return {
        "raw": [
            {
                "date": day,
                "open": 200 + i * 0.3,
                "high": 201 + i * 0.3,
                "low": 199 + i * 0.3,
                "close": 200.5 + i * 0.3,
                "volume": 1000,
            }
            for i, day in enumerate(days)
        ],
        "name": "fixture",
        "version": "fixture",
    }


def test_waiting_is_driven_by_exchange_day_and_is_not_a_source_eta(monkeypatch):
    moment = datetime(2024, 4, 15, 15, 19, tzinfo=ZONE)
    receipt = moment + timedelta(seconds=3)
    monkeypatch.setattr(sina_provider, "datetime", _clock(lambda: receipt))
    provider = SinaProvider(DataConfig(), fetcher=lambda *_a, **_k: _payload((FRIDAY,)))
    index = route_symbol(SYMBOL)
    source = provider.fetch(index, FRIDAY, MONDAY, moment)
    pending = waiting_for_cn_index_daily(source, 20)
    assert pending is not None
    assert pending.status == "WAITING_WINDOW"
    assert pending.latest_session == FRIDAY and pending.expected_session == MONDAY
    assert pending.observed_at == receipt
    assert pending.eligible_at == datetime(2024, 4, 15, 15, 20, tzinfo=ZONE)
    assert "行情源更新时间未知" in pending.message()

    on_sunday = provider.fetch(index, FRIDAY, MONDAY, moment - timedelta(days=1))
    assert waiting_for_cn_index_daily(on_sunday, 20) is None

    with pytest.raises(DailyBarUnavailable) as error:
        provider.fetch(index, FRIDAY, MONDAY, pending.eligible_at)
    missing = error.value.readiness
    assert missing.status == "MISSING_SESSION" and missing.latest_session == FRIDAY
    assert missing.expected_session == MONDAY and missing.observed_at == receipt
    assert "已到核查时点" in str(error.value)


@pytest.mark.parametrize("failure,retryable", [(SourceError, False), (SinaTransportError, True)])
def test_source_failure_does_not_fabricate_a_receipt(failure, retryable):
    def failed(*_args, **_kwargs):
        raise failure("offline fixture")

    provider = SinaProvider(DataConfig(), fetcher=failed)
    with pytest.raises(DailySourceFailed) as error:
        provider.fetch(
            route_symbol(SYMBOL), FRIDAY, MONDAY, datetime(2024, 4, 15, 15, 30, tzinfo=ZONE)
        )
    assert error.value.exit_code == 4 and error.value.retryable == retryable
    assert error.value.readiness.expected_session == MONDAY
    assert error.value.readiness.latest_session is None
    assert error.value.readiness.observed_at is None
    assert "实际见到 未知 · 接收 未知" in str(error.value)


def test_symbol_only_links_verified_prior_report_without_reissuing_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("config.yaml").write_text("output:\n  formats: [md]\n")
    now = datetime(2024, 4, 12, 15, 31, tzinfo=ZONE)
    clock = _clock(lambda: now)
    for owner in (cli, brief_module, sina_provider):
        monkeypatch.setattr(owner, "datetime", clock)

    def publish(*args):
        with closing(sqlite3.connect(".cache/elliottwaver/history.sqlite3", timeout=0)) as writer:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                writer.execute("BEGIN IMMEDIATE")
        return brief_formatter.publish_brief(*args, clock=lambda: now.astimezone(UTC))

    monkeypatch.setattr(cli, "publish_brief", publish)
    start = date(2023, 7, 1)
    index = route_symbol(SYMBOL)
    days = tuple(day for day in load_calendar(index, start, FRIDAY).dates if start <= day <= FRIDAY)
    provider = SinaProvider(DataConfig(), fetcher=lambda *_a, **_k: _payload(days))
    monkeypatch.setattr(
        cli,
        "fetch_bundle",
        lambda request, _settings, **_kw: provider.fetch(
            index, start, request.as_of.astimezone(ZONE).date(), request.as_of
        ),
    )
    runner = CliRunner()
    first = runner.invoke(cli.app, [SYMBOL])
    assert first.exit_code == 0, first.output
    history = HistoryStore(Path(".cache/elliottwaver"))
    old_rows = history.query(SYMBOL, timeframe="1d")
    assert len(old_rows) == 1
    directory = Path(old_rows[0]["report_path"])
    receipt = directory / "issuance.json"
    valid_receipt = receipt.read_bytes()
    catalog = Path(f"reports/{SYMBOL}/index.html").read_bytes()

    now = datetime(2024, 4, 15, 15, 31, tzinfo=ZONE)
    missing = runner.invoke(cli.app, [SYMBOL])
    assert missing.exit_code == 3, missing.output
    assert "分时复盘暂不可用" in missing.stdout
    assert "主源响应缺少所需完整日线" in missing.stdout
    assert "上次有效日线报告 · 行情截至 2024-04-12 · 本次未新发布" in missing.stdout
    assert str(directory / "report.md") in missing.stdout
    assert receipt.read_bytes() == valid_receipt
    assert Path(f"reports/{SYMBOL}/index.html").read_bytes() == catalog
    assert history.query(SYMBOL, timeframe="1d") == old_rows

    receipt.write_text("{}")
    damaged = runner.invoke(cli.app, [SYMBOL])
    assert damaged.exit_code == 3, damaged.output
    assert "上次有效日线报告" not in damaged.stdout


@pytest.mark.parametrize("state,exit_code", [("corrupt", 3), ("locked", 4), ("wal_writer", 4)])
def test_unavailable_history_does_not_block_live_intraday_analysis(
    state, exit_code, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    cache = Path(".cache/elliottwaver")
    cache.mkdir(parents=True)
    database = cache / "history.sqlite3"
    template = demo_bundle(SYMBOL, timeframe="15m")
    now = template.bars[-1].usable_at
    bars = tuple(bar.model_copy(update={"observed_at": bar.usable_at}) for bar in template.bars)
    source = template.model_copy(update={"bars": bars, "raw_bars": bars})
    for owner in (cli, brief_module):
        monkeypatch.setattr(owner, "datetime", _clock(lambda: now))
    calls = []
    previous = bars[-1].session_date - timedelta(days=1)
    eligible = datetime(previous.year, previous.month, previous.day, 15, 20, tzinfo=ZONE)

    def fetch(request, _settings, **_kwargs):
        calls.append(request.timeframe)
        if request.timeframe == "15m":
            return source
        if state == "corrupt":
            raise DailyBarUnavailable(
                DailyReadiness("MISSING_SESSION", "sina-index", previous, eligible, ZONE.key)
            )
        raise DailySourceFailed(
            DailyReadiness("SOURCE_FAILED", "sina-index", previous, eligible, ZONE.key),
            SourceError("offline fixture"),
            retryable=True,
        )

    monkeypatch.setattr(cli, "fetch_bundle", fetch)
    with ExitStack() as stack:
        if state == "corrupt":
            database.write_bytes(b"not a SQLite database")
        elif state == "wal_writer":
            owner = HistoryStore(cache)
            assert not owner.query(SYMBOL)
            writer = stack.enter_context(closing(sqlite3.connect(database)))
            writer.execute("BEGIN IMMEDIATE")
            # Reading succeeds despite the write reservation. The publisher must not.
            assert not owner.query(SYMBOL)
        else:
            writer = stack.enter_context(closing(sqlite3.connect(database)))
            writer.execute("CREATE TABLE fixture (x INTEGER)")
            writer.execute("BEGIN EXCLUSIVE")
        original = database.read_bytes()
        response = CliRunner().invoke(cli.app, [SYMBOL])
        assert response.exit_code == exit_code, response.output
        assert calls == ["1d", "15m"]
        assert "日线暂不可用" in response.stdout
        assert ("无法显示上次有效日线报告" in response.stdout) is (state != "wal_writer")
        assert f"{SYMBOL} · 15 分钟线 · 行情截至" in response.stdout
        assert "15 分钟线 · 本地历史库不可用，本次分析未发布新简报" in response.stdout
        assert "报告入口" not in response.stdout
        assert database.read_bytes() == original
        assert not Path("reports").exists()
    if state == "wal_writer":
        assert not HistoryStore(cache).query(SYMBOL)
