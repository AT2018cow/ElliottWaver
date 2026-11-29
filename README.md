# ElliottWaver

面向沪深个股、沪深指数以及美股个股和 ETF 的艾略特波浪分析程序，按“数据获取 → 多尺度拐点 → 候选数浪 → 规则校验 → 评分与点位 → 图表报告”组织能力。

**中文终端摘要直接显示主备浪型、当前浪、短期目标区和需要重新数浪的价位。** 日线观察接下来的 5 个完整交易日，周线观察 2 个完整交易周，盘中周期观察发行后尚未开始的 5 根主周期 K 线。需要查看单周期候选细节或长历史时，用 `elliottwaver analyze`。CLI 也支持历史查询、自选批量和到期结算。 [版本说明](CHANGELOG.md)

当前发布版本为 **0.9.2**。单指数简报把行情、判断和观察分开，交易时段照常使用原命令。新版能区分日线待更新、缺栏和取数失败，并核查观察价所依赖的历史 K 线。既有主源继续使用，备用源自动回退默认关闭。用 `elliottwaver --version` 查看运行版本，用报告中的 `engine_version` 核对实际规则。 [版本说明](CHANGELOG.md) · [0.9.2 GitHub 发布包](https://github.com/AT2018cow/ElliottWaver/releases/tag/v0.9.2)

源码中的 **0.9.3 候选尚未发布**。本次改进简报首屏、日周证据解读和终端的离线预算旁注，默认搜索策略、行情源和预案政策不变。 [候选说明](CHANGELOG.md#093候选未发布)

从 0.9.0 起，单指数日用入口默认采用经典规则。命令没变，报告会进一步区分某个价格端点已经确认、浪型内部结构已经证实，以及父子浪关系仍待核对。跨版比较出现 `CONFIG_CHANGED` 时，先看规则或配置是否变了，不把主选不同直接当成行情换浪。 [结果读法与历史对比](docs/USER_GUIDE.md#upgrade-from-08)

发布验收覆盖日线、完整周线和盘中 `1m/5m/15m/30m/60m`，`1h` 是 `60m` 的别名。沪深指数使用新浪无复权日线，盘中可配置免费 Tencent 或授权 Tushare。美股可用 Alpaca SIP/IEX 或免费 Yahoo，指数单独配置 Yahoo 或 Massive。候选权重表示相对评分，盘中事件概率保持未校准。 [来源与验收范围](docs/IMPLEMENTATION_STATUS.md)

评分默认使用 `ew_score_v2`；配置 `scoring.profile: ew_score_v1` 可以保留原第五浪评分公式。评分版本参与配置摘要，结果中的 `engine_version` 末尾追加当前 profile，完整结果身份参与摘要。

首次使用请阅读[中文使用手册](docs/USER_GUIDE.md)，包含从启动到查看报告的完整步骤、多周期命令、结果解读、离线快照、回放和常见问题。

## 日常分析

安装后，在同一个工作目录直接输入标的代码。

```bash
elliottwaver 000688.SH
```

程序查看最近已可用的完整日线，并在交易中加入可用的 15 分钟分析和 60 分钟背景。有可比较的旧简报时，显示本次变化。`brief 000688.SH --open` 可单独打开日线图表，`history 000688.SH` 查看完整历史。[日常用法与行情配置](docs/USER_GUIDE.md#1-先运行起来)

日线、盘中和近期报告集中在 `reports/000688.SH/index.html`。终端打印这个固定入口。[报告文件和归档位置](docs/USER_GUIDE.md#5-找到并查看报告)

收盘报告、自动选窗和概率评估的完成标准见[产品路线图](docs/ROADMAP.md)。模块职责、数据契约和验收用例见[收盘分析与概率评估实施设计](docs/WAVE_ANALYSIS_DESIGN.md)。

美股日用版的 Alpaca 联调、规则验证与验收见[美股实施计划](docs/US_EQUITY_IMPLEMENTATION_PLAN.md)和[美股验收记录](docs/reviews/2026-11-20-us-equity-acceptance.md)。

## 安装

在源码目录使用 Python 3.11 或更高版本安装中美日用版。发布验证使用 Linux / Python 3.12。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install '.[cn,us]'
.venv/bin/elliottwaver --version
.venv/bin/elliottwaver doctor --market CN
.venv/bin/elliottwaver doctor --market US
```

开发和全量测试可用 `.venv/bin/python -m pip install -e '.[dev,cn,us]'`。`requirements.lock` 保存验证过的 Python 3.12 / Linux 依赖版本。[Wheel 安装](docs/USER_GUIDE.md#2-安装与环境检查)

### 完全免费、无需 API Key

使用 [config.free.example.yaml](config.free.example.yaml)：

```bash
.venv/bin/elliottwaver brief 600519.SH --config config.free.example.yaml
.venv/bin/elliottwaver brief AAPL --config config.free.example.yaml
```

该配置使用 Tencent 沪深个股/指数分钟线、Yahoo 美股个股/ETF/指数分钟线，均无需 Token。`5m/15m/30m/60m` 需要更长历史时，可把 `cn_equity_intraday_feed` 改为 `baostock`；BaoStock 没有 1m 和指数分钟线。免费公开接口无 SLA，Yahoo 15m/30m/60m 有少量缺口时需要显式 `--allow-gaps`。

## 先看离线演示

无需密钥或网络，所有演示图表会明确标记为合成行情：

```bash
.venv/bin/elliottwaver demo
.venv/bin/elliottwaver demo --symbol 600519 --timeframe 1h
.venv/bin/elliottwaver demo --symbol AAPL --timeframe 5m
.venv/bin/elliottwaver demo --timeframe 1w
.venv/bin/elliottwaver demo --renderer svg --format html,png,md
```

默认输出 `analysis.json`、`report.md` 和可离线打开的 Plotly `chart.html`，终端会给出目录及快照 ID。HTML 中可以切换候选剧本、缩放和查看拐点确认时间。SVG 渲染器可以直接生成 PNG；Plotly 的 PNG 导出还需安装 `.[png]` 和相应浏览器运行环境。

## 分析个股和指数

沪深 A 股和指数使用公开的新浪行情，无需 API key。先从收盘摘要开始。

```bash
.venv/bin/elliottwaver brief 600519 --format json
.venv/bin/elliottwaver brief 000300.SH --timeframe 1w --format json
```

在终端先核对行情日期和状态，再查看主备浪型、目标区、推进与失效条件。「核对依据」列出分析范围、子浪证据与规则通过情况。默认以日线为主，附最近完整的周线背景。指定周线、使用周线快照，或在自动模式下请求超过五年的跨度时，以周线作为主分析周期。明确给出盘中快照时，`brief` 自动采用该快照的分钟周期，并按固定配对生成 `1m→5m`、`5m→60m`、`15m/30m→60m`、`60m→1d` 背景。小时线使用快照中截至决策时刻已可用的同源原生日线。`--format json` 保留终端文字，原始报告归档只保存 JSON 文件。要将终端输出改为结构化 JSON，再加 `--json`。

```bash
.venv/bin/elliottwaver brief 600519.SH --timeframe 60m --format json
.venv/bin/elliottwaver brief AAPL --timeframe 5m --feed sip --format json
```

盘中摘要先显示市场当地时间和最后一根已完成 K 线的可用时刻，再给出观察窗起止、推进价、目标区、失效条件和到期时刻。观察窗只包含发行后尚未开始的 5 根主周期 K 线，跨午休、周末和休市自然跳过。正式摘要、回放和结算共用同一冻结观察窗与价格坐标；同根触发先后无法判断时保留 `AMBIGUOUS_SAME_BAR`。

需要图表或逐条查看实测值时，可用 `elliottwaver brief 600519 --open` 打开默认网页摘要，展开候选的「规则复核」。

单指数日用已默认查证经典子浪和跨周期关系，无需额外启用。若要为个股启用旧增强引擎，可用下方配置。它的默认认证深度为 1，可用 `--subwave-depth 2` 再检查一层。 [经典规则与旧增强引擎的使用范围](docs/USER_GUIDE.md#431-经典数浪与旧增强引擎)

```bash
.venv/bin/elliottwaver brief 600519.SH --config config.advanced.example.yaml --open
```

需要查看单周期完整诊断时，使用 `analyze`；盘中同样支持精确到 K 线开始时刻的锚点。

```bash
.venv/bin/elliottwaver analyze 600519
.venv/bin/elliottwaver analyze 300750 --timeframe 60m
.venv/bin/elliottwaver analyze 600519 --timeframe 5m --anchor 2024-01-02T10:05:00+08:00 --output-dir reports/my-scan
```

美股先复制 `.env.example` 为 `.env`，在本地填写 `ALPACA_API_KEY`、`ALPACA_API_SECRET`，按账户选择 paper/live `ALPACA_API_ENDPOINT`：

```bash
.venv/bin/elliottwaver brief AAPL --feed sip --format json
.venv/bin/elliottwaver analyze AAPL --feed sip
.venv/bin/elliottwaver analyze MSFT --timeframe 1h --feed sip
.venv/bin/elliottwaver analyze AAPL --feed iex --timeframe 15m
```

默认 SIP，权限失败不会换成 IEX。美股分钟/小时线采用 RTH 开盘锚定聚合；原生日线采用供应商日线口径，保守等到纽约日期结束并经过访问缓冲后再视为完整，和 RTH 收盘不是同一截止时刻。原生美股指数 `SPX`、`NDX` 等使用独立路由。免费方案可配置 `data.us_index_feed: yahoo-index`，无需 Token，使用 Yahoo chart 的 1m/5m/15m/30m/60m 数据；15m/30m/60m 有少量缺失时需显式 `--allow-gaps`。授权方案配置 `data.us_index_feed: massive-index` 和 `MASSIVE_API_KEY` 后走 Massive `I:` 指数聚合。指数无成交量时明确标记为不可比。

A 股小时线不跨午休。周线从先复权的日线聚合，只分析完整周。新浪分钟历史长度随周期变化，不能保证任意历史日期都有分钟数据；当前 1 分钟样本约有 1,970 根，而不是完整 90 日。收盘集合竞价的已知无成交分钟时隙不补造 K 线，其他未知缺口会显示数据不足。

## 历史、自选与到期结算

```bash
.venv/bin/elliottwaver history 600519
.venv/bin/elliottwaver history AAPL --timeframe 5m --mode frozen --json
mkdir -p reports
printf '600519.SH\n000300.SH\n' > reports/my-watchlist.txt
.venv/bin/elliottwaver watchlist reports/my-watchlist.txt --output-dir reports/watchlist --json
.venv/bin/elliottwaver support-matrix
```

`history` 查询已发布的摘要；`--timeframe` 可筛选盘中周期。同日多份盘中摘要按最后一根已完成 K 线排序，而不是按写入顺序。自选清单每行一个代码，`watchlist` 给每个标的保存 JSON 产物并记录失败。`settle` 使用原报告和覆盖到期日的行情快照核对收盘或触价结果，盘中事件按冻结的 5 根观察窗核销。`support-matrix` 可读取模型训练汇总，列出各事件的支持状态。取数、核销、查看结果的命令见[中文使用手册](docs/USER_GUIDE.md#47-自选批量)。

仓库当前没有已批准的真实行情概率模型。可以独立运行[离线评估和校准](docs/USER_GUIDE.md#48-离线评估与概率研究)，或从报告开始[导出盲标案例并评分](docs/USER_GUIDE.md#49-盲标导出与一致性评分)。

## 快照、离线复现和回放

```bash
.venv/bin/elliottwaver data fetch 600519 --timeframe 1d

# 将下面的值替换为上一条命令输出的 snapshot_id
SNAPSHOT_ID='替换为完整snapshot_id'
.venv/bin/elliottwaver data inspect "$SNAPSHOT_ID"
.venv/bin/elliottwaver brief 600519 --offline --snapshot "$SNAPSHOT_ID"
.venv/bin/elliottwaver analyze 600519 --offline --snapshot "$SNAPSHOT_ID"
.venv/bin/elliottwaver replay "$SNAPSHOT_ID" --start 2025-01-01 --step 5 --output reports/replay.jsonl
```

`analyze` 离线时默认沿用快照周期；`brief` 在明确给出盘中快照时自动采用该快照的主周期，否则按日线/周线自动选择。日线快照也可以通过 `--timeframe 1w` 生成周线分析。每份快照按内容寻址，Parquet 文件与元数据都校验 SHA256。回放使用同一引擎逐前缀计算，并写入带源快照 ID 和文件校验值的 manifest，模式为 `FROZEN_DATA_REPLAY`；盘中前缀按每根 K 线的可用时刻截断。

配置使用当前 [config.example.yaml](config.example.yaml)，通过 `--config config.yaml` 加载；支持 `ELLIOTTWAVER_ANALYSIS__TOP_K=5` 等环境变量覆盖。凭证只放环境或 `.env`。`--json` 将结构化结果写 stdout，错误与诊断写 stderr。

`UNCLEAR` 是正常的分析结果；主数据不足/陈旧返回退出码 3，来源或权限错误返回 4，必需报告导出失败返回 6。

## 验证与当前边界

```bash
.venv/bin/python -m pytest tests -q
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
```

验收覆盖波浪硬规则、个股与指数、多周期、盘中 5 根观察窗、冻结行情回放、结算和报告完整性。各次实测的输入范围和结果见[验收记录索引](docs/reviews/README.md)，本轮盘中范围见[盘中验收记录](docs/reviews/2026-11-23-intraday-acceptance.md)。

0.9.0 的单指数日用经典规则支持驱动浪和调整浪的内部证明，包括楔形角色、截短、平台与三角形亚型，以及双重和三重组合。报告分开显示原始影线、正统端点、已核实的父子关系和待证项。目标区及各类比率是带条件的参考，不是预测概率。0.8.0 的旧模式和历史报告仍可用于复现。 [经典规则逐条证据](docs/reviews/2026-11-27-wave-theory-assertions.md)

- [原始系统设计](DESIGN.md)：产品目标、核心思路和交互设想。
- [中文使用手册](docs/USER_GUIDE.md)：安装、实际操作、结果解读、配置及排错。
- [详细实现方案](docs/IMPLEMENTATION_PLAN.md)：外部实现参考、设计修订、数据契约、算法细节、开发任务和验收标准。
- [经典波浪理论补全方案](docs/ELLIOTT_WAVE_THEORY_COMPLETION_PLAN.md)列出单指数数浪的理论范围、旧版反例、七批开发工作和逐条验收条件。
- [单指数搜索与报告可用性方案](docs/SEARCH_USABILITY_IMPLEMENTATION_PLAN.md)列出固定快照对照、简报阅读改进、有界搜索和行情兜底的实施与验收计划，逐批状态见[实施记录](docs/reviews/search-usability-implementation.md)。
- [实现及验收状态](docs/IMPLEMENTATION_STATUS.md)：当前完成范围、验收证据、已知边界和复现方式。
- [个股多周期验证摘要 v3](docs/validation_20261118_ext5_v3.json)：输入/结果身份、覆盖区间、规则和前缀一致性。
- [沪深京指数验证摘要 v3](docs/validation_20261118_cn_index_v3.json)：指数日线/周线与个股回归的快照、状态和前缀一致性。
- [长历史验证摘要 v3](docs/validation_20261118_long_history_v3.json)：1991–2026 A 股长历史、父级上下文、子浪规则认证和浪级验证。

## 许可证

Copyright (C) 2026 AT2018cow.

本项目采用 [GNU General Public License v3.0](LICENSE)（GPL-3.0-only）。你可以自由使用、修改和分发；分发修改版时需按 GPL 提供相应源码并保留许可声明。第三方行情数据、依赖和商标仍受各自条款约束。
