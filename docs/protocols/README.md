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
