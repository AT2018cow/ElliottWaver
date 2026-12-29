"""Catalog hints are single use and never certify modified files."""

import os
from datetime import datetime

import pytest
from typer.testing import CliRunner

from elliottwaver import brief
from elliottwaver.cli import main
from elliottwaver.cli.multi_index import Period, Task
from elliottwaver.config import Settings
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.visualization.brief_formatter import publish_brief
from elliottwaver.visualization.publication_stamp import consume
from elliottwaver.visualization.report_index import write_report_index


@pytest.fixture
def published(bundle, tmp_path, monkeypatch):
    source = bundle.model_copy(
        update={"provenance": bundle.provenance.model_copy(update={"feed": "sip"})}
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return source.as_of.astimezone(tz)

    monkeypatch.setattr(brief, "datetime", Clock)
    symbol = source.instrument.canonical_symbol
    request = AnalysisRequest(symbol=symbol, as_of=source.as_of, mode="LIVE")
    run = brief.build_brief(request, source, Settings(), include_weekly=False, check_windows=False)
    folder = publish_brief(run, tmp_path, formats=("md",), clock=lambda: source.as_of)
    write_report_index(tmp_path / symbol)
    return run, folder


@pytest.mark.parametrize(
    "name", ["manifest.json", "issuance.json", "brief.json", "daily.json", "report.md"]
)
def test_verified_catalog_rereads_bytes_after_equal_stat_tamper(published, name):
    run, path = published
    assert consume(path) == (run.result.instrument, run.brief.as_of)
    assert consume(path) is None
    write_report_index(path.parents[2])
    target = path / name
    old = target.stat()
    raw = target.read_bytes()
    target.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert consume(path) is None


def test_deleted_and_added_artifacts_are_not_trusted(published):
    _, path = published
    extra = path / "added.txt"
    extra.touch()
    assert consume(path) is None
    extra.unlink()
    write_report_index(path.parents[2])
    (path / "report.md").unlink()
    assert consume(path) is None


def test_terminal_progress_is_scoped_to_verified_period(published, capsys):
    run, path = published
    task = Task(run.brief.symbol, run.brief.as_of, progress="1/2")
    task.periods["1d"] = Period("PUBLISHED", 0, "", run.brief, run, path)
    task.show_period("1d")
    printed = capsys.readouterr().err
    assert "1/2" in printed and "已发行" in printed and str(run.brief.market_asof) in printed
    (path / "issuance.json").write_text("{}")
    task.show_period("1d")
    assert "已发行" not in capsys.readouterr().err
    task.fail("15m", ValueError(), run.brief)
    assert "未发行" in capsys.readouterr().err


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_redirected_output_has_no_interactive_progress(options, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    def fail(*args, **kwargs):
        raise RuntimeError()

    monkeypatch.setattr(main, "_run_brief_core", fail)
    result = CliRunner().invoke(main.app, ["SPX", "NDX", *options])
    assert result.exit_code == 3
    assert "1/2 ·" not in result.stderr and "待处理" not in result.stderr
