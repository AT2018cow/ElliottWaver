# ElliottWaver 产品路线图

目标是输入一只个股或一个指数，得到按艾略特波浪规则生成、能逐项复核的收盘分析。报告说明起浪点、主选与备选、各自的规则依据，以及哪些价位会改变判断。日用首版覆盖沪深个股及已接入的沪深京指数，以规则正确、数据可靠和报告可读为发布条件。事件概率是独立研究项。

**首次分析提速 · 已完成初筛。** [区间规则移植收益不足，停止该路线](reviews/2026-12-29-rust-feasibility.md) · [最小 Rust 可行性试验与止损条件](ENGINE_PERFORMANCE_FEASIBILITY_PLAN.md)。[第二轮 Python 筛查和日线复用审查](PYTHON_PERFORMANCE_ROUND_TWO.md)已结束。保留完整日线计算，不引入 Rust 或新的搜索策略。

**[1.5.1 发布候选](reviews/v1.5.1-release-validation.md) · 日常分析提速。** [执行和验收记录](reviews/analysis-performance-implementation.md) · [性能实测](reviews/2026-12-28-analysis-performance.md) · [七批实施与验收方案](ANALYSIS_PERFORMANCE_IMPLEMENTATION_PLAN.md) · [复制 Goal](ANALYSIS_PERFORMANCE_IMPLEMENTATION_PLAN.md#goal)。以 v1.5.0 为基线，分别衡量首次分析、盘中重复查看、新增分时栏、首项可读和整批完成的等待时间，逐项验证搜索、证据与发行行为一致。

**[1.5.0 已发布](../CHANGELOG.md#release-150)。** 功能与 1.4.0 相同。 [发布验收](reviews/v1.4.0-release-validation.md) · [实施与验收](reviews/wave-decision-evidence-implementation.md) ·  [当前浪段、数浪分歧与跨日验证实施方案](WAVE_DECISION_EVIDENCE_IMPLEMENTATION_PLAN.md)以 v1.3.0 为基线，分别解释[原主选为何领先](WAVE_DECISION_EVIDENCE_IMPLEMENTATION_PLAN.md#lead)和当前还能沿用哪套数法。核实争议子浪，区分单项、前批与解释演化，统一[单指数与多指数报告](WAVE_DECISION_EVIDENCE_IMPLEMENTATION_PLAN.md#board)，用中美指数历史检验 5 日及 20 日结果。[轻量报告与自动清理](WAVE_DECISION_EVIDENCE_IMPLEMENTATION_PLAN.md#storage)改为按需出图，默认只留最近 5 个交易日的日用报告，跨日分析与 20 日核销继续使用历史记录。[A–G 的 Goal 指令](WAVE_DECISION_EVIDENCE_IMPLEMENTATION_PLAN.md#goal)。

**1.3.0 已发布。** [使用方法](USER_GUIDE.md#multi-index) · [实施记录](reviews/multi-index-implementation.md) · [多指数分析与自包含报告实施及验收方案](MULTI_INDEX_ANALYSIS_IMPLEMENTATION_PLAN.md)覆盖自选和分组、按市场自动分析、浪型优先的全名单总览、卡片和详情、逐次对比、增量更新及跨指数关联分析。附[历史验收样本](MULTI_INDEX_ANALYSIS_IMPLEMENTATION_PLAN.md#history)和[可直接复制的 Goal 指令](MULTI_INDEX_ANALYSIS_IMPLEMENTATION_PLAN.md#goal)。

针对连续跟踪一个指数的用户，TD-01 至 TD-15 的下一阶段工作、实施依赖和逐项验收见[单指数中短线交易指导实施与验收方案](SINGLE_INDEX_TRADING_IMPLEMENTATION_PLAN.md)。

美股 23 小时扩展以 v1.0.1 为设计基线，1.1.0 发布离线验收覆盖的分析和研究入口。实际账户的完整周期和模型审批不在此次发布结论内。方案仍记录各自的证据要求和验收标准。[美股 23 小时交易全功能实施与验收方案](US_EQUITY_23H_IMPLEMENTATION_PLAN.md)

自 0.9.0 起，单指数日用入口默认使用经典规则。0.9.1 补充升级和读报告的说明，不改变分析引擎。旧版速度倍率、固定研究样本和前向结果不作日用门槛。 [升级速览](USER_GUIDE.md#upgrade-from-08) · [实施方案](ELLIOTT_WAVE_THEORY_COMPLETION_PLAN.md) · [日用验收 v2](protocols/elliott-wave-release-acceptance-v2.md) · [引擎约定](protocols/elliott-wave-engine-contract.md)

## 现在就能使用

在仓库根目录运行。`brief` 用中文显示主备浪型、短期目标区和改变判断的条件。下列命令只保存 JSON 文件，同时保留终端文字。省略 `--format json` 时也会生成 Markdown 与 HTML。已接通的指数支持日线和周线。

```bash
.venv/bin/elliottwaver analyze 600519
.venv/bin/elliottwaver analyze 000300.SH --timeframe 1w
.venv/bin/elliottwaver brief 600519 --format json
.venv/bin/elliottwaver brief 000300.SH --timeframe 1w --format json
```

`brief` 提供自动选窗、主备浪型、条件价和数据警告。默认日线附周线背景，长跨度请求自动选周线。可用 `history` 查旧摘要，`watchlist` 跑自选，`settle` 核对到期结果。阅读候选时同时看质量分、证据覆盖和确认／失效条件。当前没有获批的真实行情概率模型。[中文使用手册](USER_GUIDE.md) · [实现与验收状态](IMPLEMENTATION_STATUS.md)

## 日用首版的验收优先级

1. **规则符合约定。** 按浪型和阶段列出启用的硬规则、评分指南和证据要求。每条硬规则用手算正例、反例和边界值验证，覆盖涨跌镜像、等价位与影线。存在流派分歧时记录采用的口径和适用条件。
2. **端点和条件可复核。** 同一数据口径下，截取决策日的行情应复现当时的已确认端点、浪型和条件价。区分已确认与进行中端点，以及确认、硬失效和阶段退出。目标区给出计算依据。数据或结构证据不足时给出明确状态。
3. **实际入口可日用。** 用沪深个股和已接入指数的冻结日线、周线走完分析、图表和历史查询。对照单周期结果，确认报告里的每个结论都能回到相同的候选、K 线和规则。真实案例覆盖多解、缺口、跳空、失效与重新数浪。

历史回放用于检查决策时可以使用的证据，以及后续如何触发确认、退出或失效。规则变更以规范、可复算反例和回归结果为依据。以上三项达到验收标准即可收口日用版。[工程复验方法](WAVE_ANALYSIS_DESIGN.md#规则正确性验收)

## 工作清单

编号与[实施设计](WAVE_ANALYSIS_DESIGN.md)一致。表中记录各项首版能力与完成标准，概率按事件的实际留出与标注证据独立验收。

| 工作 | 用户获得什么 | 完成标准 |
| --- | --- | --- |
| A　收盘摘要与自动选窗 | 输入代码，在一页中看到分析范围、起点理由、主选、备选、各自的确认与失效条件及目标区。**首版 `elliottwaver brief` 已实现。** | 两只沪深个股和两个指数通过。每条结论可回到同一张图和同一个候选。单候选、无候选、历史不足、无目标、没有概率模型均有可读结果。 |
| B　周线背景与换窗复核 | 一次读取日线数据，同时看最近完整周和另一合理起点下的结果。**首版已接入 `brief`：周线背景、跨周期对齐、换窗复核。** | 日周结果分别等于各自单独运行的结果。换窗后方向反转、停牌缺口、未完成周、锁定锚点和短历史都有明确输出。 |
| C　逐次判断与历史查询 | 随时调出原报告，看首选为何变化、此前哪些条件已经触发。**首版已实现：`elliottwaver history`、SQLite 索引、`previous` 对比、重叠 K 线/因子修订检测、`CONFIG_CHANGED` 配置变化和 `NOT_COMPARABLE` 数据口径变化。** | 可区分新 K 线、历史数据修订和配置变化。重复运行无重复判断，事后回放与当时实际记录分开。 |
| D　事件与离线评估 | 对每个标的、时点和候选核对实际结果。**首版已实现：`scripts/evaluate_briefs.py`，支持日线/周线网格、按标的/资产类型/周期/浪型/期限分解，以及已确认拐点改写数、极值至确认 K 线数、相邻主选切换率、预测覆盖、确认延迟和搜索截断。** | 固定样本与正式入口结果一致。逐项还原分母、预测覆盖、首选切换、确认延迟、目标和失效次序、短期收盘方向。 |
| E　短期走势与候选确认概率研究 | 研究固定期限的收盘分布、确认先达和目标先达。已实现训练、校准、对照、冻结协议和模型注册。 | 独立于日用版验收。各事件按品种、周期、期限和留出证据审批。日用报告明确标识概率状态。[留出重算](reviews/2026-11-20-cn-index-probability-recheck.md) |
| F　浪型复核与结构补强 | 日用版逐条显示规则证据。可对冻结盲标案例用 AI 编写的规则复核器复算端点、影线和形态边界。证据不足保留待定。 | 逐条判断可以回到行情核对，端点与子浪证据各有状态。真实人工认可概率和一致性留作研究。[日用版验收](reviews/2026-11-19-release-preparation.md) |
| G　自选复盘与稳定运行 | 批量看自选个股和指数，查原判断、到期结果及所用模型。**首版已实现：`elliottwaver watchlist`（有限重试、有界并发、模型注册表回退）、`elliottwaver settle`（增量核销、修订版本、最初观察保留）和 `elliottwaver support-matrix`（资产/周期/事件/模型/测试/原因）。** | 单个失败不丢其他结果。重试、并发、缺数据、模型撤回与回退均通过。每个支持的功能有一份可复现的验收记录。 |

## 多浪级引擎增强

`v0.3.0` 通过 `hierarchical_v1` 配置启用逐腿结构树、日周关系、浪型亚型和多窗口复核，日用默认采用 `classic_v4`。独立复验已覆盖递归认证、历史日周关联、浪 5 精确触线和回放。11 月 20 日按完整摘要逐次计时，增强模式在沪深和美股的 p95 分别为原 `0.2.1` 的 3.34 倍和 2.34 倍。这是 `v0.3.0` 发布前的测量，下一版从发布标签重测。 [独立性能复验](reviews/2026-11-20-wave-engine-repair.md#摘要延迟) · [规则及回放复验](reviews/2026-11-21-wave-engine-followup-repair.md) · [实施计划](WAVE_ENGINE_IMPLEMENTATION_PLAN.md)

### 历史研发记录：日周增强模式的性能与证据展示

以下是 `hierarchical_v1` 增强摘要的历史工作和原完成标准。仅供复现，不是下一版经典波浪引擎的验收要求。

| 优先项 | 要做的工作 | 完成标准 |
| --- | --- | --- |
| 1. 测量并降低摘要耗时 | 用 `v0.3.0` 固定基线，分开计时主窗口、换窗、子浪搜索和日周关联。优先检查同一批 K 线在多窗间重复计算的指标和拐点，再根据实测热点优化历史父腿搜索。 | 每市场至少 30 个冻结决策，预热后各测 3 轮，公布完整摘要的 p50/p95、预算截断率和首选认证覆盖。两市场的 p95 均有可复测的改善。充足预算下合法候选召回和关键规则正反例保持通过。 |
| 2. 补齐增强模式的逐腿证据 | `v0.5.0` 已把主备浪型、短期条件和目标提到首屏，核对依据显示已验证层数与检查深度。后续可补充首个待确认浪腿、预算耗尽位置及主选变化所对应的证据。 | 进行中、缺交易日、价格口径不可比、预算截断各有可区分的表现。终端、HTML 和 JSON 的状态一致，能回到原 K 线或对应规则。 |
| 3. 复验日用全流程 | 选沪深个股和指数、美股个股和 ETF，使用同一冻结基线核对 `brief`、`watchlist`、历史报告与结算。保留拆股、缺口、未完成周和跨窗口分歧的独立用例。 | 单标的与批量分析结论一致。旧摘要和条件可验证。完整快照与物理前缀一致，触发可定位到源 K 线。 |

本轮经典波浪引擎以理论正确性、实测单指数日用流程和历史回执兼容性决定默认切换。记录实际耗时与资源占用，不以旧基线倍率、固定配对数量或预热轮次签收。 [历史基准](WAVE_ENGINE_IMPLEMENTATION_PLAN.md#独立验收门槛) · [日用切换与研究对照](ELLIOTT_WAVE_THEORY_COMPLETION_PLAN.md#日用切换与研究对照)

## 预测能力增强路线图

详细契约、字段和验收用例见[短期预测增强实施设计](PREDICTION_ENHANCEMENT_PLAN.md)。

| 编号 | 内容 | 当前状态 |
| --- | --- | --- |
| PE-1 浪阶段、信号与目标 | `project_with_gates`、条件角色、当前腿/推进方向、`AnalysisContext` 投影元数据 | 已实现；WXY X 浪、平台越界、未完成三角形和浪 3 严格退出均有独立反例 |
| PE-2 发行数据与终端 | `BriefOutlook`/`OutlookCase`/`OutlookCondition`/`OutlookEvent`、5 会话/2 周观察窗、JSON/终端/Markdown/HTML 展示 | 已实现；发行、回放和核销共用冻结交易期，终端按比较精度显示阈值 |
| PE-3 事件注册、结算与回放 | `EventSpec` 注册表、`ADVANCE_FIRST_*`/`OUTLOOK_TARGET_FIRST_*`/`CLOSE_BAND_2W_V1`、`evaluate_outlook_event`、评估网格接入 | 已实现；新事件进入 `settle`，旧报告保持原事件清单，同根双停止保留两条证据 |
| PE-4 历史实验、基线与有效样本 | 冻结协议、四组同样本对照、特征版本 4、`freeze`/`score` | 已实现；训练和评分按事件、候选位置、市场、资产、feed、复权和冻结标的筛选 |
| PE-5 概率批准、选择与发布 | 新事件模型范围、批准门槛、`forecasts_for_brief` 新事件展示 | 入口已实现；按事件和候选位置批量查询模型；前向评分校验预先封存的范围和实际发行凭证；三类历史留出均为 `INSUFFICIENT_EVIDENCE` |
| PE-6 回归、真实复验与交付 | P-01 至 P-08、终端/HTML/JSON 一致性、旧档案兼容 | 已实现；PO-01 至 PO-09 独立验收修复和 P-08 四标的全流程通过；正式前向 holdout 待外部行情 |

## 研究记录与维护

已完成的概率实验及冻结协议归档，供后续独立研究复用。统计预测使用独立留出和批准流程，实验结果用于判断该统计模型的适用范围。[开发期实验](reviews/2026-11-19-cn-index-target-accuracy.md) · [历史复验](reviews/2026-11-20-cn-index-probability-recheck.md) · [前向协议](protocols/cn-index-target-forward.md)

当前三角形采用经典 A 组口径，B 组保留作研究对照。后续规则修订记录具体模板、适用条件和独立预期。[规则决策](reviews/2026-11-18-cn-triangle-classic-v6.md)

美股日用版已完成 Alpaca 资产身份、分页、纽约会话、完整周、复权、离线入口、规则回放和自选验收；AAPL、BRK.B、SPY 的真实 SIP 小样本和 AAPL 的 IEX 样本已通过。[美股验收](reviews/2026-11-20-us-equity-acceptance.md) · [实施计划](US_EQUITY_IMPLEMENTATION_PLAN.md)

独立 Web 服务按新增使用需求另行立项。

## 小时线与分钟线

个股已有单周期盘中分析入口。新增工作覆盖沪深指数盘中行情、分段回补、精确起浪点、盘中终端简报、同日历史对比和结算。按市场、品种、周期及实际 feed 验收，实测结果登记到验收索引。 [盘中实施方案](INTRADAY_IMPLEMENTATION_PLAN.md) · [盘中验收](reviews/2026-11-23-intraday-acceptance.md) · [验收索引](reviews/README.md)
