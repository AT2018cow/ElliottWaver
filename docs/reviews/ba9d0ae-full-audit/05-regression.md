# 第五批 · 两组定向离线回归

第一组八个文件 91 节点全通过，pytest 62.56 秒，进程峰值 RSS 198,916 KiB，任务 cgroup 峰值 212,238,336 B。2.25 GiB 执行上限、任务零 Swap、无虚拟地址空间限制，`memory.events` 前后均为零，退出 0。本组不计后文的理论组或全量。[逐节点回执](05-regression-receipt.json)

沿用[第三批的作用域与可复用内存监控脚本](03-regression.md)。将下方 Python 写入 `regression.py`，使用同一 `targeted` 目录从已完成节点续跑。

```bash
root=/tmp/elliottwaver-audit-ba9d0ae
work="$root/b05"
flock -n "$root/heavy.lock" systemd-run --user --scope --quiet \
  --unit=elliottwaver-audit-ba9d0ae-b05 -p MemoryMax=2304M -p MemorySwapMax=0 -- \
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
    "test_settlement",
    "test_evaluation",
    "test_index_execution",
    "test_index_target_accuracy",
    "test_forecasts",
    "test_outlook_forecast",
    "test_intraday_forecast_pipeline",
    "test_label_models",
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

## 第二组 · 理论规则、盲审、冻结回放和多尺度验收

五个文件 82 节点全通过，pytest 2.60 秒，进程峰值 RSS 120,580 KiB，任务 cgroup 峰值 75,771,904 B。同一 2.25 GiB 上限和 300 秒时限，任务零 Swap，无虚拟地址空间限制，内存事件前后均为零。第一组退出后才启动，没有重叠。这些节点含模拟回放与缓存切换，不等于 10 个冻结行情格已实跑或理论验收已签字。[逐节点回执](05-theory-regression-receipt.json)

用上方启动命令，将作用域、输出标签、脚本与断点目录分别换成 `elliottwaver-audit-ba9d0ae-b05-theory`、`theory`、`theory-regression.py`、`$work/theory`。脚本只把 `tests` 换为下列组。

```python
tests = (
    "test_theory_blind",
    "test_wave_theory_protocol",
    "test_wave_theory_replay",
    "test_wave_theory_frozen_prices",
    "test_wave_theory_multiscale_acceptance",
)
```
