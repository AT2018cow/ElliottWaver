import json
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from elliottwaver.cli import main
from elliottwaver.cli.multi_index import Period, Task, assemble, project
from elliottwaver.cli.watchlists import Lists, expand
from elliottwaver.config import Settings
from elliottwaver.multi_archive import Archive
from elliottwaver.schemas.multi_index import Batch
from elliottwaver.visualization.multi_index import html, text_report


def failed_batch(count=5):
    settings = Settings()
    selection = expand([f"@<script>{i}" for i in range(count)], Lists(), settings)
    stamp = datetime.now(UTC)
    rows = [
        project(Task(symbol, stamp, periods={"1d": Period("FAILED", 1, "资料待核")}), selection)
        for symbol in selection.origins
    ]
    return assemble(selection, rows, stamp, "LIVE", "test")


@pytest.mark.parametrize("count", [1, 5, 20])
def test_portable_all_rows(count, tmp_path):
    b = failed_batch(count)
    page = html(b, tmp_path, tmp_path)
    assert page.count("<article ") == count
    assert "@<script>" not in page
    assert text_report(b).count("资料待核") == count
    assert text_report(b, markdown=True).count("## ") == count
    with pytest.raises(ValueError):
        Batch.model_validate_json(b.model_copy(update={"rows": []}).model_dump_json())


def test_readonly_show_rejects_tamper_and_preserves_root(tmp_path):
    a = Archive(tmp_path)
    b = failed_batch()
    folder = a.install(b)
    with pytest.raises(ValueError):
        a.install(b)
    assert a.load(b.run_id) == b
    (folder / "report.md").write_text("changed")
    with pytest.raises(ValueError):
        a.load(b.run_id)
    with pytest.raises(ValueError):
        a.load("../escape")


def test_default_group_and_readonly_show(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def fail(*args, **kwargs):
        raise RuntimeError("private-token")

    monkeypatch.setattr(main, "_run_brief_core", fail)
    runner = CliRunner()
    assert runner.invoke(main.app, ["add", "SPX", "NDX"]).exit_code == 0
    result = runner.invoke(main.app, [])
    assert result.exit_code == 3 and "private-token" not in result.output
    assert runner.invoke(main.app, ["group", "美股", "SPX"]).exit_code == 0
    result = runner.invoke(main.app, ["@美股", "--json"])
    assert result.exit_code == 3
    assert json.loads(result.stdout)["members"] == ["SPX"]
    result = runner.invoke(main.app, ["show", "--json"])
    assert json.loads(result.stdout)["members"] == ["SPX", "NDX"]
    assert len(Archive(tmp_path / "reports").entries()) == 2


def test_late_group_cannot_replace_default_or_newer_run(tmp_path):
    from datetime import timedelta
    from uuid import uuid4

    archive = Archive(tmp_path)
    base = failed_batch()
    recent = base.model_copy(update={"identity": "default"})
    archive.install(recent)
    late = recent.model_copy(
        update={"run_id": uuid4().hex, "cutoff": base.cutoff - timedelta(days=1)}
    )
    archive.install(late)
    assert archive.latest("default", "LIVE") == recent
    group = base.model_copy(update={"identity": uuid4().hex, "run_id": uuid4().hex})
    archive.install(group)
    home = (tmp_path / "index.html").read_text()
    assert recent.run_id in home and late.run_id not in home
    assert group.run_id in (tmp_path / "multi/groups" / group.identity / "index.html").read_text()
    frozen = late.model_copy(update={"mode": "FROZEN_DATA_REPLAY", "run_id": uuid4().hex})
    archive.install(frozen)
    assert home == (tmp_path / "index.html").read_text()


def test_failed_write_keeps_prior_entry(tmp_path, monkeypatch):
    from elliottwaver import multi_archive

    archive = Archive(tmp_path)
    a = failed_batch()
    archive.install(a)
    home = (tmp_path / "index.html").read_bytes()

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(multi_archive, "atomic_write", broken)
    with pytest.raises(OSError):
        archive.install(failed_batch())
    assert home == (tmp_path / "index.html").read_bytes()
    assert list(archive.entries()) == [a.run_id]


def test_cli_default_options_and_rebuild(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(main.app, ["add", "SPX", "NDX"]).exit_code == 0

    def fail(*args, **kwargs):
        raise RuntimeError("private")

    monkeypatch.setattr(main, "_run_brief_core", fail)
    result = runner.invoke(main.app, ["--json", "--output-dir", "board"])
    assert json.loads(result.stdout)["counts"] == {
        "expanded": 2,
        "requested": 2,
        "rows": 2,
        "duplicates": 0,
        "failed": 2,
    }
    home = tmp_path / "board/index.html"
    content = home.read_bytes()
    home.unlink()
    result = runner.invoke(main.app, ["rebuild", "--output-dir", "board"])
    assert result.exit_code == 0, result.output
    assert home.read_bytes() == content


def test_reject_escaped_archive(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "multi").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="越界"):
        Archive(root).install(failed_batch())
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("failed", ["index.html", "multi/catalog.json"])
def test_group_publication_rolls_back_both_pages_and_history(tmp_path, monkeypatch, failed):
    from uuid import uuid4

    from elliottwaver import multi_archive

    archive = Archive(tmp_path)
    group = uuid4().hex
    first = failed_batch().model_copy(update={"identity": group})
    archive.install(first)
    old = {
        p: p.read_bytes()
        for p in (
            tmp_path / "index.html",
            archive.base / "groups" / group / "index.html",
            archive.base / "catalog.json",
        )
    }
    second = failed_batch().model_copy(update={"identity": group})
    original = multi_archive.atomic_write

    def write(path, content):
        if path == tmp_path / failed:
            raise OSError("disk full")
        original(path, content)

    monkeypatch.setattr(multi_archive, "atomic_write", write)
    with pytest.raises(OSError):
        archive.install(second)
    assert archive.latest(group, "LIVE") == first
    assert all(p.read_bytes() == v for p, v in old.items())
    assert not archive.folder(second.run_id).exists()
    monkeypatch.setattr(multi_archive, "atomic_write", original)
    archive.install(second)
    assert archive.latest(group, "LIVE") == second


@pytest.mark.parametrize("bad", [[], {"a" * 32: None}, {"a" * 32: {}}, {"invalid": {}}])
def test_damaged_catalog_keeps_scan_results(tmp_path, monkeypatch, bad):
    monkeypatch.chdir(tmp_path)
    archive = Archive(tmp_path / "reports")
    archive.base.mkdir(parents=True)
    path = archive.base / "catalog.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="目录损坏"):
        archive.latest("default", "LIVE")
    result = CliRunner().invoke(main.app, ["@absent", "--json"])
    assert result.exit_code == 3, result.output
    assert "前批校验失败" in result.stderr
    assert json.loads(result.stdout)["members"] == ["@absent"]
    assert json.loads(path.read_bytes()) == bad


def test_init_only_default_honors_batch_options(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(main.app, ["init", "SPX", "--yes"]).exit_code == 0
    calls = []

    def fail(symbol, **kwargs):
        calls.append((symbol, kwargs["refresh"], str(kwargs["settings"].output.directory)))
        raise RuntimeError("fixture")

    monkeypatch.setattr(main, "_run_brief_core", fail)
    result = runner.invoke(main.app, ["--json", "--refresh", "--output-dir", "board"])
    assert json.loads(result.stdout)["members"] == ["SPX"]
    assert calls and all(c == ("SPX", True, "board") for c in calls)
    assert (tmp_path / "board/index.html").exists()
