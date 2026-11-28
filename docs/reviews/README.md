# 代码验收记录

验收记录只描述所列基线和源码指纹对应的改动。测试通过、问题记录、修复完成和统计有效性分别记录，不能相互替代。

按用途查找本地生成的验证、实验和研究产物，请看[报告目录说明](../../reports/README.md)。本索引按日期查找 Git 中保留的验收结论和复现条件。

提交引用约定：记录不保存提交哈希。`vX.Y.Z` 指对应发布标签；“YYYY-MM-DD 的‘提交标题’”指该日期下标题完全匹配的提交，可用 `git log --all --grep='提交标题' --fixed-strings` 定位。仓库初始提交用 `git rev-list --max-parents=0 HEAD` 定位。

2026-11-22 项目更名为 ElliottWaver：当前包名为 `elliottwaver`，CLI 为 `elliottwaver`。更名前的验收记录已按新名称统一改写路径和命令；`reviewed_file_sha256` 仍记录评审时的内容，源码改名后不再与当前文件逐字对应。

A 股三角形子浪对照已完成固定样本试跑。后续实施与复验见[试跑复核与下一步](2026-11-18-cn-triangle-experiment-followup.md)。

| 日期 | 范围 | 结论 | 证据 |
| --- | --- | --- | --- |
| 2026-11-29 | 0.9.0 正式发布复验 | 1,687 项离线用例通过，最终 wheel、单代码、冻结行情及旧预案迁移复验。 | [发布复验](2026-11-29-v090-release-verification.md) |
| 2026-11-28 | 0.9.0 经典规则第二轮独立审查 | 修复七项行情接收、会话和覆盖边界问题。 | [修复与复验](2026-11-28-wave-theory-boundary-repair.md) |
| 2026-11-28 | 0.9.0 经典数浪独立代码审查 | 区间漏证、缺栏硬规则、短 C 显示和跨周期父位共 4 项 P2 已修复并定向复验。 | [独立审查与复现](2026-11-28-wave-theory-independent-review.md) · [修复复验](2026-11-28-wave-theory-independent-review.md#修复复验) |
| 2026-11-27 | v0.8.0 经典波浪理论开发基线 | 首轮全量 744 项通过，复查定向 206 项通过。详细列出 15 项基线检查及科创 50、SPX 冻结样本。 | [现版判例与复现](2026-11-27-wave-theory-baseline.md) · [下一版开发与验收方案](../ELLIOTT_WAVE_THEORY_COMPLETION_PLAN.md) |
| 2026-11-27 起 | 经典波浪补全 T0–T6 | 120 条适用断言完成签收，旧速度倍率仅作研究。 | [实施与验收记录](2026-11-27-wave-theory-implementation.md) · [逐条签收](2026-11-27-wave-theory-assertions.md) · [日用验收 v2](../protocols/elliott-wave-release-acceptance-v2.md) |
| 2026-11-28 | 经典波浪 T6 候选验收 | 1,656 个离线用例通过，候选包复验中美日周及盘中、独立 OHLC 和旧预案迁移。对应后续独立审查修复前的候选。 | [候选验收记录](2026-11-28-wave-theory-release-audit.md) |
| 2026-11-25 | 单指数中短线 CLI，A 至 E 批整体验收 | 冻结行情上的常规简报与到期核销通过。首次验收复现 2 项 P1、2 项 P2，四项均已修复并复验。 | [五批结果与复现条件](2026-11-25-single-index-a-to-e-acceptance.md) · [修复复验](2026-11-25-single-index-a-to-e-acceptance.md#修复复验) |
| 2026-11-25 | 单指数交易指导 D 批 TD-04、06、14 | ETF 账本与退出公式完成手算复验。真实冻结报价用于核对入口和证据分界，前向留待实际采集。 | [实施与复验](2026-11-25-single-index-trading-batch-d.md) |
| 2026-11-25 | 单指数交易指导 E 批 TD-15 | 五种分钟周期的事件训练、留出评分及注册表入口接通，单指数历史回放保留证据不足。 | [实施与复验](2026-11-25-single-index-trading-batch-e.md) |
| 2026-11-25 | 单指数 D 批审查修复 | 发行封存、分段隔离、成交时序、估值与前向凭据 | [复验记录](2026-11-25-single-index-batch-d-review-repair.md) |
| 2026-11-25 | 单指数交易指导 C 批 TD-11、12、13 | 盘中触发、背景及持有期事件完成本地复验。真实冻结行情对照覆盖固定参照及主指数条件一致性。 | [实施与复验](2026-11-25-single-index-trading-batch-c.md) |
| 2026-11-24 | 单指数 A、B 批联合审查 | 修复并定向复验 10 项审查问题。 | [修复记录](2026-11-24-single-index-ab-review-repair.md) |
| 2026-11-24 | 单指数交易指导 B 批 TD-03、07–10 | 短线与波段预案、点位结算、换浪及提醒完成本地复验。 | [实施与复验](2026-11-24-single-index-trading-batch-b.md) |
| 2026-11-24 | 单指数交易指导首批 TD-01、TD-02、TD-05 | 增加实时简报发行回执，修复乱序行情可用性，支持矩阵按回执与注册表核对。 | [实施与复验](2026-11-24-single-index-trading-first-batch.md) |
| 2026-11-24 | v0.7.0 股票交易决策能力 | 604 项测试通过，6 份真实冻结快照复跑。复现发行时点、乱序行情和支持矩阵问题。中短线补充核对目标期限、拐点延迟及盘中训练标签，给出单指数接入设计和宽基参照实例。 | [审查与验收建议](2026-11-24-trading-decision-audit.md) · [中短线补充](2026-11-24-trading-decision-audit.md#中短线交易补充审查) · [单指数接入](2026-11-24-trading-decision-audit.md#单指数模式如何接入市场背景) |
| 2026-11-24 | 盘中代码审查 CR-01 至 CR-09 修复 | 九项均完成修复。原反例和新增回归覆盖发行口径、前向评估、父子浪证据、行情缓存、日线背景、观察期和证券身份。 | [修复与复验](2026-11-24-intraday-code-review-repair.md) |
| 2026-11-24 | `v0.6.0` 至盘中修复工作区代码审查 | 暂缓发布。584 项测试通过；独立复现九项问题，包括沪深复权历史误失效、美股前向评估中断和父子浪跨缺口认证。 | [代码审查与复验标准](2026-11-24-intraday-code-review.md) |
| 2026-11-24 | 盘中独立验收 IR-01 至 IR-10 修复 | 584 项测试通过。行情末端与身份校验、缓存、竞价、结算和同日回执已复验，修复候选 wheel 可在隔离安装中读取五份真实快照。 | [修复与复验](2026-11-24-intraday-repair.md) |
| 2026-11-23 | 小时线与分钟线独立验收 | 暂缓发布。568 项测试通过，隔离安装重跑四份真实行情。独立复现陈旧尾部、错标的、认证错误、竞价缺口、缓存、结算审计及同日前向回执问题。 | [独立验收与复验标准](2026-11-23-intraday-independent-review.md) |
| 2026-11-23 | 小时线与分钟线 IN-00 至 IN-07 | 盘中 5 根观察窗、精确锚点、固定背景配对、同日历史、5B 结算与评估通过；源块缓存、源级锁、尾段刷新、失败保留和真实父子腿已完成。真实 CN 个股/指数、AAPL/BRK.B/SPY SIP/IEX、SPX/NDX Yahoo 及完全免费无 Key 组合均已核对；BaoStock 5m/60m 历史回补通过。Tushare/Massive 授权源仍因凭证阻塞。 | [盘中验收](2026-11-23-intraday-acceptance.md) |
| 2026-11-22 | 短期预测增强 PR-01 至 PR-04 修复 | 修正阶段信号、冻结会话与数据可用性、评估字段及前向证据要求。中美冻结快照的短期事件已复验，历史评分保留回顾性身份。 | [修复与复验](2026-11-22-prediction-outlook-pr01-pr04-repair.md) |
| 2026-11-22 | 短期预测增强修复独立复验 | 暂不通过。512 项测试通过，旧 AAPL 摘要和周中发行日期已恢复。仍有 4 项问题，涉及推进信号、冻结周完整性、历史评估字段和前向证据判定。六项历史复算仍无可发布概率。 | [逐项复验与待修问题](2026-11-22-prediction-outlook-independent-recheck.md) |
| 2026-11-21 | 短期预测增强独立验收修复 | PO-01 至 PO-09 已修复并逐项复验：512 项测试通过。历史评分仍为 INSUFFICIENT_EVIDENCE，旧产物只作回顾性研究，未注册操作性模型。 | [修复复验](2026-11-21-prediction-outlook-review-followup.md) · [P-01–P-08/PO 矩阵](2026-11-21-prediction-outlook-p01-p08-evidence.json) |
| 2026-11-21 | 短期预测增强独立验收 | 暂不通过。485 项测试通过，独立复现阶段信号错误、观察窗偏移、模型样本混用及开发数据可重用为留出。六项历史评分仍无可发布概率。 | [缺陷与复验标准](2026-11-21-prediction-outlook-independent-review.md) |
| 2026-11-21 | 短期预测增强 PE-1 至 PE-6 | 推演契约、观察窗、事件核销、特征版本 4、freeze/score、概率展示、核销回放和 P-08 四标的全流程通过；开发协议、历史 holdout 和未来队列已提交；历史 holdout 已覆盖目标先达、推进和 2 周收盘事件，均正式记录为 INSUFFICIENT_EVIDENCE；真实评分模型的 brief 路径已演示。 | [PE-1 至 PE-3](2026-11-21-prediction-outlook-pe1-pe3.md) · [PE-4](2026-11-21-prediction-outlook-pe4.md) · [PE-5](2026-11-21-prediction-outlook-pe5.md) · [PE-6](2026-11-21-prediction-outlook-pe6.md) · [P-08](2026-11-21-prediction-outlook-p08.md) · [协议/队列](2026-11-21-prediction-outlook-protocols.md) · [历史 holdout](2026-11-21-prediction-outlook-history-holdout.md) · [真实模型与矩阵](2026-11-21-prediction-outlook-pe5-real-model.md) · [P-01–P-08 证据](2026-11-21-prediction-outlook-p01-p08-evidence.json) |
| 2026-11-21 | 多浪级引擎第二轮复验 | 12 项复核问题已修复，覆盖浪 5 边界、递归认证、日周深度、换窗、回放和验收统计。 | [修复复验](2026-11-21-wave-engine-followup-repair.md) |
| 2026-11-20 | 多浪级引擎修复复验 | 修复独立验收发现，恢复默认行为并复验增强引擎。 | [修复复验](2026-11-20-wave-engine-repair.md) |
| 2026-11-20 | 多浪级引擎 Codex 独立验收 | 未通过。415 项测试通过，独立复现默认模式回归、子浪误认证、日周父腿误判、亚型误判和提前核销条件。 | [独立验收](2026-11-20-wave-engine-codex-review.md) |
| 2026-11-20 | 多浪级引擎实施方验收清单 | 实施方对 WE-1 至 WE-5 的自验及九组亚型报告。 | [实施方清单](2026-11-20-wave-engine-independent-acceptance.md) |
| 2026-11-20 | 多浪级引擎 `hierarchical_v1` 首版 | 实施方自验。规则缺陷和性能统计口径随后由独立验收复核。 | [自验记录](2026-11-20-wave-engine-acceptance.md)、[证据](2026-11-20-wave-engine-acceptance-evidence.json) |
| 2026-11-20 | 艾略特波浪规则一致性 | 核对六类模板。三角形净回撤与浪 3 百分比规则已修复，40 组独立探针和 361 项测试通过。 | [规则核查与复验](2026-11-20-elliott-rule-conformance.md) |
| 2026-11-20 | 美股日用版 US-01 至 US-05 | 资产身份、分页、纽约会话、完整周、复权、离线入口、回放与自选通过验收；AAPL、BRK.B、SPY 真实 SIP 小样本和 AAPL IEX 样本通过。 | [验收记录](2026-11-20-us-equity-acceptance.md)、[证据](2026-11-20-us-equity-acceptance-evidence.json) |
| 2026-11-20 | 指数目标先达修复、2022 年压力测试与 2026 年重算 | 修复五处验收问题和训练特征接线。2026 年的八项事件仍未达发布门槛。 | [复验记录](2026-11-20-cn-index-probability-recheck.md) |
| 2026-11-19 | 指数 20 日目标先达滚动校准、目标几何与失效审计 | C 按 A 参照入选；相对含目标几何价格基线无增量，波浪结构增益未建立。研究完成，待新留出。 | [验收记录](2026-11-19-cn-index-target-accuracy.md)、[证据](2026-11-19-cn-index-target-accuracy-evidence.json) |
| 2026-11-19 | 日用版与指数概率候选验收 | 56 个案例独立复核，安装包实测。指数目标先达校准参数已冻结，等待新留出。 | [验收记录](2026-11-19-release-preparation.md) |
| 2026-11-19 | 中国市场日线概率留出验收 | 30 只沪深个股、7 个指数，8 项均未获批。分数已由 11 月 20 日的重算更新。 | [初版记录](2026-11-19-cn-probability-release.md) |
| 2026-11-19 | 路线图二轮评审 22 项修复 | 276 项测试。拆股核销、模型校准、批处理与盲标逐项复验。 | [二轮修复复验](2026-11-19-roadmap-followup-repair.md) |
| 2026-11-19 | 路线图 EW-R01–R09 修复复验 | 修复模型时点、训练分段、交易日历、冻结核销和摘要契约。 | [修复复验](2026-11-19-roadmap-repair.md) |
| 2026-11-19 | 路线图 A–G 独立验收 | 四标的日周线摘要与正式引擎一致。复现概率时点、训练切分、事件期限和核销边界问题，整体验收未通过。 | [独立验收](2026-11-19-roadmap-independent-acceptance.md) |
| 2026-11-19 | F 标的涨跌标签与每模板二项概率模型 | 254 项测试；方向标签、case 均权、split 校验、E 式留出校准与门槛通过 | [记录](2026-11-19-f-label-models.md) |
| 2026-11-19 | E 决策时模型可用性与回顾性重算 | 245 项测试；注册表批准/撤回时间线、决策时模型加载、回顾性标记通过 | [记录](2026-11-19-e-decision-time-models.md) |
| 2026-11-19 | E 扩大样本训练、校准与正式审批 | 证据不足：8 个事件均未通过设计门槛；未注册默认模型；219 项测试 | [审批记录](2026-11-19-e-model-approval.md)、[证据](2026-11-19-e-model-approval-evidence.json)、[协议](../protocols/e-expanded-2023-2025.json) |
| 2026-11-19 | C–G 首版及补充：历史、自选、评估、概率、标注、结算 | 254 项测试；历史/自选/离线评估/训练推理/盲标评分/增量核销通过 | [验收记录](2026-11-19-c-g-acceptance.md)、[支持矩阵](2026-11-19-g-support-matrix.json) |
| 2026-11-19 | `elliottwaver brief` B 首版 | 188 项测试；周线背景、跨周期对齐、换窗复核和 weekly 产物通过 | [验收记录](2026-11-19-brief-b-acceptance.md) |
| 2026-11-19 | `elliottwaver brief` A 首版 | 185 项测试；两只个股 + 两个指数烟测通过；摘要/JSON/MD/HTML/图表可生成 | [验收记录](2026-11-19-brief-mvp-acceptance.md) |
| 2026-11-18 | 三角形 `subwave-v6` 修复与默认组 | 正式认证采用 A 组，修复子浪备选搜索、回放复权坐标和产物字段。 | [修复与决策](2026-11-18-cn-triangle-classic-v6.md) |
| 2026-11-18 | A 股三角形后续实验独立验收 | 部分通过。价格无分歧，复权坐标与整组候选选择待修复。 | [独立验收](2026-11-18-cn-triangle-followup-acceptance.md) |
| 2026-11-18 | A 股三角形规则复核与正式认证实现记录 | 自验 176 项测试。小回放无价格分歧。价格标签和结构认证的独立复核见上行。 | [复核结果](2026-11-18-cn-triangle-experiment-followup-results.md) |
| 2026-11-18 | A 股三角形子浪规则对照实验 | 固定样本试跑零分歧。E 腿父级归因和缺口口径待修正。 | [结果](2026-11-18-cn-triangle-experiment-results.md)、[协议](2026-11-18-cn-triangle-experiment-protocol.md)、[独立复核](2026-11-18-cn-triangle-experiment-followup.md) |
| 2026-11-18 | DeepSeek 三角形子模板许可独立验收 | 暂不通过。平台形可误获满额子浪分，嵌套 E 腿关联被禁用。上轮两项修复和现有回归通过。 | [独立验收](2026-11-18-triangle-children-acceptance.md) |
| 2026-11-18 | P3-R01、P3-R02 及三角形 E 腿许可实现记录 | 实现自验通过。三角形许可的独立复验见上行。 | [修复与复验](2026-11-18-parent-subwave-fix.md) |
| 2026-11-18 | P3 父级上下文与子浪认证独立验收 | 暂不通过：2 项 P2 误认证；171 项测试、21 组快照、10 个前缀及六项历史修复复验通过 | [验收报告](2026-11-18-parent-subwave-acceptance.md)、[独立证据](2026-11-18-parent-subwave-acceptance-evidence.json) |
| 2026-11-18 | P3 父级上下文与子浪规则认证实现记录 | 实现自验：171 项测试；21 组冻结样本；5 组长历史 40 个展示候选 | [P3 记录](2026-11-18-p3-parent-subwave.md)、[长历史 v3 证据](../validation_20261118_long_history_v3.json) |
| 2026-11-18 | P0/P1/P2 长历史、宽搜索、模板与子浪存在性 | 140 项测试、5 组长历史快照验证通过 | [长历史验证摘要](../validation_long_history_20261118.json) |
| 2026-11-18 | 长历史与引擎扩展独立验收 | 初次验收未通过，复现 6 项边界问题 | [验收报告](2026-11-18-engine-acceptance.md)、[复现证据](2026-11-18-engine-evidence.json) |
| 2026-11-18 | ENG-R01 至 ENG-R06 修复 | 六项反例、168 项修复时测试（P3 后 171 项）、21 组快照与 10 个长历史前缀复验通过 | [修复记录](2026-11-18-engine-fix.md)、[复验证据](2026-11-18-engine-fix-evidence.json) |
| 2026-11-17 | DeepSeek 对仓库初始提交之后的 ext5 工作区修改 | 初次有条件通过；失败记录保留，后续修复已复验 | [初次验收](2026-11-17-deepseek-ext5-acceptance.md)、[初次证据](2026-11-17-deepseek-ext5-evidence.json) |
| 2026-11-17 | R01/R02 修复与 D01 评分版本区分 | 修复复验通过，详见各项证据 | [修复记录](2026-11-17-deepseek-ext5-fixed.md)、[复验证据](2026-11-17-deepseek-ext5-fixed-evidence.json) |
| 2026-11-17 | 沪深京指数日线/周线接入 | 122 项测试、7 组快照验证通过 | [指数验证摘要](../validation_cn_index_20261117.json) |
| 2026-11-17 | CN 指数接入独立复验 | 通过；122 项测试、7 组冻结样本、21 个前缀及沪深京 3 次真实下载通过 | [独立验收](2026-11-17-cn-index-acceptance.md)、[离线证据](2026-11-17-cn-index-evidence.json)、[在线证据](2026-11-17-cn-index-live-evidence.json) |
