# 报告目录说明

多指数自选从 `reports/index.html` 进入，单标的从 `reports/<标的>/index.html` 进入。要复核一次验证、实验或研究，先按下表找到对应的验收记录，再到本机目录找原始产物。本文档随源码维护，生成的报告、行情快照和缓存不纳入 Git。新克隆通常只有这份说明，看不到表中的本地存档。

**1.4.0 开发版的保留范围**。首次成功发布后会删除本次输出根内早于最近五个交易日的可识别日用简报、详细分析、批次及配套图表。同一交易日的多份一起保留，混合批次等所有相关市场均到期。长期保存请提前用外部工具留档，或在实际使用的配置中设置 `output.retention.enabled: false`。行情快照、分析历史及下列研究与验收目录不参与日用清理。保留缓存才能继续跨期复核。[五日计算与关闭方法](../docs/USER_GUIDE.md#brief-storage)

## 日常报告

| 路径（相对于 `reports/`） | 用途 |
| --- | --- |
| `index.html`、`multi/groups/<组ID>/index.html` | 多指数首页及分组入口，可用 `elliottwaver rebuild` 从有效存档再生成。 |
| `multi/catalog.json`、`multi/runs/<批次ID>/` | 组合目录和不可变批次，保留两者才能核对报告、按组查询和跨次比较。 |
| `<标的>/index.html` | 固定入口，汇总该标的的日线、盘中和详细分析。终端也会给出这个路径。 |
| `<标的>/archive/brief/` | 每次简报的原始归档。`brief.json` 用于历史查阅、核销和研究，实时发行另有 `issuance.json`。 |
| `<标的>/archive/charts/` | 轻量简报按需补图的副本。用 `elliottwaver reports chart 简报目录` 生成或复用，跟随原件到期。 |
| `<标的>/archive/analysis/` | 单周期详细分析归档，例如 `analyze` 输出的图表、规则依据和 JSON。 |
| `watchlist/`、`demo/` | 自选批量入口和演示输出，不是研究存档。 |

查看摘要历史、指定输出根目录或拿单份报告做结算，见[用户手册的报告章节](../docs/USER_GUIDE.md#5-找到并查看报告)。历史验收记录仍可能引用已经清理的旧日常路径，例如 `reports/CN/`、`reports/US/`，这些路径不是当前入口。

单指数易用性研究使用 `decision-usability/2026-12-02/` 保存登记的中美连续会话、物理裁短对照、观察与 5/20 会话基线。离线测试账本也保存在该验收目录内。[复现步骤与结果](../docs/reviews/2026-12-02-single-index-decision-acceptance.md)

## 近期版本验收

| 本地子目录 | 保存的内容 | 记录入口 |
| --- | --- | --- |
| `audit-evidence/multi-index-v130-release/` | 1.3.0 全量离线台账、构建及隔离安装验证。 | [1.3.0 发布前验收](../docs/reviews/v1.3.0-release-validation.md) |
| `audit-evidence/wave-decision-evidence/run-001/` | `baseline/` 原行为，`candidates/` 各次复核、组合页面、打印样例及存储对照，`research/` 冻结实验，`offline-final/` 离线测试账本。 | [当前浪段实施与验收](../docs/reviews/wave-decision-evidence-implementation.md) |
| `audit-evidence/multi-index/20261219/` | 多指数历史样本、分组对照、网页和打印样例。 | [多指数实施记录](../docs/reviews/multi-index-implementation.md) |
| `audit-evidence/us23h-v120-release/` | 1.2.0 源码定向回归、安装与冻结行情复验的日志和摘要。 | [1.2.0 版本验收](../docs/reviews/v1.2.0-release-validation.md) |
| `audit-evidence/v111-release-2026-12-08/` | 1.1.1 文档补丁的 wheel 文件对照、隔离安装、定向验证和发布资产读回。 | [1.1.1 补丁验收](../docs/reviews/v1.1.1-release-validation.md) |
| `audit-evidence/v112-release-2026-12-08/` | 1.1.2 五项修复的按批离线台账、旧档读回、固定 SPY 复跑、隔离安装与发布工件回执。 | [1.1.2 补丁验收](../docs/reviews/v1.1.2-release-validation.md) |
| `audit-evidence/v110-release-2026-12-07/` | 1.1.0 正式 wheel 的版本对照、隔离安装、真实 SPY 冻结复跑、44 项定向测试及 GitHub 下载复验。`wheel-equivalence.json` 区分候选全量与正式包证据。 | [1.1.0 离线发布验收](../docs/reviews/v1.1.0-release-validation.md) |
| `audit-evidence/us23h/t13-rc3-verified-2026-12-07/` | rc3 的 2,063 项离线台账、六组真实固定快照对照、旧档读回和 120 栏合成整周恢复。`forward-scheduler-preflight/formal-cron-cancelled.json` 为任务取消回执，旧封存、空网格和预检不代表正式行情实收。 | [候选工程验收](../docs/reviews/2026-12-07-us23h-candidate-validation.md) |
| `audit-evidence/us23h-history/` | 美股全时段 A–G 验收。`baseline/` 保留清单及原件副本，`b-import/` 为来源导入，`c-verified/` 和 `d-verified/` 为窗口及首屏回放，`e-verified/` 和 `e-issue/` 为观察和预案功能核销，`f-paired/` 为指数、工具并列，`g-verified/` 为历史效果、原栏复算及集成回归。 | [实施与复验记录](../docs/reviews/us23h-historical-analysis-implementation.md) |
| `audit-evidence/us23h-history/review-repair/` | A–G 独立审查后的复验。`final-focused.log` 为 27 项定向回归，`desk/`、`effects/`、`issue/` 分别为首屏快照读回、历史效果复算和双期限预案核销。`pytest.log` 及 `pytest.time` 保留达到时限的较大回归组合。 | [审查修复与复验](../docs/reviews/us23h-historical-analysis-implementation.md#独立审查后的修复) |
| `audit-evidence/v101-release-2026-12-07/` | 1.0.1 的离线全量、隔离安装、旧档读回及发布资产核对。用于查找 1.1.0 兼容对照的旧版基线。 | [1.0.1 发布验收](../docs/reviews/v1.0.1-release-validation.md) |

## 指数与概率研究

| 本地子目录 | 保存的内容 | 结论与复算入口 |
| --- | --- | --- |
| `index-execution-validation/2026-11-25-spx-spy-v1/` | D 批 SPX 指数信号与 SPY 模拟执行。保存 `protocol.json`、`tool.json`、冻结简报、行情缓存，以及 `scored/` 下的发行格和账本。 | [D 批冻结行情复算](../docs/reviews/2026-11-25-single-index-trading-batch-d.md#真实历史冻结入口)。用于验证执行与账本入口，不是实际成交或收益证据。 |
| `intraday-probability-validation/2026-11-25-spx-v5/` | E 批 SPX 15 分钟和 60 分钟目标先达的开发与留出协议、事件表、候选和评分。 | [E 批真实历史复算](../docs/reviews/2026-11-25-single-index-trading-batch-e.md#真实历史复算)。两组样本均为 `INSUFFICIENT_EVIDENCE`，未获批发布概率。 |
| `prediction/outlook/` | 短期推演的中美开发、冻结候选、历史留出、模型评分及各轮复验。`history-*` 与 `review-*` 对应不同实验轮次。 | [开发与候选冻结](../docs/reviews/2026-11-21-prediction-outlook-protocols.md) · [历史留出与复算](../docs/reviews/2026-11-21-prediction-outlook-history-holdout.md) · [独立复验](../docs/reviews/2026-11-21-prediction-outlook-review-followup.md) |
| `index-target-accuracy/` | A 股指数 20 日目标先达。包括点位与失效审计、价格基线比较、历史压力测试及 2026 年留出重算。 | [点位与目标先达审计](../docs/reviews/2026-11-19-cn-index-target-accuracy.md) · [概率留出重算](../docs/reviews/2026-11-20-cn-index-probability-recheck.md) |
| `cn-probability-release-2026/` | 沪深个股和中国指数概率的留出评估、训练产物和盲标试跑。 | [初版留出记录](../docs/reviews/2026-11-19-cn-probability-release.md) · [后续重算](../docs/reviews/2026-11-20-cn-index-probability-recheck.md) |

研究结果按各记录所列的样本、数据源和代码基线解读。冻结行情回放可以复核历史计算，但不能替代前向发行回执、独立留出标签或实盘成交证据。版本化协议与前向验证入口见[评估协议索引](../docs/protocols/README.md)。

## 工程验收与波浪实验

| 本地子目录 | 保存的内容 | 记录入口 |
| --- | --- | --- |
| `validation/`、`validation-ext5/`、`validation-ext5-fixed/`、`validation-20261118-ext5-v3/` | 早期个股、指数及 ETF 的冻结报告和第五浪修改前后对照。 | [首轮扩展验收](../docs/reviews/2026-11-17-deepseek-ext5-acceptance.md) · [修复复验](../docs/reviews/2026-11-17-deepseek-ext5-fixed.md) · [v3 清单](../docs/validation_20261118_ext5_v3.json) |
| `validation-cn-index/`、`validation-20261118-cn-index-v3/`、`validation-long-history/`、`validation-20261118-long-history-v3/` | A 股指数和长历史日周线的冻结验收报告。 | [指数 v3 清单](../docs/validation_20261118_cn_index_v3.json) · [长历史 v3 清单](../docs/validation_20261118_long_history_v3.json) |
| `validation-engine-fix/`、`wave-engine/` | 引擎修复复验和多浪级增强验收，包含亚型样例、候选召回对照及性能基准。 | [引擎修复](../docs/reviews/2026-11-18-engine-fix.md) · [多浪级引擎验收](../docs/reviews/2026-11-20-wave-engine-acceptance.md) |
| `wave-theory-validation/development/` | 下一版经典引擎的开发集诊断。保存输入格、同预算复验、剖析清单和隔离候选 wheel。现有开发探针不代表日用已签收。开发期或校订期格可按 v2 预登记为日用代表样本，再用最终候选包核验。 | [经典理论实施记录](../docs/reviews/2026-11-27-wave-theory-implementation.md) · [验收口径](../docs/protocols/elliott-wave-release-acceptance-v2.md) |
| `wave-theory-validation/development/blind-ohlc-smoke/` | 四个已使用的开发时点的匿名 K 线和私有来源回执。复核材料在 `review/`，不要把私有回执一起交给评阅者。 | [独立读图流程](../docs/protocols/README.md#经典波浪的独立读图包)。工具冒烟不是正式盲标结论，原固定图数不作为[日用发布门槛](../docs/protocols/elliott-wave-release-acceptance-v2.md)。 |
| `wave-theory-validation/development/compound-triangle-roles-sources/` | 四份合成原始行情的日周简报，分别核对复合调整的 X、X2、末 Y 和推动 2 的完整父链。`artifacts.json` 记录原始栏、内容摘要和正式归档位置。 | [组合位置验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#c10c14-完整组合中的最后-x末-y-与推动浪-2) · [复现用例](../tests/test_period_compound_triangles.py) |
| `wave-theory-validation/development/compound-ending-sources/` | 三份合成原始行情的日周简报与 SHA-256 清单，证明双锯齿 Y.C、三重锯齿 Z.C 和横向末平台 Y.C。仅是结构验证。 | [组合末 C 验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#c14-末组件-c-的终结楔形正式归档) · [复现用例](../tests/test_period_compound_endings.py) |
| `wave-theory-validation/development/compound-stage-sources/` | 同一段合成原始 OHLC 的三个截止，各保存一份正式分析和简报，区分 X2、Z 形成与三重轮廓闭合。`artifacts.json` 保存对应摘要和原始端点 ID。 | [组合阶段验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#c11-复合调整形成阶段的正式归档) · [复现用例](../tests/test_classical_compound_endpoints.py) |
| `wave-theory-validation/development/expanding-action-sources/` | 横向末 Y 的未证扩散轮廓和已证收敛对照的正式日周简报，附原始栏及 SHA-256 清单。 | [末 Y 证据口径](../docs/reviews/2026-11-27-wave-theory-implementation.md#c13-横向末-y-的扩散线索与-t3-收尾) · [复现用例](../tests/test_period_expanding_action.py) |
| `wave-theory-validation/development/leading-wave2-sources/`、`wave-theory-validation/development/triangle-apex-sources/` | 两组涨跌引导楔形回撤参考，以及未进主备卡的收敛轨交点，均有正常简报和读回摘要。 | [G16 与 G11 的验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#g16-与-g11-的正常简报签收) |
| `wave-theory-validation/development/leg-character-sources/`、`wave-theory-validation/development/volume-compare-sources/` | 各浪型的量价观察、成分广度、真实冻结格的原生量复算和不可比对照。保留源快照、报告、校验脚本与归档摘要，不是日用全覆盖或自然前向数据。 | [G12、G13 与 T4 收尾](../docs/reviews/2026-11-27-wave-theory-implementation.md#g12g13-浪位量价证据与-t4-收尾) |
| `wave-theory-validation/development/timeframe-scope/` | 盘中与长窗简报、两市场周中日周对照、SPX 周线不足对照、科创 50 的同档精确父腿复算及文件摘要。均为合成或非留出冻结证据。 | [F03、F07 验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#f03-和-f07-浪级与周期范围) |
| `wave-theory-validation/development/orthodox-endpoints/` | 同一正统浪形的日线与 15 分钟涨跌镜像、实际影线反例、发行读回以及相关回归。合成原始行情用于重现 B8 和 B14，不计作自然前向。 | [F04 验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#f04-正统端点与真实极值的正式归档) |
| `wave-theory-validation/development/proof-clocks/` | 同一市场截止下的迟到收件、不可变发行回执、阶段与证据状态对照及归档校验。模拟实时时钟和真实冻结回放分别登记。 | [F05 验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#f05-阶段与确认时钟) |
| `wave-theory-validation/development/frozen-prefix/` | 两市场日、周和 15 分钟逐格的物理前缀与附后来非留出栏对照，另有独立 NDX 的真实缺栏、原信号身份和模拟 LIVE 复算证据。 | [X03 验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#x03-冻结前缀与信号格证据) |
| `wave-theory-validation/development/search-domain/` | 有限域的合法查询去重分母，两市场长窗有／无区间留存对照，以及达到候选上限而未穷尽的记录。 | [X02 验收](../docs/reviews/2026-11-27-wave-theory-implementation.md#x02-有限域枚举与长窗缓存) |
| `wave-theory-validation/development/day-use/` | 仓库外候选安装，模拟时钟的实际单代码发行，旧版回执与核销，以及真实冻结日、周、15 分钟复验。`verified-stage/` 内有分母、分阶段耗时、wheel 和压缩工件。日用读图材料另存，不当作已提交结论。 | [T5 验收与 T6 未决范围](../docs/reviews/2026-11-27-wave-theory-implementation.md#t5-隔离候选的日用入口与迁移) |
| `wave-theory-validation/release-audit/` | 经典规则 T6 总验收。保存最终 wheel 与 SHA-256、条款代码清单、独立 OHLC 数法和回执、SPX 周线补证原响应、全量测试台账、`final-runtime-matrix.json`、`release-packets.tar.gz` 与工作树切换校验。 | [T6 总验收](../docs/reviews/2026-11-28-wave-theory-release-audit.md) |
| `wave-theory-validation/release-v0.9.0/` | 两轮修复后的正式发布复验。保留全量离线测试回执、最终 wheel 摘要、冻结行情实测、迁移与远端读回校验。 | [0.9.0 发布复验](../docs/reviews/2026-11-29-v090-release-verification.md) |
| `wave-theory-validation/independent-review/2026-11-28/` | 0.9.0 后续独立代码审查的四个离线反例、输出、定向回归和文件摘要。反例复现不代表修复。 | [审查记录与复现条件](../docs/reviews/2026-11-28-wave-theory-independent-review.md) |
| `independent-p3-20261118/`、`parent-subwave-fix-20261118/`、`deepseek-review-20261118/` | 父子浪证据、三角形子浪规则及相应冻结复验。 | [父子浪验收](../docs/reviews/2026-11-18-parent-subwave-acceptance.md) · [修复复验](../docs/reviews/2026-11-18-parent-subwave-fix.md) · [三角形子浪验收](../docs/reviews/2026-11-18-triangle-children-acceptance.md) |
| `cn-triangle-experiment/`、`cn-triangle-experiment-allow-gaps/`、`cn-triangle-experiment-followup/` | A 股三角形子浪固定样本试跑、缺口敏感性和后续预检。 | [试跑结果](../docs/reviews/2026-11-18-cn-triangle-experiment-results.md) · [后续对照](../docs/reviews/2026-11-18-cn-triangle-experiment-followup-results.md) |
| `cn-triangle-classic-v6/`、`cn-triangle-classic-v6-reviewed/` | 经典三角形 v6 独立实验及复核。 | [v6 实验记录](../docs/reviews/2026-11-18-cn-triangle-classic-v6.md) |
| `roadmap-repair-2026/`、`us-acceptance/` | 路线图修复的决策和模型校验产物，以及美股行情来源和分析工作流的验收产物。 | [路线图修复](../docs/reviews/2026-11-19-roadmap-repair.md) · [美股验收](../docs/reviews/2026-11-20-us-equity-acceptance.md) |
| `audit-evidence/ba9d0ae/` | `ba9d0ae` 独立审查与修复的本地复现输入、输出、测试台账及发行核验材料。保留了原临时目录的完整副本，副本内原指向同一目录的符号链接已改为相对路径。部分历史记录中的绝对路径仍指向原来的 `/tmp/elliottwaver-audit-ba9d0ae/`。 | [独立审查索引](../docs/reviews/ba9d0ae-full-audit/README.md) |

本机还留有少量辅助结果，查阅时以目录内的协议和清单为准。

- `cn-triangle-experiment-followup-independent/` 和 `cn-triangle-experiment-followup-smoke2/` 保存三角形后续探针及小样本试跑。`cn-triangle-classic-v6-final/` 只保存协议，不能当作已经产出评分。
- `.mvp-live-check.2ngflM/`、`live-smoke/` 和 `nvda-advanced/` 保存本地运行样例，包括历史简报联调、多周期分析和 NVDA 回放。根目录还有个别回归 JSON 和科创 50 示例图。这些可作定位线索，不能单独作为当前版本的验收结论。

## 查阅与保留

1. 想看结论，先开上表的验收记录或[完整验收索引](../docs/reviews/README.md)，核对日期、源码基线、数据源和样本范围。
2. 想核对数字，打开本机实验的 `summary.json`、`manifest.json` 或对应验收记录列出的证据文件。日常网页和研究产物分开保存，不需要从标的页面逐份翻找。
3. 想复算，按记录使用原协议、行情快照和对应代码基线，输出到新的子目录。如果原快照或实际发行回执已经缺失，应记录为无法原样复现。重新下载的历史行情可能有供应商修订，只能作为新一轮输入。

清理磁盘时，日常图表和临时运行输出可与研究证据分开处理。需要继续复核的试验应一并保留协议、输入快照、清单及评分结果，若复验依赖实际发行时间，还应保留原报告和回执。不能假设本地存档可从 Git 恢复。
