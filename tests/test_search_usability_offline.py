import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def ledger(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    script = tmp_path / "scripts" / "verify_search_usability_offline.py"
    script.parent.mkdir()
    shutil.copyfile(repo / "scripts" / script.name, script)
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = "-k test_first"\n'
        'markers = ["network: needs network"]\n'
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -k test_first\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "conftest.py").touch()
    (tests / "test_fixtures.py").write_text(
        "import pytest\n"
        "def test_first(): pass\n"
        "def test_second(): pass\n"
        "@pytest.mark.network\n"
        "def test_online(): raise AssertionError('must not run')\n"
    )
    output = tmp_path / "evidence"

    def run(**pytest_env):
        env = dict(os.environ)
        for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_CURRENT_TEST"):
            env.pop(key, None)
        return subprocess.run(
            [sys.executable, str(script), "--out", str(output), "--batch-size", "1"],
            cwd=tmp_path,
            env={**env, "PYTHONPATH": str(repo / "src"), **pytest_env},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    return output, run


@pytest.mark.parametrize(
    "env", [{"PYTEST_ADDOPTS": "-k test_first"}, {"PYTEST_PLUGINS": "custom_selection"}]
)
def test_inherited_selection_cannot_create_an_offline_receipt(ledger, env):
    output, run = ledger
    result = run(**env)
    assert result.returncode == 2, result.stdout + result.stderr
    assert next(iter(env)) in result.stderr
    assert not output.exists()


def test_ledger_completes_only_after_full_offline_set_passes(ledger):
    output, run = ledger
    first = run()
    assert first.returncode == 0, first.stdout + first.stderr
    progress = json.loads((output / "summary.json").read_text())
    assert (progress["passed"], progress["total"], progress["complete"]) == (1, 2, False)
    assert json.loads((output / "suite.json").read_text())["nodes"] == [
        "tests/test_fixtures.py::test_first",
        "tests/test_fixtures.py::test_second",
    ]

    second = run()
    assert second.returncode == 0, second.stdout + second.stderr
    complete = json.loads((output / "summary.json").read_text())
    assert (complete["passed"], complete["total"], complete["complete"]) == (2, 2, True)
