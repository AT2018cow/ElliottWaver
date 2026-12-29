# 科创 50 首次分时分析 · Rust 可行性筛选

2026-12-29，基线 `74ffdd7`，[试验方案](../ENGINE_PERFORMANCE_FEASIBILITY_PLAN.md)。**停止单独移植区间规则计算。** 在这个样本上，即使免去未命中路径里除严格实例校验以外的所有工作，按实测估算仍达不到预先登记的最低收益。未编写业务 Rust 原型，未测 Rust 对 Python 的实际加速比。结论不外推到完整搜索引擎。

## 实测与取舍

离线冻结 `S1-cn-intraday`，从独立进程启动到 `measure` 返回约 42.19 秒，含读取、正式报告回读与诊断导出，是可读时间的保守上界。核心调用 39.85 秒，CPU 39.41 秒。最低收益取 3 秒和 15% 的较大者，分别按全程和核心计算为 6.33、5.98 秒。启动计时还包含入口准备，未计网络。主分析 12.75 秒、60 分钟背景 3.16 秒、关联 13.97 秒、两次换窗分析合计 7.86 秒。区间规则嵌套在上述阶段中，不能另加。

在另一次独立进程中仅插入计数和计时。全程 40.31 秒，核心 38.24 秒。两个进程均用空计算缓存，均为 Python 原版，不能把差值当作收益。

| 范围 | 次数 | 秒 |
|---|---:|---:|
| SearchBudget.interval_rules 命中既有区间规则 | 28,378 | 0.297 |
| 同一入口未命中 | 60,157 | 7.519 |
| 其中 check_pattern | 60,157 | 5.637 |
| 其中 RuleResult 构造与校验 | 242,388 | 1.827 |

- 选定边界为 [match_interval 调用的区间规则](../../src/elliottwaver/engine/hierarchical.py#L709)。命中不执行规则计算。未命中总时间减去必须保留的 RuleResult 构造校验约 5.692 秒，占剖析核心的 14.88%。这还包括缓存键、变体、证据组装等 Python 工作。只看 check_pattern 扣除构造校验约 3.810 秒，占剖析核心约 10%。两种估计是包含关系。
- 粗估即便把 5.692 秒全部消除，启动到返回也仍约 36.50 秒。真实批量接口还需传参和回写。单次剖析存在扰动，14.88% 与 15% 很接近，不将两者差距视为统计证据。实际可迁移的几何部分更小。按方案终止，未换题，未进入三对计时、日线和后续验收。
- 使用 Python 正式读取器复核两次结果，事实摘要完全一致，含简报、分析、展示前有序池、信号与背景。两次均为 SEARCH_LIMITED。原始栏按名义可用字段 available_at 与结束时间筛到 2026-09-01 06:45 UTC，实际覆盖区间内网格 1,135/1,135，缺口 0，60 分钟背景截止 06:00 UTC。此为冻结复盘，无真实收件或交易准确率结论。
- 最多约 13 MiB 工作目录，进程 RSS 峰值约 313 MiB（基线），3 GiB 隔离组，0 超时、0 失败。安装工具另计，用户目录 rustc 1.75.0 及私有依赖约 470 MiB，已验证可执行文件和 ctypes 加载。系统 sudo 安装因需要密码未执行。未安装 Cargo 或修改系统包。

## 本地证据与复现

`reports/audit-evidence/rust-feasibility/run-001/` 留有环境和快照摘要、尝试账本、两份结果、计数、校验和及小型计时脚本。时间起点见 start。未保存原始输入副本、临时输出或计算缓存。复现时在同一工作区使用[线程设置](../ANALYSIS_PERFORMANCE_IMPLEMENTATION_PLAN.md)第 6 节，清空继承的 PYTHONPATH 后执行以下命令。先确认试验计划文件摘要与 seal.json 一致。封存环境与当前环境不符时应单独登记。

```bash
set -e
export OLD="$PWD/reports/audit-evidence/analysis-performance/run-001"
SRC="$PWD/reports/audit-evidence/rust-feasibility/run-001"
export R=$(mktemp -d "$PWD/reports/audit-evidence/rust-feasibility/recheck-XXXXXX")
export PY="$PWD/.venv/bin/python" PYTHONDONTWRITEBYTECODE=1
git archive 74ffdd7 src scripts | tar xf - -C "$R"
cp "$SRC"/{case,supervise,probe,raw}.py "$SRC/seal.json" "$R/"
cd "$R"
export TMPDIR="$R" HOME="$R" PYTHONPATH="$R/src:$R:$R/scripts"
"$PY" -c 'import time; print(time.monotonic())' > start
for mode in A profile; do
  systemd-run --user --scope --quiet -p MemoryMax=3G -p MemorySwapMax=0 -- timeout -k 5s 100s prlimit --as=2684354560 --fsize=67108864 -- "$PY" supervise.py "$mode"
  if test "$mode" = A; then cp A/result.json a-result.json; fi
done
"$PY" raw.py
```

下一步建议暂缓对这个函数的投入。若另行研究更大的搜索边界，先以本轮数据说明覆盖哪些额外工作、如何保留预算与每条失败证据，再单独评估成本。本轮未授权该项开发。
