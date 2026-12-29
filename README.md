# ElliottWaver

**从一份可以复核的行情，得到一份说得清依据、也经得起事后核对的艾略特波浪分析。**

ElliottWaver 是面向人工中短线分析的本地艾略特波浪工具，覆盖沪深个股、沪深京指数、美股个股与 ETF、SPX 和 NDX 等原生美股指数，以及已配置的连续交易品种。日常输入一个代码就能看中文简报，也可查阅完整规则、历史变化、原始行情和冻结回放。

**ElliottWaver 1.5.1**｜[安装包](https://github.com/AT2018cow/ElliottWaver/releases) · [中文使用手册](docs/USER_GUIDE.md) · [版本说明](CHANGELOG.md#release-151) · [功能验收记录](docs/reviews/v1.5.1-release-validation.md)

**1.5.1 的日常使用改进。** 原命令和配置继续可用。经典指数日线和 15 分钟简报在输入完全匹配时可复用搜索结果。交互终端按周期先显示已完成的判断，最后汇总全名单。首次分析、新增行情和收件时间变化仍可能需要完整计算。[升级说明](docs/USER_GUIDE.md#upgrade-to-151) · [重复分析和进度](docs/USER_GUIDE.md#performance)

**当前浪段复核。** 运行 `elliottwaver SPX` 即可查看原排名第一的数法是否仍然适用。详细简报会核对历史越界，解释主备分歧、证据和两档观察的演化。[读懂新简报](docs/USER_GUIDE.md#wave-review) · [离线研究与限制](docs/reviews/wave-decision-evidence-implementation.md)

**升级前请确认留档需求。** 1.5.1 默认只保留最近五个交易日的日用报告。第一次成功发布就会清理输出根内能识别的过期旧报告。需长期保存请提前外部留档，或设 `output.retention.enabled: false`。简报默认不带行情图，用 `brief SPX --charts` 或 `reports chart 简报目录` 查看。[五日计算和按需补图](docs/USER_GUIDE.md#brief-storage)

输入 `elliottwaver 科创50 SPX NDX` 即可一次分析多个指数。每份报告都列出完整名单、当前浪型、下一段判断和观察条件，另列上次以来的变化。常规市场午休或休市时，可以查看最近可用的分时复盘。[从 1.2.0 升级](docs/USER_GUIDE.md#upgrade-to-130) · [选择交易时段](docs/USER_GUIDE.md#choose-session)

连续交易品种登记一次后即可输入代码分析，可用 Coinbase Exchange 公共行情、标准 CSV 或第三方行情适配器。[连续交易品种使用与接入](docs/USER_GUIDE.md#continuous-instruments)

[快速开始](#快速开始) · [数浪与证据](#数浪与证据) · [市场与行情](#市场与行情) · [快照回放与核销](#快照回放与核销) · [研究与验收](#研究与验收)

## 多指数日常阅读

临时合看可运行 `elliottwaver 科创50 科创100 SPX NDX`。也可以 `elliottwaver add 科创50 科创100 上证指数` 保存自选，此后直接运行 `elliottwaver`，打开 `reports/index.html`。每次都列全名单，先读浪型和所处位置，再看观察条件与前次变化。用 `elliottwaver show` 只读上次报告。[分组、查看和对比](docs/USER_GUIDE.md#multi-index)

## 单指数日常阅读

只需输入 `elliottwaver 科创50` 或 `elliottwaver SPX`。用 `elliottwaver init 科创50 --yes` 记住指数，未配置多指数自选时直接运行 `elliottwaver`。先看今天的判断、下一项观察和两个期限，再看昨天的条件有没有结果。交易中显示可用的 15 分钟判断，常规市场休市时补充[只读分时复盘](docs/USER_GUIDE.md#auto-recap)。可收藏 `reports/<完整代码>/index.html`，从同一个页面查看波浪图、依据和历史。[快速入门](docs/USER_GUIDE.md#单指数快速入门) · [两次收盘的阅读示例](docs/USER_GUIDE.md#按两次收盘读同一条观察) · [0.9.4 版改动](CHANGELOG.md#release-094)

## 为什么用 ElliottWaver

- **判断有依据，也有边界。** 同一段行情保留主选和备选，分别记录端点、子浪和规则证据。端点确认不等于内部结构已证，搜索未完成也不等于市场没有别的数法。
- **日常看得快，细节查得到。** 首屏分开呈现行情、判断和观察。有证据的主备情景列出推进、目标与失效条件，日线和可用的盘中背景可在同一个入口看。需要复核时，可展开图表和规则明细。
- **把行情、规则和判断的变化分开。** 历史对比区分行情修订、引擎或配置变化和实际结构变化。保留期内旧简报不改写，实时条件和观察窗按发行时的条款留存。
- **同一份输入可离线重算。** 快照保留来源、原始日栏或分钟栏、分析行情及适用的复权因子。回放和核销都有可校验的工件，能追查用了哪根 K 线、何时可用、为什么判为触发或仍待核。

## 快速开始

### 安装

需要 Python 3.11 或更高版本。发行包验收使用 Linux 与 Python 3.12。可从已发布版本下载 wheel 和同名 `.sha256`，也可从仓库安装。[安装与校验步骤](docs/USER_GUIDE.md#从发布-wheel-安装) · [发行包](https://github.com/AT2018cow/ElliottWaver/releases)

```bash
python3 -m venv .venv
.venv/bin/python -m pip install '.[cn,us]'
.venv/bin/elliottwaver --version
.venv/bin/elliottwaver doctor --market CN
```

### 先跑离线演示

无需网络或密钥。演示数据明确标记为合成行情，不用于真实证券结论。默认保存 `analysis.json`、Markdown 报告和可离线打开的交互式 Plotly 图表。

```bash
.venv/bin/elliottwaver demo
.venv/bin/elliottwaver demo --symbol AAPL --timeframe 5m
.venv/bin/elliottwaver demo --symbol 600519 --timeframe 1h
.venv/bin/elliottwaver demo --timeframe 1w
.venv/bin/elliottwaver demo --renderer svg --format html,png,md
```

图表可以缩放、切换候选并查看拐点确认时刻。SVG 路径可直接生成 PNG。Plotly 导出 PNG 另需 `.[png]` 和相应浏览器环境。终端会给出报告位置和快照 ID。 [报告格式与路径](docs/USER_GUIDE.md#5-找到并查看报告)

### 看自己的标的

```bash
.venv/bin/elliottwaver 000688.SH
.venv/bin/elliottwaver SPX
.venv/bin/elliottwaver brief 000688.SH --details --open
.venv/bin/elliottwaver history 000688.SH
```

单代码入口查看最近可用的日线，交易中在行情齐备时加入 15 分钟分析和 60 分钟背景。指数日用默认走经典规则，无需额外开启子浪核验。当天日线还在等待、主源缺栏或取数失败分别提示。如果有可核验的旧报告，终端可链接它，但不会把旧行情当成新发行。日常入口集中在 `reports/<标的>/index.html`。`init 000688.SH` 可选设默认指数，不是开始使用的前提。

| 想做什么 | 用哪个入口 |
| --- | --- |
| 浏览主备浪型、条件与目标 | `brief`，加 `--details` 看依据，加 `--open` 打开网页 |
| 核对单周期端点、规则、评分和锚点 | `analyze`，也支持长历史、大级别与精确锚点 |
| 看近期判断和预案变化 | `history` 返回最近 50 条匹配记录，可按周期、日期或模式筛选 |
| 批量处理自选清单 | `watchlist` 按标的保存 JSON，记录个别失败，支持有限重试与并发 |
| 检查期末收盘、目标或失效是否先达 | `settle` 用原报告与覆盖到期的本地行情快照核销 |

`--format json` 指报告归档格式，仍保留终端文字。要让终端输出结构化数据，用 `--json`。 [日常用法](docs/USER_GUIDE.md#1-先运行起来) · [参数速查](docs/USER_GUIDE.md#11-常用参数速查)

例如，单独查看沪深 300 的周线，或以更长历史核对贵州茅台：

```bash
.venv/bin/elliottwaver brief 000300.SH --timeframe 1w --format json
.venv/bin/elliottwaver analyze 600519.SH --long-term
```

## 数浪与证据

- **硬规则和评分分开。** 引擎用 ATR 多尺度 ZigZag 构造拐点，区分已确认拐点与形成中的末端，再按波浪模板检查端点和有完整证据的影线区间。经典规则支持推动、楔形、锯齿、平台、三角形和双重、三重复合调整，也区分截短、延长与各形态亚型。
- **有结构，不一定有完整证明。** 子浪和日周、盘中父子关系有对应区间或端点证据才作确认。轮廓已闭合但必要细分未证，会保留为待证。经典单指数简报首屏按可核的观察条件归组，失效条件或实际行情见证不同的数法不会合并，权重也不累加。
- **搜索有预算，结果会说清是否搜完。** `UNCLEAR`、证据不足和 `SEARCH_LIMITED` 各有含义。可以对同一冻结快照做单设置预算对照。符合条件的日线终端可读取离线对照旁注，不在日用入口重复搜索，也不改写正式报告。
- **点位有条件，分数不是预测概率。** 报告分开显示仅观察、推进、目标、失效和重数条件。发生停止时，不继续把原目标当作有效。候选权重是相对评分，默认 `ew_score_v2`，可配置 `ew_score_v1` 复核旧评分口径。

日线短期展望以未来 5 个完整交易会话为窗，周线为未来 2 个完整交易周。盘中展望从发行后尚未开始的 5 根主周期 K 线取证，午休、周末和休市自然跳过。这些观察窗与单指数预案的持有期用途不同。 [结果读法](docs/USER_GUIDE.md#6-怎么理解分析结果) · [经典规则逐条证据](docs/reviews/2026-11-27-wave-theory-assertions.md) · [搜索与预算对照](docs/USER_GUIDE.md#441-搜索策略与预算)

经典规则是单指数日用默认，并非所有标的和所有回放都强制套用。个股可显式使用 [旧增强引擎配置](config.advanced.example.yaml) 核对多浪级与子浪证据。研究对比时应记录实际 `engine_version`，不要把使用不同规则得到的结果混作同一序列。 [引擎适用范围](docs/USER_GUIDE.md#431-经典数浪与旧增强引擎)

### 单指数预案与市场背景

日线预案默认分为短线 5 会话和波段 20 会话。合格时给出冻结的收盘触发、目标、失效、阶段退出、追价上限和最迟触发时刻。新发行的原生日线预案分开记录名义可用时间与实收截止，逾期才收到的行情不补记成按时触发。15 分钟跟踪只关联当时已发行的日线预案，在有足够证据时记录收盘确认，也可观察触价和回踩。

可按配置加入同市场同币种的参照指数，以及基于自备数据的成分广度、代理量和持有期事件。实时自动拉取的参照可以记录独立的接收截止，不推进主行情或主判断的时钟。预案和提醒供观察与核对，不会自动下单。 [短线与波段预案](docs/USER_GUIDE.md#461-单指数短线与波段预案) · [盘中确认和背景输入](docs/USER_GUIDE.md#462-单指数的盘中确认与市场背景)

## 市场与行情

| 市场 | 日线与周线来源 | 盘中及注意事项 |
| --- | --- | --- |
| 沪深个股，如 `600519.SH` | 新浪日线。保留原始价与因子，A 股周线从先复权的日线聚合 | 默认新浪分钟线，可选 Tencent、BaoStock 或有权限的 Tushare。BaoStock 用于 5m–60m 历史回补，不支持 1m 或指数分钟线 |
| 沪深京指数，如 `000688.SH`、`399001.SZ`、`899050.BJ` | 新浪无复权指数日线，北交所只列已支持的指数，不把个股列入覆盖范围 | 指数分钟线不走新浪，可配置 Tencent 或有权限的 Tushare，实际覆盖以对应标的与来源为准 |
| 美股个股与 ETF，如 `AAPL`、`SPY` | Alpaca 或免费 Yahoo，保留来源与复权口径 | Alpaca 默认 SIP，也可明确指定 IEX，权限不足不会自动切换。Yahoo 可免 Token 使用 |
| 原生美股指数，如 `SPX`、`NDX`、`DJI`、`RUT`、`VIX` | 独立路由，可选 Yahoo 或授权 Massive，不能用 ETF 替代指数 | 支持相应来源的盘中行情。指数没有可比成交量时明确留空或标记不可比 |
| 连续交易品种，如 `BTC-USD` 或自定义代码 | Coinbase Exchange、历史 CSV 或第三方适配器。日界、周界与计划停市按品种配置 | 自动生成可用的日线和 15 分钟简报，按品种与行情来源查历史。 [配置与接入](docs/USER_GUIDE.md#continuous-instruments) |

主周期为 `1m / 5m / 15m / 30m / 60m / 1d / 1w`，`1h` 等同于 `60m`。行情按交易所会话处理节假日、提前收盘、夏令时和午休，只取已完成、可用的栏。美股原生日线的可用时点与常规交易时段收盘分开。周线只聚合完整周。允许未知缺口继续分析时，受影响的规则和触价不会因此取得证据。备用源自动回退默认关闭。

不配置 API Key 也能联网取数，可使用[免费行情配置](config.free.example.yaml)：

```bash
.venv/bin/elliottwaver brief 600519.SH --config config.free.example.yaml
.venv/bin/elliottwaver brief AAPL --config config.free.example.yaml
.venv/bin/elliottwaver brief NDX --config config.free.example.yaml --timeframe 15m
```

免费接口没有可用性承诺。对来源已有的少量历史缺口可按需要使用 `--allow-gaps`，不会填造缺栏，也不能把缺少最近应见栏的行情视为新鲜。用 Alpaca 时，按 [.env.example](.env.example) 设置本地凭证与资产校验端点，再明确选择 `--feed sip` 或 `--feed iex`。数据源、历史深度、配置优先级和盘中边界详见[中文手册](docs/USER_GUIDE.md#4-分析-a-股与美股)和[配置模板](config.example.yaml)。

可复制配置模板，再用 `--config config.yaml` 加载，或用 `ELLIOTTWAVER_ANALYSIS__TOP_K=5` 等环境变量覆盖配置项。凭证只放环境变量或本地 `.env`，不要提交到仓库。

## 快照、回放与核销

### 保存一个输入，再离线分析

```bash
.venv/bin/elliottwaver data fetch 600519 --timeframe 1d
SNAPSHOT_ID='填写上一条命令返回的 snapshot_id'
.venv/bin/elliottwaver data inspect "$SNAPSHOT_ID"
.venv/bin/elliottwaver analyze 600519 --offline --snapshot "$SNAPSHOT_ID"
.venv/bin/elliottwaver brief 600519 --offline --snapshot "$SNAPSHOT_ID" --timeframe 1w
```

快照采用内容寻址，行情与元数据有校验值。可用相同的输入、引擎与配置重算，也可以更换配置后用相同快照作对照。日线快照可生成周线，盘中快照可沿用原周期并搭配可用的同源背景。

精确分钟锚点请用覆盖目标时段的快照。`--anchor` 必须等于一根可用 K 线的起始时刻，并带时区。不要假定当前联网数据包含任意历史分钟。 [日期与锚点](docs/USER_GUIDE.md#7-日期时间和锚点) · [快照与离线模式](docs/USER_GUIDE.md#8-保存快照与离线分析)

```bash
MINUTE_SNAPSHOT_ID='填写 AAPL 的 5 分钟快照 ID'
ANCHOR_AT='填写该快照中可用栏的起始时刻（带时区）'
.venv/bin/elliottwaver analyze AAPL --offline --snapshot "$MINUTE_SNAPSHOT_ID" \
  --timeframe 5m --anchor "$ANCHOR_AT" --output-dir reports/anchor-check
```

### 回看每次判断在当时用到了什么

```bash
.venv/bin/elliottwaver replay "$SNAPSHOT_ID" --step 5 --output reports/replay.jsonl
```

回放逐个决策时点截取 K 线前缀，盘中同时绑定该根 K 线的物理结束时刻，避免可用时刻相同的两根栏混为一次判断。结果是 `FROZEN_DATA_REPLAY`，不是历史现场已收到行情的证明。数据流与 `.manifest.json` 作为同一代切换，清单含源快照、引擎、配置和文件校验值。

自动化若要求确认持久化，应检查 JSON 的 `publication_status == "DURABLE"`。若为 `VISIBLE_DURABILITY_UNCONFIRMED`，新一代已经可见，但最终目录同步未确认，退出码仍为 0。保留相邻的隐藏代目录，不要只复制两个链接。 [回放与发布状态](docs/USER_GUIDE.md#9-历史回放)

### 核对后续结果，而不是改写原判断

```bash
BRIEF_DIR='填写已发行简报的目录'
LATER_SNAPSHOT='填写覆盖到期会话的快照 ID'
.venv/bin/elliottwaver settle "$BRIEF_DIR" --snapshot "$LATER_SNAPSHOT" --json
```

实时报告可用原发行回执核对可见时刻。核销使用原报告的条件、窗口及价格口径。LIVE 的 5 周、20 周收盘以及 8 周首次确认或到价事件，需要组成会话的完整日栏和双侧实收证据。缺证、尚未到期、同根触及而先后不明和数据修订分别处理，不把缺证当成触发。出现新证据或行情修订时可追加核销版本，保留初次结果。 [到期结算](docs/USER_GUIDE.md#471-到期结算)

## 研究与验收

- **短期事件评估与概率校准。** 可按收盘区间、确认或推进先达、目标先达等事件，从快照和报告生成决策与结果数据。支持基线对照、独立留出、前向封存和结果评分。冻结历史评分即使达标也不能当作运营模型注册。当前版本未发布经真实行情批准的概率模型，可用 `support-matrix` 查看当前状态。 [评估与概率研究](docs/USER_GUIDE.md#48-离线评估与概率研究) · [协议与输入契约](docs/protocols/README.md)
- **指数信号与 ETF 成交分开研究。** 指数点位只负责判定信号，ETF 模拟使用自身开盘、报价、现金、费用和风险约束。支持固定与分批退出比较及延迟压力，不把盘中信号当作当场可成交，也不把冻结或合成成交当作实盘成交回报。 [ETF 回放与影子研究](docs/protocols/README.md#单指数-etf-执行研究)
- **盲标与人工复核。** 可从报告导出案例，分别做独立判读、一致性评分与端点规则核对。报告会保留无候选、歧义和待证样本，方便审查数浪规则在什么地方容易分歧。 [盲标工具](docs/USER_GUIDE.md#49-盲标导出与一致性评分)

1.1.0 的离线证据包括真实固定快照的旧版兼容对照、真实 SPY 夜盘局部回放、合成整周恢复，以及候选和正式安装包各自的测试。原定前向采集已取消，封存和调度预检不计入市场实收。 [1.1.0 验收](docs/reviews/v1.1.0-release-validation.md) · [完整验收索引](docs/reviews/README.md) · [本地验收产物](reports/README.md#近期版本验收)

从 1.1.2 升级到 1.2.0 可以保留配置、缓存和旧报告。新版打开历史库时会补齐归档时段索引，已有自动全时段资格按新版重新核验。 [升级到 1.2.0](docs/USER_GUIDE.md#upgrade-to-120)

### 开发与技术资料

```bash
.venv/bin/python -m pip install -e '.[dev,cn,us]'
.venv/bin/python -m pytest tests -q -m 'not network'
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
```

`src/elliottwaver/data` 负责行情与快照，`engine` 负责不联网的规则与搜索，`evaluation` 负责回放与研究，`visualization` 负责报告。开发验证的依赖版本见 [requirements.lock](requirements.lock)。发布用的全量账本和重跑范围以发布验收记录为准。

[实现与边界](docs/IMPLEMENTATION_STATUS.md) · [架构设计](DESIGN.md) · [产品路线图](docs/ROADMAP.md) · [详细实现方案](docs/IMPLEMENTATION_PLAN.md) · [经典波浪理论与证据](docs/ELLIOTT_WAVE_THEORY_COMPLETION_PLAN.md) · [搜索与报告可用性](docs/reviews/search-usability-implementation.md) · [报告目录说明](reports/README.md)

## 许可证

Copyright (C) 2026 AT2018cow.

本项目采用 [GNU General Public License v3.0](LICENSE)（GPL-3.0-only）。分发修改版时需依 GPL 提供相应源码并保留许可声明。第三方行情数据、依赖和商标仍受各自条款约束。
