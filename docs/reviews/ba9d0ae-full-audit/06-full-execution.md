# 第六批 · 离线全量运行器与独立回执核对

第六批原始产物与所有执行断点都保留于 `/tmp/elliottwaver-audit-ba9d0ae/b06`。这是执行说明，终态另见[逐节点签收](06-terminal-receipt.json)。固定目录下的 `suite.json` 是本次收集，`attempt-*/batch.json` 是计划，`attempt-*/events.jsonl` 只有节点三个阶段通过才写为通过。上一次已通过的节点不重跑。额外验证器与本轮其他小程序不修改基线脚本。

已知独立运行器的三个内存层次。覆盖本机实际资源的是 `systemd-run --scope MemoryMax=2304M MemorySwapMax=0`，`timeout` 只限制经过时钟，节点账本只证明实际已经完成。监测以专用 cgroup 为准，运行过程中出现超时不等于 OOM。最长一次工具观测不超过 60 秒，结果尚未终止不得重启。

从仓库根确保前一任务已有终态。将下列三个代码块分别放到 `$work/run-full-batches.sh`、`$work/monitor-cgroup.py`、`$work/verify-checkpoints.py`。另按[内存监控通用脚本](03-regression.md)生成 `$root/b03/scope-metrics.sh`。第 03–09 段采用下列串行命令。后续继续时换成没有用过的段号，不换账本。

```bash
root=/tmp/elliottwaver-audit-ba9d0ae
work="$root/b06"
flock -n "$root/heavy.lock" /bin/bash "$work/run-full-batches.sh" "$work" 3 9
```

## `run-full-batches.sh`

```bash
#!/bin/bash
set -euo pipefail
work=$1
first=$2
last=$3
audit=/tmp/elliottwaver-audit-ba9d0ae
baseline=ba9d0ae9441ee895d988f8147f5af41bd5cf4813
interpreter=.venv/bin/python
[[ $(git rev-parse HEAD) == "$baseline" ]]
for ((i=first; i<=last; i++)); do
  "$interpreter" "$work/verify-checkpoints.py" "$baseline" "$work/full" > "$work/latest-verified-progress.json"
  read -r prior failures < <("$interpreter" -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["passed"], r["not_passed"])' "$work/latest-verified-progress.json")
  [[ "$failures" == 0 ]]
  if [[ "$prior" == 1797 ]]; then
    exit 0
  fi
  printf -v label 'full-%02d' "$i"
  unit="elliottwaver-audit-ba9d0ae-b06-$i"
  size=80
  if (( prior < 140 )); then
    size=55
  fi
  printf 'START %s scope=%s prior=%s size=%s\n' "$label" "$unit" "$prior" "$size"
  "$interpreter" "$work/monitor-cgroup.py" "$unit.scope" "$work/$label-cgroup.jsonl" &
  observer=$!
  set +e
  systemd-run --user --scope --quiet --unit="$unit" -p MemoryMax=2304M -p MemorySwapMax=0 -- \
    /bin/bash "$audit/b03/scope-metrics.sh" "$work" "$label" 220s \
    "$interpreter" -m scripts.verify_search_usability_offline --out "$work/full" --batch-size "$size"
  status=$?
  sleep 1
  if kill -0 "$observer" 2>/dev/null; then
    kill "$observer" 2>/dev/null
  fi
  wait "$observer" 2>/dev/null
  set -e
  journalctl --user --unit="$unit.scope" --no-pager --output=short-iso > "$work/$label-systemd.log"
  "$interpreter" "$work/verify-checkpoints.py" "$baseline" "$work/full" > "$work/latest-verified-progress.json"
  read -r latest failures < <("$interpreter" -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["passed"], r["not_passed"])' "$work/latest-verified-progress.json")
  printf 'END %s scope=%s status=%s passed=%s actual_failures=%s\n' "$label" "$unit" "$status" "$latest" "$failures"
  if rg -q "failed with result 'oom-kill'|killed by the oom killer" -i "$work/$label-systemd.log"; then
    echo 'Scope OOM terminal, inspect the saved receipt before continuing.'
    exit 21
  fi
  if [[ "$failures" != 0 || "$latest" == "$prior" ]]; then
    echo 'Inspect this interruption or failure before attempting the first unpassed node.'
    exit 22
  fi
  if [[ "$status" != 0 && "$status" != 124 ]]; then
    echo 'Unexpected terminal status, inspect receipts.'
    exit "$status"
  fi
done
```

## `monitor-cgroup.py`

```python
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep

group = Path("/sys/fs/cgroup/user.slice/user-1001.slice/user@1001.service/app.slice") / sys.argv[1]
root = Path(sys.argv[2])
start = monotonic()
ready = False
with root.open("x", buffering=1) as stream:
    while monotonic() - start < 320:
        row = {"s": round(monotonic() - start, 2),
               "at": datetime.now(timezone.utc).isoformat()}
        try:
            row.update({key: (group / key).read_text().strip()
                        for key in ("memory.current", "memory.peak", "memory.max", "memory.swap.max",
                                    "memory.swap.peak")})
            row["events"] = dict((name, int(value)) for name,value in
                                 map(str.split, (group / "memory.events").read_text().splitlines()))
        except FileNotFoundError:
            if ready:
                row["state"] = "cgroup_removed"
                stream.write(json.dumps(row) + "\n")
                break
        else:
            ready = True
            stream.write(json.dumps(row) + "\n")
        sleep(0.75)
```

## `verify-checkpoints.py`

```python
import argparse
import csv
import hashlib
import json
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("baseline")
parser.add_argument("ledger", type=Path)
parser.add_argument("--terminal-receipt", type=Path)
args = parser.parse_args()
repo = Path.cwd()
tree = subprocess.check_output(["git", "ls-tree", "-l", "-r", "-z", args.baseline])
for line in tree.split(b"\0"):
    if not line:
        continue
    fields, name = line.split(b"\t", 1)
    mode, kind, object_id, length = fields.split()
    current = (repo / name.decode()).read_bytes()
    assert len(current) == int(length) and kind == b"blob"
    assert hashlib.sha1(f"blob {len(current)}\0".encode() + current).hexdigest() == object_id.decode(), name

suite_file = args.ledger / "suite.json"
suite = json.loads(suite_file.read_bytes())
nodes = suite["nodes"]
size = len(nodes)
assert size
assert len(set(nodes)) == size
files = sorted({node.split("::", 1)[0] for node in nodes})
expected = sorted(str(path) for path in Path("tests").glob("test_*.py"))
assert files == expected
passes = set()
attempts = []
records = {}
for attempt in sorted(args.ledger.glob("attempt-*")):
    scheduled = attempt / "batch.json"
    if not scheduled.is_file():
        continue
    planned = json.loads(scheduled.read_bytes())
    next_in_order = [node for node in nodes if node not in passes]
    assert planned == next_in_order[:len(planned)], scheduled
    event_source = attempt / "events.jsonl"
    raw = event_source.read_bytes() if event_source.is_file() else b""
    lines = raw.splitlines(keepends=True)
    events = [json.loads(line) for line in lines if line.endswith(b"\n")]
    assert [node for node,_ in events] == planned[:len(events)], attempt
    counts = Counter()
    for node, state in events:
        assert node not in passes and state in {"PASSED", "NOT_PASSED"}
        if state == "PASSED":
            passes.add(node)
        records[node] = state
        counts[state] += 1
    attempts.append({
        "attempt": attempt.name,
        "selected": len(planned),
        "recorded": len(events),
        "passed": counts["PASSED"],
        "not_passed": counts["NOT_PASSED"],
        "batch_sha256": hashlib.sha256(scheduled.read_bytes()).hexdigest(),
        "events_sha256": hashlib.sha256(raw).hexdigest(),
        "records": events,
    })
by_file = defaultdict(Counter)
for node in nodes:
    file = node.split("::",1)[0]
    by_file[file][records.get(node, "PENDING")] += 1
result = {
    "baseline": args.baseline, "suite_sha256": hashlib.sha256(suite_file.read_bytes()).hexdigest(),
    "suite_identity": {key:value for key,value in suite.items() if key != "nodes"},
    "collected": size, "test_modules": len(files), "passed": len(passes),
    "not_passed": sum(state=="NOT_PASSED" for state in records.values()),
    "missing": size-len(records), "first_unpassed": next((node for node in nodes if node not in passes),None),
    "attempts": attempts, "by_file": dict(by_file),
}
if args.terminal_receipt:
    assert len(passes) == size and result["not_passed"] == result["missing"] == 0
    assert json.loads((args.ledger / "summary.json").read_bytes())["complete"] is True
    assert not args.terminal_receipt.exists()
    args.terminal_receipt.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
else:
    result["attempts"] = [{k:v for k,v in value.items() if k!="records"} for value in attempts]
    result.pop("by_file")
    print(json.dumps(result,ensure_ascii=False,indent=2))
```
