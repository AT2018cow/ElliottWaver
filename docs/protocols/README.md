# 概率评估协议

本目录保存短期走势与候选事件的评估协议。仓库中的 JSON 固定了样本、快照 ID、决策网格、数据截止、分段和发布门槛。手册说明如何阅读评估、训练和支持矩阵结果。[离线评估与概率研究](../USER_GUIDE.md#48-离线评估与概率研究)

下一版的理论来源、规则强度和现有覆盖见[经典波浪理论覆盖台账](elliott-wave-theory-coverage.md)。阈值、证据字段、位置语法和手算预期见[引擎实现与验收约定](elliott-wave-engine-contract.md)。批次依赖和数据要求见[开发与验收方案](../ELLIOTT_WAVE_THEORY_COMPLETION_PLAN.md)。

[日用版验收 v2](elliott-wave-release-acceptance-v2.md)分别签收理论正确性和实际 CLI。原历史网格、固定盲标包及旧倍率保留给研究复现，不决定默认切换。日用复验可用预登记的非留出代表格，无需为此开启正式留出。

### 经典波浪的非留出前缀复验

[`elliott-wave-prefix-cases-v1.json`](elliott-wave-prefix-cases-v1.json)预先登记两市场日、周和 15 分钟各一路及独立 NDX 自然缺栏。前缀探针在每一截止上用物理截断和含后续**非留出**栏的输入分别经过正式简报、发布和读回，只允许物理来源身份与报告生成时间等外层记录不同。NDX 只用于验证缺口降级，不代表 SPX 的正常盘中覆盖。该探针是 X03 开发复验，不是最终安装包的日用判定。

```bash
systemd-run --user --scope --quiet -p MemoryMax=768M -p MemorySwapMax=0 -- \
  timeout -k 5s 75s env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  .venv/bin/python scripts/verify_wave_theory_prefix.py us-weekly \
  --output reports/wave-theory-validation/development/frozen-prefix/us-weekly
```

T0 的[条款协议](elliott-wave-clauses-v1.yaml)按台账分组，每个断言依次记录性质、阶段、谓词、正例、边界或反例。原文及早期版本的处置登记在同一文件。`NOT_RUN` 是封存时的初始状态，当前逐项进度见[验收台账](../reviews/2026-11-27-wave-theory-assertions.md)。[量化边界夹具](elliott-wave-boundaries-v1.json)可先用精确分数独立复算。

[历史协议](elliott-wave-history-v1.yaml)固定了基线版本、配置和样本，配套[网格封存](elliott-wave-history-grid-v1.json)记录每格截止、快照、信号栏和覆盖状态。周线格的信号栏是结束该周的日栏。已预选性能与盲标格子，后续引擎输出无需参与样本挑选。此协议使用行情的约定可用时间，模式为 `FROZEN_DATA_REPLAY`。

```bash
.venv/bin/python scripts/freeze_wave_theory_grid.py \
    --protocol docs/protocols/elliott-wave-history-v1.yaml \
    --output docs/protocols/elliott-wave-history-grid-v1.json --check
.venv/bin/python -m pytest tests/test_wave_theory_protocol.py -q
```

成对回放使用 [replay_frozen_wave_theory.py](../../scripts/replay_frozen_wave_theory.py)。先用单个开发格冒烟。`--preset development` 和 `--preset calibration` 只读对应分段，不打开留出。无论使用 `--preset performance`、`--preset historical`，还是显式指定留出格，都必须先用下文的 `seal` 封存，再在回放命令加同一个 `--seal EVIDENCE/candidate-seal.json`。回放在读取行情前核对网格、候选源码、分析配置及指数报告政策。评阅回填也带同一个封存摘要。

成对回放的两版各用独立进程和同一原始信号栏。周线同时核对最后一个日栏的原始 ID 和整个合成周栏的 ID，日线、周线、盘中分开汇总。基线核对 v0.8.0 wheel 摘要、配置和规则版本，候选核对源码和报告政策。每格写入结果，可用 `--resume` 接续并复算汇总。日用历史复验用 `--candidate-only`，逐个传事先登记的 `--slot`，不需旧 wheel，仍遵守同样的留出封存及报告读回；不能用 `--analysis-only` 替代。`--preset historical` 是全量网格研究，不是每次修复的门槛。

普通 `--resume` 只接续未完成的原始格。要重试已记录失败的某格，保留原命令和输出路径，加上 `--resume --retry-slot SLOT_KEY`。多个格逐一传 `--retry-slot`。如需不同的诊断时限，另传 `--retry-timeout-seconds`，不要修改原 `--timeout-seconds`。原始结果和时限不会被覆盖，诊断尝试另记 ID、原收据摘要和限额。被中断或结果未写入的尝试保持未完成。重试成功计入诊断恢复覆盖，不计入原 P95 性能样本。

有限域搜索的工程对照可以用 [verify_wave_theory_search_cache.py](../../scripts/verify_wave_theory_search_cache.py) 对已登记的非留出日线格顺序运行有、无区间留存的分析。桥接域由 `--bridge` 固定并随结果保存。两边必须都搜完指定域且完整业务结果一致才能对该域签收。达到保留上限的对照仍归档，但不能用来证明穷尽。这个命令不运行旧版、不决定日用签收。[X02 验收与结果](../reviews/2026-11-27-wave-theory-implementation.md#x02-有限域枚举与长窗缓存)

旧性能专项 `--preset performance` 仍按 v1 做冷启动和三轮预热后测量。超时、输入不匹配、搜索受限、证据降级和缺次不计为有效配对，原因与完整分母照常保留。`p95_gate` 只描述该专项，`release_gate: NOT_EVALUATED` 表示命令没有签收日用版。完成诊断但旧倍率未达标时，默认仍正常退出。要复现旧基准的失败退出码，显式加 `--require-legacy-p95`。日用绝对耗时由实际单代码入口测量，不从该对照反推。

本机按实测可用内存设置临时用户作用域。常规冒烟可先用 768 MiB，较大历史窗口诊断可独立用 2 GiB。两类均单独运行，作用域内不使用 Swap，并在结束后记录峰值和 OOM 计数。下例只打开开发格，`CANDIDATE.yaml` 明确选择 `classical_v1`，不改默认配置。进行成对研究时移除 `--candidate-only`，加上 `--wheel` 和已校验的 `--wheel-sha256`。

```bash
systemd-run --user --scope --quiet -p MemoryMax=768M -p MemorySwapMax=0 -- \
  timeout -k 5s 95s .venv/bin/python scripts/replay_frozen_wave_theory.py \
  --protocol docs/protocols/elliott-wave-history-v1.yaml \
  --grid docs/protocols/elliott-wave-history-grid-v1.json \
  --candidate-only --candidate-config CANDIDATE.yaml \
  --slot cn_daily/1d/2025-10-09/session_close --timeout-seconds 40 \
  --out .cache/theory-replay/cn-development.json
```

经典路径的概率研究协议须明确组合 `settings.analysis.engine_profile: classical_v1` 和 `feature_version: "6"`。旧引擎继续用 v2–v5。两者的评估清单、模型及待验的冻结候选不能混用。经典模型要经过同规则、同配置的正式前向留出。对指数事件还要核验该指数通过的概率分箱。现阶段没有获批的 v6 行情模型。

### 旧预案的跨版本核销

[迁移探针](../../scripts/probe_index_plan_migration.py)先由旧 wheel 发行预案与盘中回执，再由候选 wheel 从仓库外导入和核验。它使用合成行情及模拟收件时钟，不是自然前向证据。两次必须用同一个新的私有工件目录，脚本会核对实际导入路径并记录 wheel 摘要。

```bash
project=$PWD
old_wheel=$project/dist/v0.8.0/elliottwaver-0.8.0-py3-none-any.whl
new_wheel=/absolute/path/to/candidate.whl
evidence=$project/reports/wave-theory-validation/development/wheel-migration-new
(
  cd /tmp &&
  PYTHONPATH="$old_wheel" "$project/.venv/bin/python" \
    "$project/scripts/probe_index_plan_migration.py" issue-old "$evidence" --wheel "$old_wheel" &&
  PYTHONPATH="$new_wheel" "$project/.venv/bin/python" \
    "$project/scripts/probe_index_plan_migration.py" verify-new "$evidence" --wheel "$new_wheel"
)
```

核对 `issue-old.json` 和 `verify-new.json`，并保留两版回执、行情和结算账本。未触发旧预案只应有一次政策取消。先按旧条款触发的预案应继续按原持有期结算。旧盘中回执只可用于原发行且完整条款相同的计划。

### 经典波浪的独立读图包

[OHLC 独立读图入口](../../scripts/wave_theory_blind.py)支持日用代表格和 v1 预选的研究图。工具直接使用源快照，不从简报、模型或结构候选抽题。每张图显示封存窗内的线性价格、报价精度、栏号及 OHLC，按原始信号栏截断。缺栏、前缀变化或源身份不符会中止整包。市场、真实日期、快照和原始栏 ID 只保留在组织者的 `receipt.private.json`，只把匿名评阅材料交给复核者。

日用读图在看候选输出前登记样本和理由。对已在网格中、没有前缀缺栏的开发或校订日线/15 分钟源格，重复传 `--day-use-slot` 即可，不要求每组 5 张或 v1 的跑分前缀长度。回执用 `DAY_USE_REVIEW` 区分此路径。最后把复核结果与最终候选、同组格的报告和差异归因一并入档。以下格仅作命令示例，实际以预登记为准。

```bash
.venv/bin/python scripts/wave_theory_blind.py export \
  --protocol docs/protocols/elliott-wave-history-v1.yaml \
  --grid docs/protocols/elliott-wave-history-grid-v1.json \
  --day-use-slot cn_daily/1d/2025-10-09/session_close --out EVIDENCE/day-use-packet
```

`--development-slot` 留给开发冒烟。只有运行 v1 正式留出研究才使用以下流程，先封存当前候选源码、计算配置、指数报告政策和已登记网格。实际留出结果和独立评阅包使用同一份封存文件。

```bash
.venv/bin/python scripts/wave_theory_blind.py seal \
  --protocol docs/protocols/elliott-wave-history-v1.yaml \
  --grid docs/protocols/elliott-wave-history-grid-v1.json \
  --candidate-config CANDIDATE.yaml --out EVIDENCE/candidate-seal.json
.venv/bin/python scripts/wave_theory_blind.py export \
  --protocol docs/protocols/elliott-wave-history-v1.yaml \
  --grid docs/protocols/elliott-wave-history-grid-v1.json \
  --candidate-config CANDIDATE.yaml --seal EVIDENCE/candidate-seal.json \
  --out EVIDENCE/blind-packet
```

评阅者打开 `review/index.html`，另存 `labels-template.json` 到原始材料目录之外。只看随包行情，不看引擎输出或未来走势。每个案例填 `REVIEWED` 或 `ABSTAIN`。已读图案例应有一套 `PRIMARY`，也可有多个 `ALTERNATE`。每套数法填 `pattern`、`degree`、`stage` 和按栏号递增的 `endpoints`。端点形如 `{"bar": 18, "side": "HIGH", "label": "3"}`。阶段用 `COMPLETE`、`DEVELOPING` 或 `UNDETERMINED`，不确定浪级可填 `UNKNOWN`。弃权保留理由和空数法，不从分母移除。逐位复核者用不同的 `reviewer` 代号分别保存文件。

```bash
.venv/bin/python scripts/wave_theory_blind.py check-labels \
  --packet EVIDENCE/blind-packet --labels EVIDENCE/reviewer-a.json \
  --out EVIDENCE/reviewer-a-verified.json
```

校验回执、实际交付文件和提交的案例，确认端点属于可见原始栏。日用读图将 `--packet` 换为实际导出的 `day-use-packet`。输出 `LABELS_RECORDED_NOT_SCORED`，只证明材料和填写格式可追溯，不证明复核独立性、数浪正确性、识别命中率或通过发布。须等评阅者交回后再与对应候选比较。开发冒烟、日用复核与正式留出分开保存。

读取正式留出结果后再改源码或计算配置，须另登记未开封的留出窗。不能在原留出格上另写一个新封存文件后重用原结果。

## `wave-engine-acceptance-v1*.json`

多浪级高级引擎的结构验收协议。CN 与美股各自有 `classic_v4` 和 `hierarchical_v1` 两个版本，样本和截止网格相同，`events` 为空，仅用于结构/覆盖/性能对照。高级配置示例见仓库根目录 `config.advanced.example.yaml`。[首版验收](../reviews/2026-11-20-wave-engine-acceptance.md)

## `wave-engine-variant-fixtures.json`

WE-3 亚型正式入口的冻结合成快照清单，覆盖平台三变体、阻挡三角形、截短第五浪、收缩/引导/终结楔形和 WXY 双重三浪。快照由 `scripts/make_variant_fixtures.py` 重新生成；正式入口验收使用仓库根目录 `config.variant.example.yaml`（额外含 `8.0` 父级尺度、`beam_width=1024`、`max_bridge_intervals=21`）。`leading_diagonal` 记录显式 `anchor`，使父推动和楔形同时进入搜索域。逐亚型结果见[独立验收清单](../reviews/2026-11-20-wave-engine-independent-acceptance.md)，回归测试为 `tests/test_variant_fixtures_end_to_end.py`；楔形内部 3-3-3-3-3/5-3-5-3-5 由 `tests/test_hierarchical_engine.py` 覆盖。

## `cn-probability-release-2026.json`

30 只沪深个股和 7 个指数的独立发布验证。分别训练个股和指数的日线事件模型，使用 2026 年留出期。发布门槛沿用前序协议。[范围、分段与复现](cn-probability-release-2026.md)

指数 20 日目标先达已完成开发期重新校准和参数冻结。后续在固定新数据上验证。[冻结候选与前向验证流程](cn-index-target-forward.md)

V3 目标几何与滚动校准使用[七指数开发协议](cn-index-target-v3-2023-2025.json)重放 2023–2025。四组对照与失效审计见[开发期验收](../reviews/2026-11-19-cn-index-target-accuracy.md)。该轮没有新增独立留出，状态为研究完成、待新留出，不替换上面的 V2 冻结候选。

改进准确度的研究范围、模块契约与对照实验见[指数 20 日目标先达准确度改进计划](cn-index-target-accuracy-work-plan.md)。

## `cn-index-target-v3-2023-2025.json`

7 个沪深京指数的开发期协议，使用 `sina-index` 无复权日线、`TARGET_FIRST_20D_V1`、每周最后一个交易日和 `feature_version=3`。网格为 2023-01-01 至 2025-12-31，结果观察截止 2026-11-16；分段为训练 2023–2024、校准 2025 上半年、验证 2025 下半年。该协议只服务 A–D 四组对照和 E1/E2 回归，不作为发布审批协议。

## `cn-index-target-history-2021-2022.json`

七指数历史压力测试。2021 年训练、2022 年上半年校准、下半年评分。沿用 V3 开发协议的日线快照和发布门槛开展回放研究。[结果与复现](../reviews/2026-11-20-cn-index-probability-recheck.md#2022-年历史压力测试)

## `roadmap-repair-2026-heldout-smoke.json`

当前手册使用的端到端验证协议。茅台、平安银行、上证指数和沪深 300 使用四份日线快照。训练与校准使用 2023–2025 年数据，留出取 2026-04-01 至 2026-09-30，结果观察截止为 2026-09-30。每周采一个决策点，按交易会话计算 5／20 日结果。个股与指数分别训练。每类只有两个标的，低于发布门槛。

运行前，按 `samples[].snapshot_id` 逐个执行 `elliottwaver data inspect ID`。默认缓存位置为 `.cache/elliottwaver`，协议内的 `cache_root` 须指向快照所在的缓存目录。

部分历史协议含固定的 SHA-256 绑定，为保持证据一致性仍保留旧缓存目录 `.cache/eliotbot`。运行这些协议时，可将快照放在该目录；如已迁移到新目录，复制协议后修改 `cache_root` 再运行。

```bash
.venv/bin/python scripts/evaluate_briefs.py \
  --protocol docs/protocols/roadmap-repair-2026-heldout-smoke.json \
  --output-dir reports/eval
.venv/bin/python scripts/train_forecasts.py \
  --protocol docs/protocols/roadmap-repair-2026-heldout-smoke.json \
  --decisions reports/eval --output-dir reports/models
```

新环境没有原始快照时，先复制协议，再分别取数。以下起点保留了 2023 年首批决策所需的历史，`--as-of` 固定数据观察日期。

```bash
mkdir -p reports
cp docs/protocols/roadmap-repair-2026-heldout-smoke.json reports/protocol-local.json
for symbol in 600519.SH 000001.SZ 000001.SH 000300.SH; do
  .venv/bin/elliottwaver data fetch "$symbol" --timeframe 1d \
    --start 2022-01-01 --as-of 2026-09-30
done
```

按标的把每条命令输出的 `snapshot_id` 填入本地协议副本；如改过缓存路径，同步修改 `cache_root`。评估和训练都使用 `--protocol reports/protocol-local.json`。新下载的历史行情可能含供应商修订，应记录新快照和结果作为一次新评估。

## `e-expanded-2023-2025.json`

此为早期试跑协议，结果归档为探索记录。旧版明细格式需要用当前评估器重新生成才能训练。

- 样本：16 个日线标的（11 只沪深个股、5 个沪深指数）和 8 个周线标的（5 个原生周线、3 个由长历史日线派生）。
- 范围：2023-01-01 至 2025-12-31；周度决策网格 `LAST_SESSION_OF_WEEK`。
- 分割：训练 2023-01-01 至 2024-06-30；校准 2024-07-01 至 2025-03-31；留出 2025-04-01 至 2025-12-31。
- 事件：
  - 日线：`CLOSE_BAND_5D_V1`、`CLOSE_BAND_20D_V1`、`CONFIRM_FIRST_20D_V1`、`TARGET_FIRST_20D_V1`
  - 周线：`CLOSE_BAND_5W_V1`、`CLOSE_BAND_20W_V1`、`CONFIRM_FIRST_8W_V1`、`TARGET_FIRST_8W_V1`
- 发布门槛：`release` 字段，包含可靠性分档、最小分档样本/日期、可靠性容差、测试样本/日期/标的门槛、支持档覆盖率、2000 次配对块重抽样和固定 seed。

两份协议都依赖本地快照。要复现原有结果，请保留原快照；准备新样本时，使用本地协议副本记录更换后的快照 ID。

## 早期协议复跑

```bash
.venv/bin/python scripts/evaluate_briefs.py \
  --protocol docs/protocols/e-expanded-2023-2025.json \
  --output-dir reports/eval-expanded

.venv/bin/python scripts/train_forecasts.py \
  --protocol docs/protocols/e-expanded-2023-2025.json \
  --decisions reports/eval-expanded \
  --output-dir reports/models-expanded
```

评估输出 `decisions.jsonl`、`events.parquet`、`summary.json`、`manifest.json`。训练按每个独立品种与行情口径输出 `model.json`、`summary.json` 和 `manifest.json`。

## 样本边界

早期扩大样本协议包含 11 只个股和 5 个指数。本轮发布验证使用另一份冻结名单。结论的适用范围以各协议的快照、日期和样本为准。

## 短期事件的历史与前向评分

先用 `evaluate_briefs.py` 生成开发评估，再用 `train_forecasts.py freeze` 拟合指定事件和候选位置。历史留出协议使用 `HISTORICAL_HOLDOUT`，以常规回放生成留出评估，运行 `score --candidate CANDIDATE.json --holdout HOLDOUT_DIR --output-dir SCORE_DIR`。显式 `--frozen-at` 表示模拟历史切分，实际参数冻结时间保存在 `frozen_at` 字段。历史评分报告保留指标和原因，发布状态为回顾性研究。

正式前向路径使用实际冻结后的新候选。参考 `prediction-outlook-holdout-*-v1.json` 准备未来网格、标的、事件和其他规则。先运行 `seal` 保存计划。在网格规定的决策日保留正常实时 `elliottwaver brief` 生成的 `LIVE` 报告和发行快照。到期后仅填入已经取得的结果快照 ID，把协议状态改为 `SEALED_FORWARD_HOLDOUT`，再执行回放和评分。

```bash
.venv/bin/python scripts/train_forecasts.py seal \
  --candidate CANDIDATE.json --protocol PLAN.json --output SEAL.json
.venv/bin/python scripts/evaluate_briefs.py \
  --protocol PLAN.json --live-reports LIVE_REPORTS_DIR --output-dir HOLDOUT_DIR
.venv/bin/python scripts/train_forecasts.py score \
  --candidate CANDIDATE.json --holdout HOLDOUT_DIR \
  --seal SEAL.json --live-reports LIVE_REPORTS_DIR --output-dir SCORE_DIR
```

将大写占位路径替换成实际文件或目录。实时报告目录每标的、周期和决策日应只有一份指定发行，可保留同一报告的多种导出格式。带 `--offline` 或 `--as-of` 的复算会生成冻结回放报告。正式评分核对封存计划、源码身份、真实发行简报及其快照，再应用现有概率门槛。

## 单指数 ETF 执行研究

[单指数 ETF 影子协议 v1 示例](single-index-etf-shadow-template-v1.json) 保留作历史字段参考，不能直接用于新封存。示例只有两个发行时隙，参数与费用用于演示。新协议应另存文件，在首格前填好实际日历、来源、规则和比较门槛，并按下文重新生成两个指纹。一个协议只研究同一主指数及一只映射 ETF。

历史协议使用 `mode: FROZEN`，增加 `index_snapshot_id` 及 ETF 文件的 `tool_archive_sha256`。保留该研究用到的每份简报目录、每份简报对应的输入快照及拟核销的日线快照。只做指数点数核销时省略工具文件及其摘要。网格按时间标注 `DEVELOPMENT`、`CALIBRATION`、`HOLDOUT`。用 `--execution-split` 分开开发、校准和独立留出；先确定候选规则及门槛，再运行留出。观察或标签期限跨分割线的行保留在分母档案并标为剔除。

```bash
.venv/bin/python scripts/evaluate_briefs.py --protocol PROTOCOL.json \
  --output-dir OUTPUT --index-reports REPORTS --snapshot-store CACHE \
  --tool-archive TOOL.json --execution-split HOLDOUT
```

前向协议在第一发行格之前封存，保存原始 `seal.json`。从待发行配置取得分析摘要 `analysis_config_hash` 与日线指导摘要 `guidance_policy_hash`，分别对应匹配简报的 `config_hash` 和 `index_guidance.policy_hash`。盘中研究另登记 `intraday_feed` 与当时冻结的 `intraday_policy`。使用跨源触发时，保留原始父预案、15m 输入和两会话原始价格核对；评分会重验所引用的触发 bar。配置不一致的日线报告在发行网格中显示 `POLICY_MISMATCH`。指数发行用正常的 `brief` 实时入口归档。保留报告可读回执、每次的输入快照、完整日线及可用的盘中追踪报告。工具档记下每次开盘盘口、可见数量、原始 OHLC、各自接收时间及公司行为。按预登记的截止完成采集后再运行评分。改费用、配置、门槛、源码或指定依赖版本后需要新协议版本及其回执。

新协议使用待发行配置的 `Settings.index_guidance_policy_hash`。日线指导策略 v2 同时绑定 `index_guidance.daily_receipt_grace_minutes` 和 `data.delayed_access_buffer_minutes`。以下命令以 SPX 和 `config.yaml` 为例，按日常 LIVE 入口解析生效规则，只输出两个指纹，不拉行情。使用与正式发行相同的标的、配置和环境设置。为保持指纹一致，把分析覆盖项写入配置，例如子浪深度，不在发行时再用命令行临时改动。

```bash
.venv/bin/python - SPX config.yaml <<'PY'
import json
import sys
from pathlib import Path

from elliottwaver.cli.daily import daily_index_rules, with_index_feed_defaults
from elliottwaver.config import load_settings
from elliottwaver.data.router import route_symbol

instrument = route_symbol(sys.argv[1])
configured = with_index_feed_defaults(load_settings(Path(sys.argv[2])), instrument)
effective, _ = daily_index_rules(configured, instrument)
print(json.dumps({
    "analysis_config_hash": effective.computation_hash,
    "guidance_policy_hash": effective.index_guidance_policy_hash,
}, indent=2))
PY
```

把输出填入新协议，再执行封存。改变任一收件设置应另建协议，已封存协议和旧发行不改写。价格比较组 `GEOMETRY` 与完整预案一样要求覆盖整个交易会话的日栏。部分日栏即使在截止前收到且价格超过阈值，也不产生几何入场。

```bash
.venv/bin/python scripts/evaluate_briefs.py --protocol PROTOCOL.json \
  --output-dir SEAL --seal-forward-execution
.venv/bin/python scripts/evaluate_briefs.py --protocol PROTOCOL.json \
  --output-dir OUTPUT --live-reports REPORTS --snapshot-store CACHE \
  --tool-archive TOOL.json --execution-seal SEAL/seal.json
```

ETF 输入是 1.0 版 `ToolArchive` JSON。顶层包含 `mapping`、`cutoff`、`evidence` 和 `quotes`，另可声明 `actions`。三种来源类别为 `SYNTHETIC`、`FROZEN`、`RECEIVED`。每条 `quotes` 用 `quote_id`、本地 `session`、正式会话 `start_at/end_at`、最终行情 `observed_at` 及原始 `open/high/low/close` 标识。可选的 `opening_observed_at`、`bid/ask`、`opening_volume` 要取自该次开盘可得的证据；日总成交量不能填入可见开盘量。停牌或经证实不可交易时用 `tradable: false`。如可取得当日限价，提供 `lower_limit/upper_limit`。拆分用生效时刻、已知时刻和股数因子，分红用权益时刻、已知时刻、每份金额及到账时刻。拆分与同一时点的其他公司行动需要各自明确的生效顺序，无法区分顺序的档案会拒绝。费用和交易规则按生效日期排序并提供版本。时间字段带时区，价格和费用可用十进制字符串，详见 [输入契约](../../src/elliottwaver/schemas/index_execution.py)。

输出 `issuance_grid.json` 记录按时、窗口外、漏发、待到期及跨段剔除。`plans.json` 可回溯预案与指数点位，`books.json` 逐笔记录各组订单、成交、费用、权益、持仓及净值，`summary.json` 给出比较、压力和配对退出结果。`manifest.json` 记录输入、源码、依赖及产物摘要。按摘要复验账本并记录证据来源。封存文件由本地系统生成，正式留存时应一并保存预先写入的时间证据。

### 美股 23 小时影子执行

同一研究命令可读取 `kind: US_23H_SHADOW_EXECUTION`、`version: "2.0"`。`mapping.relationship` 选择 `SELF` 或 `INDEX_TO_ETF`，信号主体和执行工具各有独立的标的 ID、时段和 feed。冻结登记还包含 `tool_first_session`、`tool_last_session`、`tool_calendar_version`，以及 `clock.allowed_phases`、`clock.nav_mark`、`clock.max_quote_age_seconds`。`index_feed` 和 `index_adjustment` 在这版仍是研究协议中信号 feed 和复权的字段名，并与 `mapping` 逐项核对。常规日开盘研究仍用原 1.0 协议。

工具档案 2.0 的 `price_bars` 只装原始周期 OHLC，`book_observations` 单独保留源戳、实收、回应摘要、两侧价和各自的可见股数。买入走卖盘，卖出走买盘，两侧容量不得共用。迟到的旧报价不能给后来才可读的信号或退出指令成交。模拟延迟跳过真正有机会成交的盘口，不把无量、陈旧或停牌算作一次机会。资金、股数和权益在约定的收盘时刻冻结，迟收的原始收盘价仅给该账户截面估值。`nav` 每会话一行，`intraday_marks` 单列临时估值，缺价保留并停止该对照的统计推断。标记 `frozen_ohlc_proxy: true` 只能跑独立、无盘口的冻结价情景，不能作为前向成交证据。

2.0 用于本地影子回放，不提交订单。先封存执行协议，在采集窗口内运行 `elliottwaver data capture-us-book SPY` 并保留其 SQLite 原件。前向评分向原研究命令另传 `--quote-receipts <缓存目录>/us-sip-book.sqlite3`。工具描述档必须固定标的映射、时段、档案截止和原始价栏周期，`price_snapshot_ids` 登记 `--snapshot-store` 内原始价格快照。`book_observations` 和 `price_bars` 可留空让评估独立还原。若提供这两组值，必须与还原的全部证据一致。仅自报 `RECEIVED` 不能证明盘口可用。未提交原件时保留研究分母，但不使用档案自报的报价或收盘进入模拟。已申报但未经复核的公司行动不算已核实的账户权益。

逐次检查真正在封存后请求及发生的行情、报文摘要、时段及实际可读时钟。重复报价保留最早实收时刻。价格修订不倒改原轨迹，另列为未通过的证据。以 `quote_bin_seconds` 和 `min_quote_bin_fraction` 登记每个开放阶段的报价覆盖。完整时槽无人报价也计入分母。买卖两侧均可见的时槽才计入对应阶段的覆盖门槛。覆盖率衡量本机采样，不能证明两次采样之间没有其他可成交机会。

Alpaca 的 CTA／UTP 源自 2025 年 11 月 3 日改以股为单位，流式字段表仍有旧表述，不能据此把当前 SIP 股数乘为整手。免费夜盘的指示价和单独的 BOATS 源也不能冒充交易所 SIP。 [Alpaca 股数变更](https://docs.alpaca.markets/us/v1.1/changelog/marketdata-bid-and-ask-size-display-change) · [实时流字段](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data) · [夜盘接口及来源](https://docs.alpaca.markets/us/docs/245-trading-for-trading-api)

## 单指数盘中概率研究

[盘中 v5 前向协议模板](single-index-intraday-holdout-v5-template.json) 以一个指数为例展示字段。`feature_version: "5"` 启用有符号门槛距离、条件是否存在、比较符、价格口径、背景周期及方向、冲突和数据年龄。价格基线保留相同的价格几何和缺失标记。`samples[].source_timeframe` 与事件的分钟周期相同，五种周期各有推进先达、目标先达两项 5 根 K 线事件。沿用 V1 定义，同根歧义计为未确认成功，未知缺口及未到期结果保持待核。正式评分只采用已经收到完整 5 根输入的标签。

开发协议新增有序且不重叠的 `splits.train`、`splits.calibration`、`splits.test`，明确标出当地市场日期。按候选和卡片分别冻结，`--outlook-slot` 取 `PRIMARY`、`ALTERNATE_1` 或 `ALTERNATE_2`。测试和留出按当天的决策 bar 区分，按市场交易会话做成组重抽样。实际标签接收时刻和预定到期时刻都会用于分段。`grid.outcome_as_of` 可登记精确的带时区截止。

```bash
.venv/bin/python scripts/evaluate_briefs.py --protocol DEV.json --output-dir DEV_EVAL
.venv/bin/python -m scripts.train_forecasts freeze --protocol DEV.json \
  --decisions DEV_EVAL --output CANDIDATE.json --outlook-slot PRIMARY \
  --event OUTLOOK_TARGET_FIRST_60M_5B_V1
.venv/bin/python scripts/evaluate_briefs.py --protocol HISTORICAL.json --output-dir HISTORICAL_EVAL
.venv/bin/python -m scripts.train_forecasts score --candidate CANDIDATE.json \
  --holdout HISTORICAL_EVAL --output-dir HISTORICAL_SCORE
```

历史留出用 `HISTORICAL_HOLDOUT` 和独立日期。正式前向在新决策前先封存 `AWAITING_FORWARD_SNAPSHOT`，归档预定时段的实时简报、可核验发行回执和原输入快照。到期取得实际行情后，将同一协议改为 `SEALED_FORWARD_HOLDOUT` 并填入快照 ID。评估必须传 `--live-reports` 并实际匹配发行回执。只检查冻结行情时可改用互斥的 `--frozen-diagnostic`，生成不可用于前向评分的 `FROZEN_DIAGNOSTIC` 产物。它不能与正式前向分片混合。评分分别使用快照的行情覆盖截止和协议允许的实际接收截止。带时区的截止按时刻比较，纯日期按各市场当地交易日比较。评分验证候选、封存协议、生成源码、原卡片、回执时间和标签启用时点。最后一条留出标签可用后才可批准。可在封存协议预填 `model_expires_at`，实时简报会在实际发布时复查模型是否仍有效。

```bash
.venv/bin/python -m scripts.train_forecasts seal --candidate CANDIDATE.json \
  --protocol FORWARD.json --output SEAL.json
.venv/bin/python scripts/evaluate_briefs.py --protocol FORWARD.json \
  --output-dir FORWARD_EVAL --live-reports LIVE_REPORTS
.venv/bin/python -m scripts.train_forecasts score --candidate CANDIDATE.json \
  --holdout FORWARD_EVAL --output-dir FORWARD_SCORE --seal SEAL.json --live-reports LIVE_REPORTS
```

单指数样本用于历史诊断和策略研究。分钟模型的操作性门槛要求至少 50 个测试样本、10 个交易日及 5 个标的，并通过校准和三种基线比较。指数模型还逐个检查目标指数的留出表现，并保留该指数自己的校准分箱。简报显示的概率同时通过合并样本和该指数分箱。注册表在决策时查验标的、周期、feed、复权、卡片、批准和到期时间。模型注册和简报显示继续使用现有入口。

合成回归和冻结行情验证可在本地运行。前向质量要用真实留出期间逐次采集的资料，采集环境可以是本地主机或服务器。若专门验收 Modal 部署，另核对实际自然调度与业务发行回执。

### 美股全时段与原生指数评估网格

目标账户的前向签收使用独立的交易周协议。它不等同于安装包离线验收、事件概率留出、盘口执行研究或冻结回放。1.1.0 未执行这项研究。 [前向研究协议](us23h-forward.md) · [1.1.0 离线验收](../reviews/v1.1.0-release-validation.md)

全时段股票、ETF 及有独立扩展发布时段的原生指数，样本另填 `session_scope`。登记 `profile`、`instrument_id`、`feed`、`adjustment`、`nominal_delay_minutes`，并将同标的 `load_calendar(instrument, grid.start, grid.end).version` 写入 `calendar_version`。历史数据源和每份发行的原始快照均须与登记的口径一致。同一标的的常规、全时段以及不同来源回执不互用。盘中用 `EVERY_BAR`，日线用 `EVERY_SESSION`，周线用 `LAST_SESSION_OF_WEEK`。分钟步长从应有槽计算，不从有价记录计算。夜间起点按纽约交易日归属。发布边界未核的一天单列，不为它补造时槽，也不把包含该日的一周当作完整周。

全时段前向协议另外固定 `grid.receipt_grace_minutes` 和带时区的 `grid.outcome_as_of`。宽限自应有栏的名义可用时刻起算，而非自数据响应起算。迟到发行保留摘要和可读时间，未到宽限和已过宽限未发分开记录。空发行目录仍产出完整应发网格，匹配数为零不能用于前向评分。结果中的 `scoped_grid` 单列行情和发行两个分母。行情或无成交证据迟收到不能倒填。经验证确无成交的槽在可用后可覆盖仅触价标签，不能替代需要实际收盘价的槽。标签仍等满原五槽，最后证据迟到只影响标签可用时刻，不移动观察窗或到期栏。

新全时段日／周简报的长周期标签也从首次可读后尚未开场的完整周期开始。用实际可读时刻复核冻结日期时，不替一个已经开场的发行窗换期。结果快照缺少可比复权见证时，保留已验证的原发行，价格结果单列待核。

训练和评分把常规、全时段股票／ETF 以及原生扩展指数分别建组。全时段候选另绑定每个代码的独立资产身份及名义延迟，不能借用常规模型。分割边界和前向封存按首个尚未开场的交易会话检查，例如周一交易日的样本从周日夜盘归入周一。标签成熟跨到下一分割的夜盘开场时不得计入前一段。新口径在完成各阶段独立留出及分箱验收前不发布概率。

同一个开发研究包含多口径时，`train_forecasts.py freeze` 可加 `--session-profile nyse-arca-23h-v1 --nominal-delay-minutes 20` 选择准确队列。常规队列用 `--session-profile regular`，原生 VIX 队列用 `--session-profile cboe-vix-spot-v6`。开发集上的校准结果是研究证据，不是可注册批准。

评分从信号栏的实际起止区间归属阶段，不用简报可读时间所在的阶段。股票盘中分夜盘、盘前、常规和盘后，原生 VIX 分全球与常规发布时段，日和周按各自完整周期。`phase_holdout` 按标的和阶段保留分母、校准、基线改善区间、支持档和不足原因。零样本阶段也保留。VIX 原生发布口径是单指数研究，不用其他指数或 ETF 凑标的数，仍须通过时间留出、分箱和基线改进门槛。留出封存核对真实开场时刻，登记时间必须晚于精确的 `holdout_cutoff_at`，不允许用审批日覆盖前一晚的夜盘。服务时同时核对总体与该标的、该阶段的分箱；相邻阶段、别的标的和常规模型不能补证。此处的工程及合成验收不代表已取得真实模型批准。

### 美股全时段理论回放与匿名盲标

新理论网格使用 `protocol_version: "2"`。保留 v1 协议的基线、切分和性能登记，并为每个样本增加 `asset_type`。全时段样本另加 `session_scope.profile`、`instrument_id`、`nominal_delay_minutes` 和 `calendar_version`。最后一项取 `load_calendar(instrument, development[0], holdout[1]).version`，这是**已登记研究区间**的日历摘要，不一定等于原快照较长区间的摘要。常规样本不填 `session_scope`，不会借用全时段日历。原有 v1 固定网格、摘要与档案仍可读。

`freeze_wave_theory_grid.py` 对盘中每个阶段登记第二栏和倒数第二栏，若两者重合只登记一次。统一用纽约交易日，周日夜盘可属于周一。日栏和完整周各自登记。缺栏、未到可用时刻、已核无成交和日历未核分别留证。合订周核对原始日栏及最后一条日线见证。回放按冻结栏的原始 ID 和截止裁剪，`phase_coverage` 保留各阶段的网格分母。旧基线 wheel 无法解析新口径时标为不可配对；可以同一候选版本在相同市场时钟下分别分析常规与全时段，不能把不同价格坐标或不可用样本强行当成配对。

```bash
.venv/bin/python scripts/freeze_wave_theory_grid.py --protocol "$PROTOCOL" --output "$GRID"
.venv/bin/python scripts/verify_wave_theory_prefix.py --protocol "$PROTOCOL" --grid "$GRID" \
  --scoped-slot "$DEVELOPMENT_SLOT" --output reports/scoped-prefix
```

用 `compare_search_usability.py` 比较搜索预算时，注册的 `source.session_scope.calendar_version` 绑定**源快照**的日历摘要，并明确 `signal_phase`、`signal_bar_id`、`prepared_start`、`request.bar_end_at`。全时段日线的缓存旁注按标的、来源、资产 ID、时段版本及延迟分开，不影响预案或概率。

盲标 JSON 模板不包含真实日期时间、标的、输入哈希、未来价格或引擎候选。价格表保留相对会话、阶段、栏时长和空档。对外只提供 `review/`，其同级私有回执留在研究者手中。正式留出仍须先使用 `wave_theory_blind.py seal`。对同一个价格区间重新导出的匿名编号可以不同，导入仍识别原案例并在原切分去重。重复标注冲突和跨切分复用会拒绝。训练及一致性报告按标的、口径、周期、阶段和来源分组。识别认可和价格事件概率分开登记，合成夹具不会授予任何真实批准。

<a id="wave-history"></a>

## 当前浪段的冻结历史研究（1.4.0 开发版）

[事前登记](wave-decision-evidence-v1.json)和[实施记录](../reviews/wave-decision-evidence-implementation.md)使用同一套只读行情。每个标的每月前五个交易日各决定一次。按月重启解释链，核销用随后完整的 5 或 20 个交易日。20 日趋势对照取判断日收盘与 20 个交易日前收盘的差值方向。立场不明、同栏、缺证、未定义及跨段剔除分别计数。先达方向按判断日收盘上下各一个 ATR 首触核对，到期收盘另按严格超出边界核对。

| 标识 | 含义 |
| --- | --- |
| R0 | 1.3.0 结构首选及原条件。早已退出的阶段只用于基线比较 |
| R1、R2 | 复核当前可用性，再加入代表之间的分歧 |
| R3、R4 | 依次加入截止内能取得的定向子证和同月相邻日演化 |
| P | 同日价格方向对照，不给它虚构波浪事件 |
| R3_daily_weekly | 关闭盘中补证的同一格对照，不增加市场分母 |

具备登记原件和本地验收目录后，在项目根使用[有界执行函数](../WAVE_DECISION_EVIDENCE_IMPLEMENTATION_PLAN.md#105-运行命令约定)。判断封存后再打开后续行情。分段重跑与合并跑共用日历边界，后续证据越过下一段起点也要剔除。月块重采样保留尾月，少于三个有效块不给区间。

```bash
wave_run=reports/audit-evidence/wave-decision-evidence/run-001
run_wave_evidence_step 7200 .venv/bin/python -m scripts.evaluate_wave_decision_evidence freeze --run "$wave_run" --resume
run_wave_evidence_step 600 .venv/bin/python -m scripts.evaluate_wave_decision_evidence score --run "$wave_run"
for split in development validation evaluation; do
    run_wave_evidence_step 600 .venv/bin/python -m scripts.evaluate_wave_decision_evidence score --run "$wave_run" --split "$split" || break
done
run_wave_evidence_step 600 .venv/bin/python -m scripts.evaluate_wave_decision_evidence check --run "$wave_run"
run_wave_evidence_step 180 .venv/bin/python -m scripts.evaluate_wave_decision_evidence show --run "$wave_run" --symbol SPX --horizon 5 --event advance_first
```

`show` 读取评分目录，省略 `--event` 查看全部事件。可选 `advance_first`（推进）、`wave4_target_first`（第 4 浪结束后的目标）、`disagreement`（争议后果）、`close_plus_minus_atr`（方向先达）及 `close_band`（到期收盘）。`--symbol` 也接受市场 `CN`、`US` 或剔除一个指数的口径，如 `without-SPX`。逐格记录在 `rows.json`，分层、首次假设、配对及区间在 `metrics.json`，手算窗口在 `oracle.json`。已见样本、无配对和观察未定的统计不能成为新模型审批依据。
