# 第六批 · 独立复现与包身份复验

下列三段 Python 可逐段另存到临时目录并在仓库根运行。使用工作区虚拟环境的解释器，且从同一根目录设置 `PYTHONPATH="$PWD"`。本轮在 2.25 GiB 实际内存限制、零任务 Swap 下串行执行，与离线全量不重叠。合成输入及报表只写到临时目录。

## 全量按旧协议回执误判完成

```python
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

repo = Path.cwd()
source = repo / "scripts/verify_search_usability_offline.py"
with TemporaryDirectory(prefix="offline-protocol-drift-") as temporary:
    root = Path(temporary)
    scripts = root / "scripts"
    scripts.mkdir()
    runner = scripts / source.name
    shutil.copyfile(source, runner)
    (root / "pyproject.toml").write_text('[tool.pytest.ini_options]\n')
    contracts = root / "docs" / "protocols"
    contracts.mkdir(parents=True)
    protocol = contracts / "locked-fixture.txt"
    protocol.write_text("before")
    tests = root / "tests"
    tests.mkdir()
    (tests / "conftest.py").touch()
    (tests / "test_fixture_identity.py").write_text(
        "from pathlib import Path\n"
        "def contents(): return Path('docs/protocols/locked-fixture.txt').read_text()\n"
        "def test_old_invariant(): assert contents() == 'before'\n"
        "def test_other_invariant(): assert contents() in ('before', 'after')\n"
    )
    env = {k:v for k,v in os.environ.items() if not k.startswith("PYTEST_")}
    env["PYTHONPATH"] = str(repo / "src")
    def run(name):
        return subprocess.run(
            [sys.executable, str(runner), "--batch-size", "1", "--out", name],
            cwd=root, env=env, timeout=20, capture_output=True, text=True,
        )
    def read_json(path):
        return json.loads((root / path).read_bytes())

    one = run("resumed")
    assert one.returncode == 0, one.stdout + one.stderr
    initial = read_json("resumed/summary.json")
    assert (initial["passed"], initial["total"], initial["complete"]) == (1, 2, False)
    protocol.write_text("after")
    two = run("resumed")
    assert two.returncode == 0, two.stdout + two.stderr
    resumed = read_json("resumed/summary.json")
    assert (resumed["passed"], resumed["total"], resumed["complete"]) == (2, 2, True)
    fresh = run("fresh")
    assert fresh.returncode == 1 and "test_old_invariant" in fresh.stdout, fresh.stdout + fresh.stderr
    control = read_json("fresh/summary.json")
    assert control["test_inputs_sha256"] == initial["test_inputs_sha256"] == resumed["test_inputs_sha256"]
    assert (control["passed"], control["total"], control["complete"]) == (0, 2, False)
    print("protocol bytes changed, identical test_inputs_sha256", control["test_inputs_sha256"])
    print("initial", initial["passed"], "resumed", resumed["passed"], resumed["complete"],
          "fresh after change", control["passed"], control["complete"], "fresh exit", fresh.returncode)
```

```text
protocol bytes changed, identical test_inputs_sha256 10f075e229c3f39186dc224279aebadaece0440c36f621d2d99625f228e980da
initial 1 resumed 2 True fresh after change 0 False fresh exit 1
```

## 常规快照校验错比模式和证据等级

```python
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import validate_snapshots

from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.replay import replay
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import AnalysisService, prepare_bundle

settings = Settings(analysis={"engine_profile":"classical_v1"}, search={"max_expansions": 5})
engine = AnalysisService(settings)
base = demo_bundle("AAPL")
# Keep the same nominal clock for both sides to isolate the validator's mode.
rows = tuple(bar.model_copy(update={"observed_at": bar.usable_at}) for bar in base.bars)
source = base.model_copy(update={"bars": rows, "raw_bars": rows})
issued = AnalysisRequest(symbol="AAPL", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
prepared = prepare_bundle(issued, source)
first = next(replay(prepared, engine, start=prepared.bars[-3].session_date,
                    step=max(1, len(prepared.bars) // 100)))
bug = AnalysisRequest(symbol="AAPL", as_of=first.as_of, end=first.market_asof)
fixed = bug.model_copy(update={"mode": "FROZEN_DATA_REPLAY"})
same = engine.analyze_bundle(fixed, prepared)
different = engine.analyze_bundle(bug, prepared)
assert same.result_digest == first.result_digest
assert different.mode == "LIVE" and different.result_digest != first.result_digest
print("same frozen request matches", True, "validator direct mode", different.mode,
      "direct digest matches", False, "historical day", first.market_asof)

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    cache = root / "cache"
    sid = SnapshotStore(cache).save(source)
    config = root / "audit.yaml"
    config.write_text("analysis:\n  engine_profile: classical_v1\nsearch:\n  max_expansions: 5\n")
    args = ["validate_snapshots", "--case", f"frozen:{sid}:1d",
            "--config", str(config), "--cache-root", str(cache),
            "--output", str(root / "receipt.json"), "--reports", str(root / "reports")]
    with patch.object(sys, "argv", args):
        try:
            validate_snapshots.main()
        except AssertionError as exc:
            frames = []
            tb = exc.__traceback__
            while tb is not None:
                frames.append((tb.tb_frame.f_code.co_filename, tb.tb_lineno))
                tb = tb.tb_next
            file, line = frames[-1]
            assert Path(file).name == "validate_snapshots.py"
            code = Path(file).read_text().splitlines()[line-1]
            assert "historical.result_digest" in code
            print("normal validator fails own prefix comparison at line", line)
        else:
            raise AssertionError("validator silently ignored the incorrect comparison")
    assert not (root / "receipt.json").exists()
    config.write_text("analysis:\n  engine_profile: classic_v4\nsearch:\n  max_expansions: 5\n")
    with patch.object(sys, "argv", args):
        validate_snapshots.main()
    receipt = json.loads((root / "receipt.json").read_bytes())
    case, = receipt["cases"]
    assert case["provider"] == "synthetic_demo" and case["feed"] == "synthetic"
    assert case["prefix_parity"] == case["hard_rules"] == "PASS"
    assert case["status"] == "SEARCH_LIMITED"
    assert receipt["scope"].startswith("Frozen real Sina snapshots")
    print("source identity", case["provider"], "search status", case["status"],
          "parity", case["prefix_parity"], "receipt scope", receipt["scope"])
```

```text
same frozen request matches True validator direct mode LIVE direct digest matches False historical day 2025-01-28
normal validator fails own prefix comparison at line 98
source identity synthetic_demo search status SEARCH_LIMITED parity PASS receipt scope Frozen real Sina snapshots; not PIT, probability calibration, or profitability evidence
```

## 隔离安装的 wheel 字节与基线、元数据

先在仓库根执行 `python -m scripts.stage_wave_theory_day_use --current --output "$work/wheel-stage"`，再切到仓库外，以该阶段目录的 `installed` 设置 `PYTHONPATH`，把绝对仓库路径和阶段目录作为以下脚本的两个参数。[实际构建回执](06-wheel-receipt.json)

```python
import base64
import csv
import hashlib
import importlib.metadata as md
import json
import subprocess
import sys
import tomllib
import zipfile
from email.parser import BytesParser
from io import StringIO
from pathlib import Path

import elliottwaver

repo, stage = (Path(arg).resolve() for arg in sys.argv[1:])
data = json.loads((stage / "stage.json").read_bytes())
wheel = Path(data["wheel"])
installed = Path(data["installed"])
assert wheel.is_file() and installed.is_dir()
actual_module = Path(elliottwaver.__file__).resolve()
assert actual_module == installed / "elliottwaver/__init__.py"
registered = md.distribution("elliottwaver")
installed_metadata = Path(registered.locate_file("")).resolve()
assert installed_metadata == installed, (installed_metadata, installed)
content_sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
assert content_sha == data["wheel_sha256"]
tree = subprocess.check_output(["git", "-C", str(repo), "ls-tree", "-r", "HEAD", "src/elliottwaver"])
baseline = {}
for row in tree.decode().splitlines():
    path = row.split("\t")[1]
    contents = (repo / path).read_bytes()
    git_sha = hashlib.sha1(f"blob {len(contents)}\0".encode() + contents).hexdigest()
    assert git_sha == row.split("\t")[0].split()[-1]
    if path.endswith(".py"):
        baseline[path.removeprefix("src/")] = hashlib.sha256(contents).hexdigest()
assert baseline == data["modules"]
assert data["isolated_differences"] == [] and not data["workspace_promotion_pending"]
for name, sha in baseline.items():
    assert hashlib.sha256((installed / name).read_bytes()).hexdigest() == sha
project = tomllib.loads((repo / "pyproject.toml").read_text())["project"]
with zipfile.ZipFile(wheel) as packet:
    inventory = set(packet.namelist())
    assert len(inventory) == len(packet.namelist())
    info = {name for name in inventory if ".dist-info/" in name}
    scope, = {name.split("/",1)[0] for name in info}
    record_id = scope + "/RECORD"
    record = list(csv.reader(StringIO(packet.read(record_id).decode())))
    assert {row[0] for row in record} == inventory and len(record) == len(inventory)
    for name, reported_hash, size in record:
        if name == record_id:
            assert not reported_hash and not size
            continue
        binary = packet.read(name)
        calc = base64.urlsafe_b64encode(hashlib.sha256(binary).digest()).decode().rstrip("=")
        assert reported_hash == f"sha256={calc}" and int(size) == len(binary)
    packaged = {name:hashlib.sha256(packet.read(name)).hexdigest() for name in inventory
                if name.startswith("elliottwaver/") and name.endswith(".py")}
    assert packaged == baseline
    assert not any(name.startswith(("tests/","scripts/","docs/","reports/","build/")) for name in inventory)
    metadata = BytesParser().parsebytes(packet.read(scope + "/METADATA"))
    assert (metadata["Version"] == project["version"] == data["package_version"]
            == elliottwaver.__version__ == registered.version)
    assert metadata["Requires-Python"] == project["requires-python"]
    assert metadata["License-Expression"] == project["license"]
    file = metadata["License-File"]
    assert packet.read(scope + "/licenses/" + file) == (repo / file).read_bytes()
    expected_extras = set(project["optional-dependencies"])
    assert set(metadata.get_all("Provides-Extra")) == expected_extras
    assert "elliottwaver = elliottwaver.cli.main:app" in packet.read(scope + "/entry_points.txt").decode()
    assert "Tag: py3-none-any" in packet.read(scope + "/WHEEL").decode()
print(json.dumps({
    "baseline": subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]).decode().strip(),
    "version": registered.version, "wheel": wheel.name, "wheel_sha256": content_sha,
    "installed_origin": str(actual_module), "installed_module_count": len(baseline),
    "wheel_record_files": len(inventory), "same_module_sha256s": True,
    "extras": sorted(expected_extras), "requires_python": metadata["Requires-Python"],
    "license": metadata["License-Expression"], "license_bytes_match": True,
    "stage_policy": data["daily_index_engine_profile"], "metadata_sha256": data["package_metadata_sha256"],
}, indent=2))
```

## 旧 p95 验收只见得出结果，不见搜索是否完成

这段在前一批串行命令终止后、下一批启动前独立执行。真实运行基准组装、聚合、门禁和 JSON 写出。只对输入预选、分析结果和两个耗时钟做确定性替换，不把受控读数作为实际耗时。

```python
import json
import sys
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from scripts import benchmark_wave_engine as benchmark

origin = datetime(2026, 1, 1, tzinfo=UTC)
case_rows = [(SimpleNamespace(symbol="SPX", as_of=origin+timedelta(days=i)), object())
             for i in range(30)]
limited = SimpleNamespace(status="SEARCH_LIMITED",
                          diagnostics=SimpleNamespace(search_truncated=True))
empty = SimpleNamespace(result=limited, weekly_result=None, alternate_result=None,
                        brief=SimpleNamespace(cards=[], window_comparison=None))
ticks = count()
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    protocol = root / "protocol.json"
    protocol.write_text("{}")
    config = root / "config.yaml"
    config.write_text("{}")
    output = root / "result.json"
    args = ["benchmark", "--protocol", str(protocol), "--config", str(config),
            "--baseline-config", str(config), "--output", str(output)]
    with (
        patch.object(sys, "argv", args),
        patch.object(benchmark, "_cases", return_value=case_rows),
        patch.object(benchmark.AnalysisService, "analyze_bundle", return_value=limited),
        patch.object(benchmark, "build_brief", return_value=empty),
        patch.object(benchmark, "time", SimpleNamespace(perf_counter=lambda: next(ticks)/1024)),
    ):
        assert benchmark.main() == 0
    actual = json.loads(output.read_bytes())
    assert actual["truncated_rate"] == actual["baseline"]["truncated_rate"] == 1
    assert actual["verified_primary_rate"] == actual["baseline"]["verified_primary_rate"] == 0
    assert actual["analyzable_decisions"] == actual["baseline"]["analyzable_decisions"] == 30
    assert actual["brief_p95_ratio"] == 1
    assert actual["default_gate_2x"] == "PASS"
    print("all 30 cells per arm search-limited; no verified primary; default_2x gate",
          actual["default_gate_2x"])
```

```text
all 30 cells per arm search-limited; no verified primary; default_2x gate PASS
```
