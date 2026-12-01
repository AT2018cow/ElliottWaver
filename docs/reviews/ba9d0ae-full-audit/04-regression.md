# 第四批 · 定向离线回归

八个文件，119 个离线节点全数通过，pytest 117.44 秒，进程峰值 RSS 394,344 KiB，所在线 cgroup 峰值 416,993,280 B。组任务内存限制 2.25 GiB，任务级零 Swap，无虚拟地址空间限制，所有 `memory.events` 前后均零。退出 0，无超时。节点和指纹详见[回执](04-regression-receipt.json)。归档/前向时钟的独立反例仍成立，定向通过不是全量也不是发布验收。

将[第三批的监控代码](03-regression.md)保存到路径内的 `scope-metrics.sh`，将下方 Python 保存为 `regression.py`。执行前须确认上一作用域终态，命令也使用同一个重任务锁。已有运行用同一 `targeted` 目录继续。

```bash
root=/tmp/elliottwaver-audit-ba9d0ae
work="$root/b04"
flock -n "$root/heavy.lock" systemd-run --user --scope --quiet \
  --unit=elliottwaver-audit-ba9d0ae-b04 -p MemoryMax=2304M -p MemorySwapMax=0 -- \
  /bin/bash "$root/b03/scope-metrics.sh" "$work" targeted 300s \
  .venv/bin/python "$work/regression.py" "$work/targeted" 300
```

```python
import fcntl
from pathlib import Path
from sys import argv

import pytest
from elliottwaver.util import atomic_write, canonical_json
from scripts.verify_search_usability_offline import _Ledger, _identity, _outcomes

root = Path(argv[1])
root.mkdir(parents=True, exist_ok=True)
tests = (
    "test_cli",
    "test_history",
    "test_report_index",
    "test_classical_intraday_history",
    "test_brief_grouping",
    "test_brief_reading",
    "test_brief",
    "test_replay_and_reports",
)
base = _identity()
with (root / "suite.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    attempt = root / f"attempt-{len(tuple(root.glob('attempt-*'))) + 1:04d}"
    attempt.mkdir()
    plugin = _Ledger(root, attempt, base, int(argv[2]), False)
    result = pytest.main(
        [
            "-q", "-p", "no:cacheprovider", "-m", "not network", "--basetemp",
            str(attempt / "temp"), *(f"tests/{file}.py" for file in tests),
        ],
        plugins=[plugin],
    )
    assert base == _identity() and plugin.known is not None
    outcomes = _outcomes(root, plugin.known)
    passed = sum(value == "PASSED" for value in outcomes.values())
    total = len(plugin.known["nodes"])
    summary = dict(total=total, passed=passed, complete=passed == total, result=int(result))
    atomic_write(attempt / "summary.json", canonical_json(summary))
    print(summary)
    raise SystemExit(int(result))
```
