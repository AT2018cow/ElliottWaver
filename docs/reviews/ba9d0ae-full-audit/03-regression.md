# 第三批 · 定向离线回归

使用仓库原有离线账本协定记录 pytest 每个完成节点，进程串行。实际结果 **104/104** 通过，退出 0，pytest 39.08 s，进程峰值 RSS 269,708 KiB，任务 cgroup 峰值 198,152,192 B。两个计量口径不同。读回 `memory.max=2415919104`、`memory.swap.max=0`、`RLIMIT_AS=unlimited`。该任务前后 `memory.events` 均为零，未改主机 Swap、未触发外部超时。断点续跑不会重跑完整通过的用例。[可核的节点及摘要](03-regression-receipt.json)

将以下代码分别保存到临时目录的 `scope-metrics.sh`、`regression.py`。从仓库根目录运行，如已有序列的已完成用例须保留原 `targeted` 路径。首先比较上一个作用域已退出，本命令也使用全局重任务锁。下面是本轮实际启动命令。

```bash
root=/tmp/elliottwaver-audit-ba9d0ae
work="$root/b03"
flock -n "$root/heavy.lock" systemd-run --user --scope --quiet \
  --unit=elliottwaver-audit-ba9d0ae-b03 -p MemoryMax=2304M -p MemorySwapMax=0 -- \
  /bin/bash "$work/scope-metrics.sh" "$work" targeted 300s \
  .venv/bin/python "$work/regression.py" "$work/targeted" 300
```

```bash
#!/usr/bin/env bash
set -euo pipefail
root=$1
shift
tag=$1
shift
duration=$1
shift
attempt=$(mktemp -d "$root/$tag-scope-XXXXXX")
IFS=: read -r _ _ group < /proc/self/cgroup
cgroup=/sys/fs/cgroup$group
{
  printf 'unit=%s\n' "$group"
  printf 'RLIMIT_AS_KiB='
  ulimit -v
  for name in memory.max memory.swap.max memory.oom.group memory.events; do
    printf '%s\n' "$name"
    cat "$cgroup/$name"
  done
} | tee "$attempt/limits.log"
[[ $(cat "$cgroup/memory.max") == 2415919104 && $(cat "$cgroup/memory.swap.max") == 0 ]]
[[ $(ulimit -v) == unlimited ]]
set +e
env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PWD" OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  MKL_NUM_THREADS=1 MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system \
  MPLCONFIGDIR=/tmp/elliottwaver-audit-ba9d0ae/mpl \
  /usr/bin/time -v timeout -s INT -k 12s "$duration" "$@" > "$attempt/task.log" 2>&1
status=$?
set -e
{
  printf 'exit=%s\n' "$status"
  for name in memory.peak memory.swap.peak memory.events; do
    if [[ -r "$cgroup/$name" ]]; then
      printf '%s\n' "$name"
      cat "$cgroup/$name"
    fi
  done
} | tee "$attempt/outcome.log"
printf 'attempt=%s\n' "$attempt"
tail -35 "$attempt/task.log"
exit "$status"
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
    "test_index_plans",
    "test_index_context",
    "test_index_daily_evidence",
    "test_outlook_condition_audit",
    "test_outlook",
    "test_outlook_events",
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
