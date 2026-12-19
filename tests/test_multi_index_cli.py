from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from elliottwaver.cli import watchlists as w
from elliottwaver.cli.main import app
from elliottwaver.config import Settings


@pytest.fixture
def invoke(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def call(*args, code=0):
        response = CliRunner().invoke(app, list(args))
        assert response.exit_code == code, (response.output, response.exception)
        return response.output

    return call


def test_groups_and_membership(invoke):
    invoke("add", "科创50", "000688.SH", "沪指")
    invoke("group", "A股", "科创50", "SPX", "--style", "成长")
    invoke("group", "美国", "NDX", "SPX")
    invoke("group", "美国", "--benchmark", "SPX")
    invoke("remove", "科创50")
    lists = w.read(None)
    assert lists.default == ["000001.SH"]
    assert "标普500" in invoke("list")
    assert "基准 SPX" in invoke("group", "美国")
    sel = w.expand(["@A股", "@美国", "@不存在", "SPX", "AAPL"], lists, Settings())
    assert list(sel.origins) == ["000688.SH", "SPX", "NDX", "@不存在", "AAPL"]
    assert sel.expanded == 7 and len(sel.errors) == 2
    assert "失效" in invoke("group", "美国", "NDX")
    assert w.read(None).groups["美国"].identity == lists.groups["美国"].identity
    invoke("group", "--delete", "美国")
    invoke("group", "美国", "NDX")
    assert w.read(None).groups["美国"].identity != lists.groups["美国"].identity


def test_atomic_import_and_config(invoke):
    config = Path("other/config.yaml")
    config.parent.mkdir()
    config.write_text("{}")
    invoke("add", "SPX", "--config", str(config))
    assert not w.location(None).exists()
    path = w.location(config)
    before = path.read_bytes()
    Path("file").write_text("NDX\n000001\nAAPL")
    error = invoke("add", "--file", "file", "--config", str(config), code=2)
    assert "000001.SH" in error and "AAPL" in error
    assert path.read_bytes() == before
    Path("file").write_text("# imported\nNDX\n沪指\n")
    invoke("add", "--file", "file")
    assert w.read(None).default == ["NDX", "000001.SH"]
    path = w.location(None)
    path.write_text("bad: [")
    invoke("add", "NDX", code=2)
    assert path.read_text() == "bad: ["
    path.write_text("{}")
    path.chmod(0o444)
    invoke("add", "NDX", code=2)


def test_lock_and_invalid_group(invoke):
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda s: w.edit(None, "add", [s]), ["SPX", "NDX"]))
    assert set(w.read(None).default) == {"SPX", "NDX"}
    for args in [("group", "../bad", "NDX"), ("group", "空组"), ("group", "A", "@其他")]:
        invoke(*args, code=2)
