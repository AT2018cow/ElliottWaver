# ElliottWaver 中文使用手册

本手册以 1.5.1 为准。新版增加[重复分析复用与逐项进度](#performance)。升级前请先了解[当前浪段](#wave-review)和[五日保留与补图](#brief-storage)。[多指数用法](#multi-index) · [自动选择数据](#auto-recap)。单指数日用入口默认采用经典规则。全时段改进在已保存的历史行情上验收。连续交易品种可配置日内计划停市。 [升级到 1.5.1](#upgrade-to-151) · [美股全时段用法](#us23h-workflow) · [实现与验收状态](IMPLEMENTATION_STATUS.md)

ElliottWaver 从股票、指数和已配置的连续交易品种的 K 线中识别波浪候选，给出规则检查、推进价、失效价和目标区。日常使用直接输入代码，程序根据交易时段生成相应简报，并比对已有判断。单周期深入分析用 `analyze`。

<a id="choose-session"></a>

## 先选交易时段

| 时段 | 什么时候用 | 怎么启动 |
| --- | --- | --- |
| **常规交易时段** | 主要看正式开盘到收盘的走势，沿用常规日周判断和已有历史。 | A 股直接输入代码，如 `elliottwaver 000688.SH`。美股可明确指定 `elliottwaver SPY --session regular`。 |
| **美股每交易日 23 小时** | 想在常规开盘前核对夜盘、盘前是否改变了短线结构，或查看盘后是否触及观察条件。首屏可同时读常规日周背景。 | 有相应 Alpaca SIP 行情权限时，运行 `elliottwaver SPY --session exchange-23h`。 |
| **连续交易** | 分析周末也可能有行情的品种，例如 `BTC-USD`，并按它的日界和维护停市安排数浪。 | 先在 `config.local.yaml` 的 `continuous_instruments` 登记品种，再运行 `elliottwaver BTC-USD`。 |

如果已经用常规盘建立了判断，可以继续用原口径追踪，想知道昨夜发生了什么时，再单独查看同标的的 23 小时简报。两个口径分别归档。查询旧报告时选对应时段，核销时使用原发行口径、同周期的后续行情。只输入美股代码时，程序按当前配置和本地资格选择时段。 [美股时段配置与历史](#us23h-workflow) · [盘中预案核销](#us23h-independent-plans) · [连续交易品种配置](#continuous-instruments)

<a id="multi-index"></a>

## 每天看多个指数

偶尔合看几个指数，直接用一行命令。常用的指数保存一次，以后只需运行 `elliottwaver`，收藏输出目录下的 `index.html`。

```bash
elliottwaver 科创50 科创100 上证指数 SPX NDX
elliottwaver add 科创50 科创100 上证指数 中证1000 创业板指
elliottwaver
elliottwaver show
```

单独输入 `elliottwaver SPX` 仍看原来的单标的简报。默认自选有成员时，无参数命令优先分析自选。清空后恢复使用 `init` 设置的单标的默认值，两者均无则显示帮助。一个成员的自选或组也会生成汇总。`brief`、`intraday`、`history` 沿用各自的单标的默认设置。个股、ETF 和连续交易品种仍单独运行。

### 怎样管理清单

```bash
elliottwaver list
elliottwaver remove 中证1000
elliottwaver group 科创 科创50 科创100 --style 科创
elliottwaver group 宽基 上证指数 沪深300 --style 宽基
elliottwaver group 美股 SPX NDX DJI RUT VIX
elliottwaver group 美股 --benchmark SPX
elliottwaver group 美股
elliottwaver @美股
elliottwaver @科创 @宽基 @美股 科创50
elliottwaver show @美股
elliottwaver group --delete 宽基
```

- `add` 追加到默认自选。`group 名称 代码…` 替换整组，只有组名时查看。组不嵌套，默认自选与分组互不增删。移除成员不删除历史。删除组再创建会开始新的批次比较。
- 输入简称或完整代码。遇到 `000001` 等歧义请明确写 `000001.SH`。同一指数在多组出现也只分析一次。临时组合不改变默认清单。写清单有错误时整次取消，临时分析则保留失败行。
- `elliottwaver add --file reports/my-watchlist.txt` 导入每行一个指数的旧清单，忽略空行及以 # 开头的注释。含个股时请先分出指数。原[自选批量](#47-自选批量)仍按单周期执行并输出 JSON 数组。
- 在运行目录使用 `config.local.yaml` 或 `config.yaml`。清单与生效配置同目录，名为 `watchlists.local.yaml`，无配置时位于当前目录。用 `list` 查实际路径。没有显式代码时可用 `elliottwaver --config ./desk/config.yaml --json` 运行该目录的默认自选。跨目录时给清单命令和分析命令指定同一 `--config`。例如 `elliottwaver @美股 --config ./desk/config.yaml --output-dir ./desk/reports`。

- 如果只用 `init` 设置了默认指数，且默认自选为空，直接运行仍看单指数简报。带上 `--json`、`--refresh` 或 `--output-dir` 时，按该指数生成单成员临时批次，可用 `show --run 批次ID` 回看。

### 从左到右读一行

1. 先读指数、日线主选浪型、方向和位置。端点已确认只说明转折有见证，必要子浪仍可待证。历史数法的运行方向和下一段倾向分别展示。原阶段越界时先重数。没有完整证据时保留待核提示。
2. 看完整周线、15 分钟和 60 分钟各自的行情时间。各市场按本地时段分别执行。常规指数首栏还没到可用时间或休市时，查看标为「只读复盘」的最近可用分时。盘中失败可继续读日线。夜间参考 ETF 不替代原生指数点位。
3. 核对观察价旁的名次、最高价、最低价或收盘价，以及是否含等号。“第 3 名重数”只针对第 3 名。百分比是条件相对本周期最新价的距离，负值表示在其下方。短线和波段观察与正式预案分开，预案同时核对追价上限、失效和期限。
4. 最后一列看相对上次同组报告的变化。临时单查可能插入两批之间，另列“单项前次”及对应日期。行情修订、口径改变、资料不全都要先看原因。仅原排名变化不能证明已经换浪。
5. 可切换卡片查看等距拐点示意图，展开详情查见证及原始归档。筛选后用“还原”恢复全名单。复制单个 HTML 仍可阅读正文、图和前次值。原件链接需保留原目录。打印会显示全部标的。

### 怎样理解跨指数观察

同市场、同日历的可比指数分开统计。SPX 和 NDX 可比较，VIX 单列。看清比较截至日和各项分母，缺资料的行仍在上方。5 日和 20 日收益分别需要连续 6 个和 21 个应有收盘，不向前填缺失行情。相对组内基准的差值用百分点。风格按明确标签等权计算，重叠成员先剔除，个例不能代表整个市场。

方向分布和形态同步依赖当前适用性，搜索受限的候选另列。两项指数形态相似也不能推出绝对浪级相同。突破以前 20 个收盘的严格高低界为准。确认先后只描述可核查的同类条件在何时可见。资料不足可以没有结论。跨指数结果不参与单指数预案、权重和概率计算。

### 查旧报告和排错

- `show` 仅读取已保存的默认报告。`show @美股` 看上一次单独运行该组的报告。`show --run 批次ID` 可读临时批次。自定义输出目录时在 `show` 也带上 `--output-dir`。如果只丢失固定首页，运行 `elliottwaver rebuild` 从已核验的多指数存档重建，不取数、不重发单项简报。需要保留 `multi/catalog.json` 及原批次目录。更改清单后重新分析才会生成新报告。
- 默认首页为 `reports/index.html`。组页在 `reports/multi/groups/<组ID>/index.html`。每次完成的分析在 `reports/multi/runs/<批次ID>/` 保存网页、Markdown、JSON 和校验清单。原标的报告仍在各自代码目录。旧版单指数归档不需要迁移，首次组合比较从第一份汇总开始。
- `elliottwaver @美股 --refresh --json` 请求刷新来源并在标准输出给出一个完整 JSON 对象，路径在标准错误。日常行情遵循来源缓存和发行时钟，历史冻结回放可复用同一请求且通过核验的原件。旧价不会因打开报告重新获得时效。
- 批量退出码 0 表示全部应执行任务完成，1 表示部分失败，2 表示清单或参数错误，3 表示全部失败或汇总未安装。缺失资料先检查行情源、时间和本地历史库。未发行的分析保留浪型和依据，不计入生效预案，也不展示冻结交易条件。首页或目录写入失败时回滚本批次，不改变已发行的单项简报。目录损坏时仍尝试分析清单，暂停跨批比较，保留原目录并提示汇总未安装。

<a id="performance"></a>

### 重复分析与进度（1.5.1）

- **只想看上次结果**，用 `elliottwaver show` 或直接打开已保存的首页。要判断新行情，请重新运行分析。命令和配置保持原用法。
- **一次看多项**，例如 `elliottwaver 000688.SH 000698.SH`。在交互终端，每个周期完成后先显示序号、代码与结果。已核验的日线可以先看，无须等第二个指数。留意状态中的未发行、等待、失败或只读复盘。全名单与跨指数比较以最后的汇总为准。使用 `--json` 或重定向输出时省略逐项进度。
- **重复同一份分析**，经典指数日线和 15 分钟简报会自动尝试读取上次的搜索结果。程序仍按本次时间检查数据、历史、预案和发行资格。分析截止、收件、行情修订、背景、窗口、配置或程序有变化时可能需要重算。相同收盘价或同一根分时栏不保证命中。正式分时与只读复盘分开。日常运行无需固定时间来争取命中。
- **排查差异**，在允许刷新的命令上使用 `--refresh`，例如 `elliottwaver @美股 --refresh`，跳过本次搜索缓存并请求刷新行情。新行情可能改变结果。可丢弃的计算文件在配置的缓存目录下 `analysis-facts-v1/`，最多 24 条、合计 192 MiB，单条内容超过 48 MiB 跳过。缺失或校验失败时重算。历史库、快照和报告有各自的用途，清理计算缓存只需处理该子目录。

[性能验证范围和实测](reviews/analysis-performance-implementation.md)

<a id="wave-review"></a>

## 当前浪段怎么读（1.5.1）

用法不变。运行 `elliottwaver 科创100` 看单项，或用 `elliottwaver 科创50 科创100 SPX NDX` 比较一组。要核对具体依据，用 `elliottwaver brief 科创100 --details`。关注存档期限的用户请先看[五日保留](#brief-storage)。

1. **先看浪型和位置。** 原第一名说明整段历史如何数浪。再看它的最后一段还能不能沿用。系统从极值之后逐栏核对，确认拐点之前就发生的越界也算。过去已经越界的条件不会作为今天的新机会。已完成浪型若缺后继证据，不据此假设立即反转。
2. **分开看短线与波段。** 默认 5 和 20 个交易日分别判断。全池指本轮搜索实际找到的全部合格数法。详情只展开代表、对手和必要见证。增加显示张数不增加搜索预算。搜索受限、只有边界、没有方向代表或存在无法排除的解释时，保留相应限制。候选权重是池内相对值，预算旁注只反映对一次对照的敏感程度。两者都不能当作胜率。
3. **再看领先理由和争议。** 原排名核对未舍入的质量、外观加分、覆盖度和稳定编号。当期选择另看阶段是否仍有效、证据和期限。对手可能排在展示范围之外。分清最高价、最低价和收盘价，严格看等号与每个解释的后果。推进只推进该阶段，重数只结束相应阶段，一方退出无法证明另一方成立。已确认端点也不能证明所有细分。图表上的原排序、正式预案和获批概率各按原政策读取。
4. **查子浪证据的时点。** 日线先出，只查当时已可见的本地材料。正式分时可另用同源 60 分钟和 15 分钟核对具体区间。只读复盘按自己的截止展示，不回写日线、历史或提醒。缺中间栏、来源不符、端点未闭合、展开额度耗尽时看待核原因。闭合腿得到支持也只说明这条腿。
5. **最后对照三条历史。** 例如昨天查分组，今天先单查再查同组，单项比较指向今天单查，上批比较仍指昨天分组。解释演化按原见证和条款追到首次记录，换名次不会重开时钟。行情修订、缺证和同栏先后不明分别处理。查 `elliottwaver history 科创100 --json` 的 `evolution`，或在详细终端查看首次日期、排名和两档状态。未完成观察可出现在最近 50 份之外。

**同价条件再出现时怎么读。** 例如上一个 20 日观察今天到期，今天收盘又发布了同样价位的新观察。用 `elliottwaver history SPX --json` 查看当天的 `evolution.changes`，按 `watch_id` 区分旧窗与新窗。核销当天简报时，旧窗保留到期结果，新窗从下一个合格交易日开始检查。即使之后没有再发简报，也可以用后续快照核对新窗首日是否触及。旧窗因缺数据待补时，同样可单独查看不重叠的新窗。

**冻结反例。** 2026-11-27 的科创 100 样本有 762 个合格候选，原第一名缺后继证据，第 3 名已越界。第 161 名的最低价条件为严格低于 1173.767，等于该价不算。最高价达到 1535.641 则触及另一条边界。先触哪一条会改变解释，同一栏无法判断高低先后。这是核对角色差异的历史例子，没有发行新的交易指令。

结构化输出使用 `brief --json`。日线的 `wave_evidence` 含全池分布、代表、领先依据与分歧，`leg_review` 列核查对象、截止和输入，`evolution` 记录变化及独立观察。组合用各日线的 `review` 与 `changes`。旧简报没有这些字段时沿用原判断，不补写历史。历史实验的分母和限制见[验收记录](reviews/wave-decision-evidence-implementation.md)。

已在本地完成研究且保留验收目录时，可在仓库根运行以下命令。更换代码或期限可以查看该标的的历史分母。普通安装包不带实验原件。[事件与分段说明](protocols/README.md#wave-history)

```bash
.venv/bin/python -m scripts.evaluate_wave_decision_evidence show \
  --run reports/audit-evidence/wave-decision-evidence/run-001 \
  --symbol SPX --horizon 5 --event advance_first
```

## 单指数快速入门

本节适用于 0.9.4 起的单指数日用入口。

只看一个指数时，运行 `elliottwaver 科创50` 或 `elliottwaver SPX`。程序按交易所当地时间和行情延迟选取数据，休市也可查看[最近分时复盘](#auto-recap)。每天看同一指数时，可先运行一次 `elliottwaver init 科创50 --yes`，以后在该配置目录运行 `elliottwaver`。输入 `000001` 等沪深有歧义的代码时，交互终端会列出完整代码供选择，脚本请直接写 `000001.SH` 或 `000001.SZ`。

| 想知道什么 | 在哪里看 |
| --- | --- |
| 今天的判断有多确定 | “判断”列主选、必要结构的核实进度以及合格池中的近分反向或未定解释；“行情”给出实际和应见时间。 |
| 下一根栏看什么 | “下一观察”注明价格、日线收盘或高低价、是否含等号，以及满足后哪些数法推进、失效或需要重数。只有结构边界时会注明缺少推进证据。 |
| 短线和波段各等多久 | “短线”核查日线下一步，“波段”核查完整周线背景及已证日周关系。两档显示当次判断的观察截止日，默认是 5、20 个交易日。已有正式预案时，收盘触发条件旁会列出指数追价上限，并给出原失效条件。 |
| 昨天的条件后来怎样 | “与上次相比”和“上次的观察”独立核对原价位。收件晚、区间缺证、同栏双向触及、历史修订及更换政策分别注明。完整原始见证在报告和 `history --json` 的 `index_decision` 中。 |
| 在哪里核对图和来源 | 收藏 `reports/<完整代码>/index.html`。首页按各自数据截止列出已核验的日线与盘中结果，可打开当时的波浪图、依据与历史比较。仅生成 JSON 时可查看原始证据字段。 |

`--top-k` 控制展示详略。经典单指数预案先在已找到的合格候选中检查近分反例，候选数与得分都不能当作概率。搜索触及上限时，合格池只代表当次已检查的范围。任何一套数法达到结构边界时，其他数法仍需自己的条件及证据。旧版归档仍可查阅；只有保存了新字段的报告才有逐项跨日观察记录。[设计与验收](reviews/2026-12-02-single-index-decision-acceptance.md)

连续两天看到同一条件时，可以按“上次的观察”所列的首次日期打开原报告。即使今天的五日、二十日观察窗口向前滚动，昨天已留下的假设仍按原报告的两个截止日核销。短线已到期而波段仍在等待时，两种状态会分别显示。

收盘后，日栏会等到该行情源的名义可用时点才开始核对。新窗口和旧窗口不再重叠时，同一条件可以开启一轮新的观察，旧窗口仍保留待补的证据。盘中没有日线预案时，仍会显示 15 分钟主选和它的搜索状态。

### 按两次收盘读同一条观察

1. **先看它要求你重新核对什么。** 科创 50 的冻结回放中，2025 年 8 月 18 日的报告要求在日线最低价低于 877.69 时，给主选和第 2 名重新数浪。最低价恰好等于 877.69 时继续观察。报告把这条标为「仅观察」，同时注明当日没有发行新预案。
2. **次日对照原来的截止日。** 8 月 19 日的报告显示，两条旧观察均「仍在等待」，并已连续核到 8 月 19 日。若要核对这批旧观察的到期日，打开 8 月 18 日原报告。该份报告列出的短线截至 8 月 25 日、波段截至 9 月 15 日，和 8 月 19 日新首屏列的日期各有用途。
3. **需要证据时再展开。** 从 `reports/000688.SH/index.html` 打开原报告，查看「核对依据」里的极值栏、确认栏和确认可见时间。要在终端重新分析并展开依据，运行 `elliottwaver brief 000688.SH --details`。要找本地已登记的日线报告路径和已保存的观察记录，运行 `elliottwaver history 000688.SH --timeframe 1d --json`。查看冻结回放的历史时加 `--mode frozen`。[样例与试读记录](reviews/2026-12-02-single-index-decision-acceptance.md#真实试读与前向采集)

目录：

- [先选交易时段](#choose-session)
- [单指数快速入门](#单指数快速入门)
- [美股全时段用法](#us23h-workflow)
- [连续交易品种](#continuous-instruments)
- [从 0.8.0 升级到 0.9 系列](#upgrade-from-08)
- [1. 先运行起来](#1-先运行起来)
- [2. 安装与环境检查](#2-安装与环境检查)
- [3. 股票代码与 K 线周期](#3-股票代码与-k-线周期)
- [4. 分析 A 股与美股](#4-分析-a-股与美股)
  - [经典数浪与旧增强引擎](#431-经典数浪与旧增强引擎)
  - [收盘摘要与历史查询](#45-一页收盘摘要-brief)
  - [单指数短线与波段预案](#461-单指数短线与波段预案)
  - [自选批量、到期结算和支持矩阵](#47-自选批量)
  - [离线评估与概率校准](#48-离线评估与概率研究)
  - [盲标与一致性评分](#49-盲标导出与一致性评分)
- [5. 找到并查看报告](#5-找到并查看报告)
- [6. 怎么理解分析结果](#6-怎么理解分析结果)
- [7. 日期、时间和锚点](#7-日期时间和锚点)
- [8. 保存快照与离线分析](#8-保存快照与离线分析)
- [9. 历史回放](#9-历史回放)
- [10. 配置与批量处理](#10-配置与批量处理)
- [11. 常用参数速查](#11-常用参数速查)
- [12. 常见问题](#12-常见问题)

<a id="continuous-instruments"></a>

## 连续交易品种

在 `config.local.yaml` 的 `continuous_instruments` 中登记品种后，日常输入 `elliottwaver BTC-USD` 即可。正常交易期间先生成日线简报，再尝试生成 15 分钟简报。两种周期分别与同源历史比较，从 `reports/BTC-USD/index.html` 可以查看归档。用 `elliottwaver history BTC-USD` 列出本地历史，用 `elliottwaver analyze BTC-USD --timeframe 1w` 查看周线数浪。连续品种沿用经典规则、结构证据、日周或盘中背景、推进和失效条件。指数专用预案、成分股背景和已校准概率的支持范围见状态文档。 [实现与验收状态](IMPLEMENTATION_STATUS.md)

连续品种的首页顶部显示已验证的「本次报告」，其余最新报告按来源、周期和模式列出。切换来源后，即使替换来源的数据截止较早，也能在顶部直接打开本次输出。`history` 仍只查询当前来源，旧来源报告可在同一首页浏览。

### Coinbase Exchange 公共行情

把以下内容合并到本地配置。`product` 写交易所给出的产品 ID，`tick_size` 写价格最小变动单位。适配器取数前会检查产品 ID、币种和价格步长。示例使用公开接口，无需 API 密钥。添加同一交易所的新产品只需要再登记一项。 [产品元数据](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-single-product) · [K 线接口](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles)

```yaml
continuous_instruments:
  BTC-USD:
    adapter: coinbase
    venue: COINBASE
    product: BTC-USD
    quote_currency: USD
    tick_size: 0.01
    volume_unit: BTC
  ETH-USD:
    adapter: coinbase
    venue: COINBASE
    product: ETH-USD
    quote_currency: USD
    tick_size: 0.01
    volume_unit: ETH
```

全天候品种默认以 UTC 00:00 划分日线，周线从周一开始，覆盖周末。可配置 `calendar.day_start_utc_hour`、`calendar.week_start`（周一为 0，周日为 6）、`calendar.delay_seconds` 和 `calendar.closed_dates`。整日停市用会话起始日登记。已登记停市从期望网格中排除，其他缺栏按数据缺口处理。跨午夜的日线仍使用开盘所在日期作为会话标签。带时区的 `--anchor` 按所在会话判定是否落在 `--start` 和 `--end` 之间。连续品种的日期型 `--as-of` 取该会话完成并达到名义可用的时刻，精确截止时间请带时区。历史查询中的源标识会随产品、场所、数据口径或日历配置变化。

Coinbase 支持 `1m`、`5m`、`15m`、`60m` 和 UTC 原生日线，`30m`、非 UTC 午夜日线和周线由完整子栏生成。`intraday_history_days` 默认是 21 天。日线和周线回看范围使用 `analysis.history_years`，细粒度源的聚合读取受 100,000 根源栏上限约束。程序根据所请求时段内的停市边界选择源周期。实时重复扫描复用历史缓存，并补取已知缺栏和更新时间靠后的 K 线。需重新检查全部请求范围时，在 `brief`、`analyze` 或 `data fetch` 中加 `--refresh`。

### 日内计划停市

在品种的 `calendar` 中登记一次性停市或重复维护时段。区间包含停市起点，复市时刻进入下一交易时段。`planned_halts` 接受带时区的绝对时间。`recurring_halts` 使用 UTC 钟点与起始日的 UTC 星期编号，结束钟点比起点早时跨到次日。适用日期含首尾两日。交易所使用夏令时或调整交易时段时，可按公告分别登记适用日期段。

```yaml
calendar:
  planned_halts:
    - start_at: '2025-01-08T00:07:00Z'
      end_at: '2025-01-08T00:20:00Z'
  recurring_halts:
    - start_utc: '22:00'
      end_utc: '23:00'
      weekdays: [0, 1, 2, 3, 4]
      effective_from: '2025-01-01'
      effective_through: '2025-02-28'
```

停市前后的 K 线保留原来的时钟网格。上例 15 分钟线的两个边界栏分别覆盖 00:00–00:07 和 00:20–00:30，必须有精确匹配的源栏或完整的更细周期源栏。停市期间自动入口显示日线，复市后等首根栏达到可用时间才运行盘中分析。应有栏仍未收到时，实时报告保留缺栏状态。聚合日线保留名义收盘时间，计入当天全部可交易子栏。

如果开盘起就停市，日线和周线的新观察窗从第一段可交易时间算起。停市期间发行并不会跳过尚未开始交易的整场。比较盘中条件时，只有落在条件生效期内的缺栏才会使首次触达待核。上例缺失的 00:00–00:07 栏，不影响 00:10 才生效的条件。

### 导入任意连续品种

CSV 示例自带品种代码和数据口径配置，价格必须为正数。`start_at` 使用带时区的 ISO 8601 时间，表示 K 线的起点，通过 `options.timeframe` 推算常规结束时间。停市切断的原生栏，应另填带时区的 `end_at`，并给出实际交易片段的 OHLC。成交量列可省略或留空。填写 `volume_unit` 后，有实测量的区间可参与量能分析。只提供收盘时，四个价格都填收盘价并将 `range_source` 标为 `CLOSE_ONLY`。含临时栏的文件可用 `is_final=false` 将对应行排除。

```yaml
continuous_instruments:
  DEMO-24H:
    adapter: csv
    venue: EXAMPLE
    product: EXAMPLE-PRODUCT
    quote_currency: USD
    tick_size: 0.01
    source_id: example-ohlc-v1
    options:
      path: data/example-15m.csv
      timeframe: 15m
```

```csv
start_at,open,high,low,close,volume
2025-01-04T00:00:00Z,100,102,99,101,
2025-01-04T00:15:00Z,101,103,100,102,
```

相对路径以配置文件所在目录为准。上面两行只演示格式，实际分析需提供足够历史数据。细周期可合成较粗周期，日线文件可再合成周线。CSV 输出标记为冻结数据回放，默认按文件中最新可用的完整栏生成对应周期报告。多个数据版本需要独立历史时，使用不同的 `source_id` 或新代码。运行 `elliottwaver data fetch DEMO-24H --timeframe 1d` 保存快照，再使用 `elliottwaver replay <快照ID>` 逐栏回放。

### 接入另一个行情服务

实现 [`ContinuousAdapter`](../src/elliottwaver/data/continuous_adapters.py) 并通过安装包的 `elliottwaver.continuous_adapters` 入口点注册。入口点工厂接受 `instrument, spec, data`，返回声明了 `native_timeframes`、`parser_version` 和 `historical_only` 的适配器。`candles(timeframe, start, end)` 返回以 UTC 可换算时间标记的 `Candle`，查询区间是左闭右开。在线适配器需核对实际产品、排除仍可能变化的临时栏，并记录各批响应的实际收到时间。只提供回顾数据时设置 `historical_only = True`，这类数据只用于冻结回放的分析和核销。例如在数据包的 `pyproject.toml` 注册入口点，再用 `adapter: example` 登记品种。

```toml
[project.entry-points."elliottwaver.continuous_adapters"]
example = "my_market_data.elliott:make_adapter"
```

第三方适配器必须配置非机密的 `source_id`，例如 `public-spot-v1`。`source_id` 和公开 `options` 一起区分行情、缓存和历史。认证凭证由适配器从环境读取。若环境配置或供应商权限变化会切换上游行情，应同步更新 `source_id`。

交易日历、缺栏检查、完整子栏聚合、快照和分析由 EliotBot 处理。适配器提供停市边界的短栏时，在 `Candle.end_at` 写入源数据证明的结束时间。计划停市按配置维护，临时中断或未登记的交易日历变化须结合来源核对。

<a id="upgrade-from-08"></a>

## 从 0.8.0 升级到 0.9 系列

1. **原来的命令照用。** 升级后仍可输入 `elliottwaver 000688.SH` 或 `elliottwaver SPX`。交易中先出日线，再出可用的 15 分钟分析。原有行情源、缓存和输出设置可保留，仍从 `reports/<标的>/index.html` 看报告。沿用原工作目录和缓存配置，并保留原路径上的旧报告，历史索引就能继续使用。无需重新运行 `init`。 [升级安装](#从已有安装升级) · [报告位置](#5-找到并查看报告)
2. **同一条命令多查了什么。** 经典规则会进一步查证截短、延长、楔形角色、平台和三角形亚型、双重及三重复合调整的内部结构。还会区分已核实的父子浪和只有几何轮廓的解释。因此，即使输入相同，主备、确认状态和条件价也可能和 0.8.0 不同。例如锯齿 C 的端点已闭合，但 5–3–5 必要细分未证时，会写「轮廓已闭合 · 必要结构待证」。`brief 000688.SH --details` 或网页中的「核对依据」可查看相关证据。「搜索受限」表示没有查完，不等于数法违反规则。 [结果解读](#6-怎么理解分析结果)
3. **新旧历史怎么比较。** 在同标的、同周期、同来源、同复权口径和同模式下，新简报可与已有记录比较。升级后的可比记录若标 `CONFIG_CHANGED`，说明引擎或配置变了，不能只凭主选不同就认定行情换浪。若要观察同一套规则下数浪如何演变，用同一版程序对原来的行情快照重跑，显式设置 `analysis.engine_profile: classical_v1`，把结果保留为冻结回放。旧发行报告不会被新报告覆盖。 [历史对比](#45-一页收盘摘要-brief) · [离线快照](#8-保存快照与离线分析)

## 1. 先运行起来

安装对应市场的依赖后，在保存配置和报告的工作目录执行。以下以科创 50 为例。[安装步骤](#2-安装与环境检查)

```bash
.venv/bin/elliottwaver 000688.SH
```

<a id="auto-recap"></a>
#### 自动选择数据和只读复盘

只输入代码、自选或分组即可。每次先看最近可用的正式日线和完整周线，短线和波段预案默认分别看 5 和 20 个交易日。常规时段的股票、ETF 和指数还会按以下方式选择分时。多指数共用同一行情截止，各市场分别计算。以下示例按交易所当地时间和默认延迟，假定行情齐全。

| 运行时间 | 15 分钟与 60 分钟背景 |
|---|---|
| 盘前、周末、节假日、首栏尚未可用 | 只读复盘上一个有可用数据的交易日，标明日期 |
| A 股 09:45 起、美股常规盘 10:05 起，交易中 | 正式盘中分析，只使用已结束且达到可用时间的栏 |
| A 股午休 | 只读复盘至 11:30，不跨午休拼栏 |
| A 股 15:01 | 分时可到 15:00，正式日线通常仍为前一交易日，默认 15:20 起核对当日日线 |
| 美股普通收盘日 16:10 | 分时可到 15:45，16:20 起核对 16:00 末栏。原生美股日线按次日当地零点加缓冲核对，提前收盘日按日历调整分时 |

「只读复盘」显示在终端和报告首页，多指数 JSON 中标为 `RECAP`。它会增加一次分时读取和分析，可保存输入快照，不发行盘中简报、不写入盘中判断历史、不触发预案。分时比正式日线更新或日线未取得时，仅在该日截至应见时刻每栏都具备可核的原始和分析区间时，展示「分时临时汇总」的开、高、低和末价。它不参与日周数浪、确认或预案。小时行情足够聚合但不足以数浪时，单独标明背景不可用。

缺应见末栏或行情源失败会提示复盘不可用，仍可看已取得的日线。只需日线可用 `elliottwaver brief SPX --timeframe 1d`。美股 23 小时、VIX 特殊发布时段和连续品种沿用各自的时段与权限规则。

- **有旧简报**就在对应周期下显示与上次相比的变化。比较使用同标的、同周期、同来源与复权口径的本地实时简报。指数盘中确认使用当时已经发行并有效的日线预案，首次盘中运行时可以看到波浪判断，新发行的预案从自己的有效观察窗开始跟踪。

沪深京指数日线用新浪，盘中默认用腾讯。美股指数默认用 Yahoo。美股个股沿用 Alpaca 配置，选用免费 Yahoo 时可传 `--config config.free.example.yaml`。日常命令、`analyze` 和 `data fetch/inspect` 按 `--config`、当前目录的 `config.local.yaml`、`config.yaml` 的顺序选择配置文件。共享的 `output.formats` 可以包含 PNG，简报沿用其中的 HTML 和 Markdown，详细分析按配置导出 PNG。

0.9.2 在境内指数的单代码入口区分「当日日线待更新」与「主源缺少所需日线」。程序的核查时点按交易所收盘和配置的缓冲计算，不是行情源承诺的发布时间，真实接收时间未知时不会猜测。主源未提供合格数据时，不会用上一日的行情充当本次新报告。若本地有可核验的上一份实时日线简报，终端直接提供其链接。日线和盘中各自报告结果。历史库不可用时仍显示已取得行情的本次分析，但不发布新简报，也不据此追踪旧预案。备用日线源默认关闭。 [当前验收证据](reviews/search-usability-implementation.md#su-e-日线诊断与二源资格)

科创 50 和科创 100 已取得一次同日的新浪、东方财富新日线配对，并读回验证。收据只对应各自的指数与会话，不表示更早时刻已到栏，也不代表运行时已经自动切源。默认仍用新浪。 [11 月 30 日实收证据](reviews/search-usability-implementation.md#2026-11-30-同日双源补采与-su-v7)

单指数首屏的「与应见时段核对一致」要求最新 K 线的起点和终点都与适用时框一致。由日线合成的周线还必须保存完整日线组件。静态观察价另行核对生成它的历史端点栏和确认栏，因此最新栏已核对也不代表一定有可核观察价。经典引擎下的个股仍使用个股摘要。

### 单独查看某一项

`brief 000688.SH --details` 展开规则与诊断，`brief 000688.SH --open` 打开日线图表。`intraday 000688.SH` 单独查看盘中，`history 000688.SH` 查看历次简报，`history 000688.SH --json` 可查各报告的完整路径。若希望这些单项命令也省略指数代码，才需要运行 `init 000688.SH` 保存默认指数。

`brief --help` 显示常用选项，`brief --help-all` 列出高级选项。

### 临时查看个股或周线

```bash
.venv/bin/elliottwaver brief 600519.SH --format json
.venv/bin/elliottwaver brief 000300.SH --timeframe 1w --format json
```

第一条命令查看贵州茅台的日线主分析和最近完整的周线背景。第二条命令用周线分析沪深 300。两条命令都从新浪取数，需要联网，无需密钥。终端显示中文摘要及报告入口，原始报告归档只保存 JSON。需要看 K 线图时，可去掉 `--format json`，加 `--open` 打开默认生成的网页摘要。

配置 Alpaca 后，可用 `.venv/bin/elliottwaver brief AAPL --feed sip --format json` 查看美股日线摘要。[美股配置与示例](#42-美股)

每天先核对行情日期和数据状态，再看主备浪型、目标区和改变判断的价位。摘要显示「判断尚不明确」时，先保留多种解释。来源不可用时可指定已有快照复查原行情。[报告阅读顺序](#45-一页收盘摘要-brief) · [快照复查](#8-保存快照与离线分析)

没有网络时，先运行合成行情演示。将终端打印的完整「快照」ID 填入变量，再生成离线摘要。

```bash
.venv/bin/elliottwaver demo --symbol 600519 --timeframe 1d
DEMO_SNAPSHOT_ID='替换为演示命令打印的完整快照ID'
.venv/bin/elliottwaver brief 600519 --offline --snapshot "$DEMO_SNAPSHOT_ID" --format json
```

演示使用合成行情，`brief` 会显示「使用已保存行情回放」及决策截止时刻。真实快照的离线用法见[保存快照与离线分析](#8-保存快照与离线分析)。

## 2. 安装与环境检查

新机器需要 Python 3.11 或更高版本。发布验证使用 Linux / Python 3.12。

### 从源码安装日用版

```bash
python3 -m venv .venv
.venv/bin/python -m pip install '.[cn,us]'
.venv/bin/elliottwaver --version
.venv/bin/elliottwaver doctor --market CN
.venv/bin/elliottwaver doctor --market US
```

### 从已有安装升级

<a id="upgrade-to-140"></a>
<a id="upgrade-to-150"></a>

<a id="upgrade-to-151"></a>

**从 1.5.0 或 1.4.0 升级到 1.5.1**，安装新版后继续在原工作目录运行，无需初始化、迁移配置或重建历史。旧报告可继续回看和比较。首次运行可能需要重新建立计算缓存。绑定包源码指纹的资格和验证记录需要重新核验。

- 只想回看自选组合，运行 `elliottwaver show`。想获取最新判断，仍运行 `elliottwaver` 或指定代码。
- 只看盘中，运行 `elliottwaver intraday 000688.SH`。这条命令不更新日线。需要当前日线补证及组合对照时，使用原自动入口。
- 日线行情未变时，收件证据和历史仍可能变化。自动模式保留完整检查。查看[复用范围和刷新方法](#performance)。

**从 1.3.0 升级到 1.5.1**，继续使用原工作目录、配置、自选、分组、缓存和历史库。日常命令不变，无需重新初始化。旧简报仍能用于前次比较和核销。旧记录没有的浪段证据和演化字段不会自动补算。

1. **先决定是否保留旧报告文件。** 第一次成功发布就可能清理过期文件。要保留全部文件，请先按[五日保留](#brief-storage)关闭清理或自行归档。
2. 按[安装步骤](#从发布-wheel-安装)校验并安装新版。运行 `elliottwaver --version` 确认显示 `1.5.1`。如果使用美股全时段的实时资格，请重新核验与包源码指纹绑定的资格。
3. 单项运行 `elliottwaver SPX`，组合运行 `elliottwaver 科创50 SPX NDX`。先读当前浪段和两个期限，再看与上次的变化。要查证据用 `elliottwaver brief SPX --details`，需要新简报带图用 `elliottwaver brief SPX --charts`。

<a id="upgrade-to-130"></a>

**从 1.2.0 升级到 1.3.0** 时，保留配置、行情缓存、单标的历史库、旧报告和发行回执。首次多指数运行建立独立的组合历史，旧单项报告仍可用于各自的历史对比。原单项入口 `reports/<代码>/index.html` 继续可用，组合首页为 `reports/index.html`。

- 不建立默认自选时，直接运行仍使用 `init` 中的指数。执行 `elliottwaver add 科创50 SPX` 后，直接运行将分析这两项。随时可用 `elliottwaver 科创50` 单独查看。清单另存于配置旁的 `watchlists.local.yaml`。
- 常规品种在非交易时间也会尝试读取分时，可能增加用时。脚本若只要日线结果，可用 `elliottwaver brief SPX --timeframe 1d --json`。多指数 JSON 是带有 `rows` 的批次对象，旧 `watchlist` 的 JSON 数组格式不变。
- 组合报告不迁移单项发行历史。回退旧程序前保留整个报告目录、缓存和清单，旧程序不能管理新增的组合历史。

<a id="upgrade-to-120"></a>

从 1.1.2 升级到 1.2.0 时保留原配置、缓存和报告路径。新版打开历史库时自动添加归档时段索引列，已有快照、报告和发行回执继续按原身份读取。需要回退时使用升级前的历史库备份。美股自动全时段资格绑定程序指纹，已采用全时段的账户需在新版重新核验；资格暂不可用时，新全时段报告暂停发行。默认独立预案政策为 `OBSERVATION_ONLY`。 [三种时段怎么选](#choose-session) · [独立观察与核销](#us23h-independent-plans) · [版本验收](reviews/v1.2.0-release-validation.md)

<a id="upgrade-to-112"></a>

从 1.1.1 升级到 1.1.2，不需新增参数、改配置或迁移历史库。旧报告和发行回执不会被回写。重跑冻结简报或核销时，VIX 原始与分析价格矛盾会阻断新的目标或失效结论，已确认的触发保留。全时段新时槽只缺合格成交但有无成交凭证时，可继续分析已有价格，信号时间仍以实际价格栏为准。依赖旧行为生成的全时段研究标签应重算。自动全时段资格仍绑定程序源码指纹，已有资格需用新版重新核验，不会静默回退到常规盘。 [补丁验收](reviews/v1.1.2-release-validation.md)

<a id="upgrade-to-111"></a>

从 1.1.0 升级到 1.1.1，日常命令、数浪逻辑和报告格式不变，可保留原配置、缓存、报告及已迁移的历史库。独立登记的自动全时段资格绑定安装包的源码指纹，需要用新版重新核验才会生效。已采用 `auto` 全时段但只有旧版凭证时，新发行会暂停，不会静默回退，原历史和已发行报告仍可读取。 [补丁版验收](reviews/v1.1.1-release-validation.md)

<a id="upgrade-to-110"></a>

从 1.0.1 升级到 1.1.0 时保留原有配置、缓存和报告目录。仍可按原口径使用日常命令。若需要保留回退能力，请在新版本首次写入历史前先备份 SQLite。回退旧版时使用升级前的备份，不用旧版写迁移后的库。未获相应账户资格时，默认仍用常规盘。同一标的的常规盘与全时段报告不是同一行情口径，不宜直接归因于行情变化。 [美股全时段用法](#选择股票或-etf-的全时段行情) · [离线发布验收范围](reviews/v1.1.0-release-validation.md)

<a id="upgrade-to-101"></a>

从 1.0.0 升级至 1.0.1，命令、配置及报告和快照格式不变。保持原缓存与报告路径即可读回旧档，无需迁移历史库。新简报和重算使用修正后的时点和核销口径，旧报告和回执不会被回写。 [1.0.1 版本说明](../CHANGELOG.md#release-101)

<a id="upgrade-to-100"></a>

从 0.9.4 升级到 1.0.0 时，可继续使用已有的日常命令和配置文件。保留原缓存与报告目录可继续通过历史索引读回旧快照、简报和发行回执。旧发行记录仍按保存的条件和时点核对。新装第三方连续行情适配器时，按文档填写 `source_id` 并将上游选择写入公开 `options`。换源后的历史按新的行情身份记录。 [版本说明](../CHANGELOG.md#release-100) · [配置与接入](#continuous-instruments)

0.6.0 起项目更名为 **ElliottWaver**：Python 包为 `elliottwaver`，CLI 命令为 `elliottwaver`，环境变量前缀为 `ELLIOTTWAVER_`，默认快照目录为 `.cache/elliottwaver/`。旧版 `eliot` 命令和 `ELIOT_` 环境变量不再保留兼容别名。

已有 `.venv` 并通过源码安装时，从更新后的源码目录重新安装。

```bash
.venv/bin/python -m pip install -e '.[cn,us]'
```

从 0.8.0 至 0.9.3 升级到 0.9.4，可沿用旧缓存和旧报告的原路径。`brief`、`intraday`、`analyze`、`history` 和 `watchlist` 单项入口仍可使用。保留旧缓存和旧报告原路径，历史索引才能继续找到它们。能读旧档不等于新旧数法可以直接归因于行情变化，先看历史比较中的规则和配置状态。 [升级速览](#upgrade-from-08) · [版本说明](../CHANGELOG.md#release-094) · [报告目录说明](../reports/README.md)

只有仍在使用 0.6.0 更名前的默认缓存 `.cache/eliotbot` 时，才需要留意缓存路径变化。可在配置里用 `cache.directory` 指向旧缓存，不必移动目录。

### 从发布 Wheel 安装

从已发布版本下载对应的 wheel 和同名 `.sha256`，放在同一目录。以下命令以 1.5.1 为例。安装依赖需能访问所用 Python 包源。首次运行请在有写权限的工作目录执行。 [发行包](https://github.com/AT2018cow/ElliottWaver/releases)

```bash
python3 -m venv .venv
sha256sum -c elliottwaver-1.5.1-py3-none-any.whl.sha256
.venv/bin/python -m pip install './elliottwaver-1.5.1-py3-none-any.whl[cn,us]'
.venv/bin/elliottwaver --version
.venv/bin/elliottwaver demo --symbol 600519.SH
```

单市场安装可选择 `[cn]` 或 `[us]`。用源码包可运行 `scripts/` 中的研究、回放和验收脚本。开发和测试用 `-e '.[dev,cn,us]'`。

如果之前装过同版本的本地验收 wheel，且所需依赖已安装，获取正式包后可先对比 SHA-256。文件校验值有差异时，核对正式包的校验值后用 `.venv/bin/python -m pip install --force-reinstall --no-deps ./elliottwaver-1.5.1-py3-none-any.whl` 更新。

### 完全免费、无需 API Key

复制 [config.free.example.yaml](../config.free.example.yaml) 后可直接使用：

```bash
cp config.free.example.yaml config.free.yaml
.venv/bin/elliottwaver brief 600519.SH --config config.free.yaml
.venv/bin/elliottwaver brief AAPL --config config.free.yaml
```

- 沪深个股/指数：Tencent 免费分钟线，无需 Token。
- 美股个股/ETF/指数：Yahoo 免费 chart，无需 Token。
- 沪深个股 `5m/15m/30m/60m` 历史回补可把 `cn_equity_intraday_feed` 改为 `baostock`；BaoStock 没有 1m，也不提供指数分钟线。
- 免费接口无 SLA；Yahoo 15m/30m/60m 有少量缺口时使用 `--allow-gaps`，报告会保留 `ALLOWED_GAPS`。

### 环境检查与锁定依赖

如需使用本项目记录的依赖版本：

```bash
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip install --no-deps -e .
```

锁定文件记录本次 Python 3.12 / Linux 环境的完整安装版本；其他系统仍需满足相应包的安装条件。

`doctor` 会列出依赖版本、支持的周期、浪型，以及是否配置 Alpaca 凭证：

| 字段或现象 | 含义 |
| --- | --- |
| `supported_patterns` | 引擎支持的浪型，包括推动浪、锯齿、三角形、平台、楔形和 WXY |
| `alpaca_credentials_configured: false` | 未配置美股凭证；不影响 A 股和离线演示 |
| `kaleido: null` | 未安装 Plotly 的 PNG 导出依赖；不影响 HTML、Markdown 或 SVG 渲染器的 PNG |
| `network_smoke: NOT_RUN` | 该命令没有测试网络，也没有验证真实行情权限 |
| `index_timeframes: ["1d","1w"]`；`bj_live: INDEX_ONLY` | 指数只支持日线/周线；北交所仅指数接入，个股未启用 |

不想每次输入 `.venv/bin/` 时，可以在当前终端激活环境：

```bash
source .venv/bin/activate
elliottwaver analyze 600519 --timeframe 1d
```

下面仍保留完整路径，便于直接复制。

## 3. 股票代码与 K 线周期

沪深股票可以输入 `600519`、`600519.SH`、`sh600519`、`000001`、`300750` 等形式。美股使用 `AAPL`、`MSFT` 等代码，已明确支持的股份类别别名包括 `BRK-B` → `BRK.B`。最终证券身份还会由行情源核验。

沪深京指数使用 `000688.SH`、`sh000688`、`399001.SZ`、`899050.BJ` 等形式。`000001` / `000001.SZ` 是平安银行，`000001.SH` 才是上证指数；上证指数必须带 `.SH` 后缀或 `sh` 前缀。当前识别规则为：

| 范围 | 识别为指数 | 示例 |
| --- | --- | --- |
| 上证指数 | `SH000*` | `000001.SH`、`000300.SH`、`000688.SH` |
| 深证指数 | `SZ399*` | `399001.SZ`、`399006.SZ` |
| 北证指数 | `BJ899*` | `899050.BJ` |

`SZ000*` 仍是深市个股，`SH688*` / `SH689*` 仍是科创板个股。`SH880*` 同花顺行业指数当前不接入。沪深指数默认使用日线和周线。配置 `data.cn_index_intraday_feed: tencent-cn-index` 可免费使用盘中周期，也可选择 `tushare-cn-index` 并提供 `TUSHARE_TOKEN`。未配置盘中源时返回 `INDEX_INTRADAY_UNSUPPORTED`。

当前线上范围为沪深 A 股、沪深京指数与美股个股；北交所个股尚未接通，港股尚未实现。

| 周期 | 参数 | 示例 |
| --- | --- | --- |
| 日线 | `1d`，默认值 | `elliottwaver analyze 600519 --timeframe 1d` |
| 周线 | `1w` | `elliottwaver analyze 600519 --timeframe 1w` |
| 小时线 | `60m` 或 `1h` | `elliottwaver analyze 600519 --timeframe 1h` |
| 30 分钟 | `30m` | `elliottwaver analyze 600519 --timeframe 30m` |
| 15 分钟 | `15m` | `elliottwaver analyze 600519 --timeframe 15m` |
| 5 分钟 | `5m` | `elliottwaver analyze 600519 --timeframe 5m` |
| 1 分钟 | `1m` | `elliottwaver analyze 600519 --timeframe 1m` |

表格中的短命令需要先激活虚拟环境。月线和 4 小时线不能作为当前主分析周期。指数的分钟线和小时线需要配置相应盘中行情源。沪深个股默认使用新浪分钟源，也可配置 Tencent、BaoStock 或 Tushare。 [免费配置示例](../config.free.example.yaml)

每次调用分析一个主周期。A 股小时线不跨午休；美股分钟/小时线从常规交易时段（RTH）开盘对齐，收市前可能保留不足整小时的尾段。周线先对日线进行复权，再聚合完整交易周，尚未结束的周不会纳入。

分钟历史长度由供应商实际返回范围决定。增加 `history_years` 或指定更早的 `--start`，不能保证取到供应商未提供的分钟数据。

## 4. 分析 A 股与美股

### 4.1 沪深 A 股

无需 API key。日线、周线、小时线和分钟线使用同一命令：

```bash
.venv/bin/elliottwaver analyze 600519
.venv/bin/elliottwaver analyze 000001 --timeframe 1w
.venv/bin/elliottwaver analyze 300750 --timeframe 1h
.venv/bin/elliottwaver analyze 600519 --timeframe 15m --top-k 5
```

默认显示最多 3 个达到门槛的候选，`--top-k` 可以设为 1–20；增加这个值不会强行生成候选。

希望重新从行情源获取数据时使用：

```bash
.venv/bin/elliottwaver analyze 600519 --timeframe 1d --refresh
```

`--refresh` 跳过缓存复用，不会删除旧快照。

### 4.2 美股

首次使用时，在项目根目录创建 `.env`。已有该文件时直接编辑，保留原有配置：

```bash
cp -n .env.example .env
```

填写以下内容，使用与密钥对应的 paper 或 live 账户端点：

```dotenv
ALPACA_API_KEY=你的密钥
ALPACA_API_SECRET=你的密钥密码
ALPACA_API_ENDPOINT=https://paper-api.alpaca.markets
```

live 端点为 `https://api.alpaca.markets`。配置文件从当前工作目录读取，因此应在项目根目录执行示例。

```bash
.venv/bin/elliottwaver doctor --market US
.venv/bin/elliottwaver brief AAPL --feed sip
.venv/bin/elliottwaver analyze AAPL --feed sip
.venv/bin/elliottwaver analyze MSFT --timeframe 1h --feed sip
.venv/bin/elliottwaver analyze AAPL --timeframe 15m --feed iex
```

默认使用 `sip`；`iex` 必须显式指定，或通过配置修改。需要账户具有所选 feed 的访问权限，权限失败会报错，不会自动更换 feed。不同 feed 的结果会标记来源并分别缓存。

取数前会先核对 Alpaca 资产端点返回的资产 ID、`us_equity` 类别和规范代码；返回不同标的时会在发出 K 线请求前终止。`BRK-B` 与 `BRK.B` 会解析到同一个资产。`data fetch` 会输出快照 ID、feed、复权口径、行情截止、分析截止和最后可用时刻。回执的 `mode` 描述请求的数据范围，传 `--end` 或 `--as-of` 即为 `FROZEN_DATA_REPLAY`，即使现在联网下载也不代表历史决策时已经收到。可用 `data inspect` 复核来源，再用 `brief --offline --snapshot` 或 `analyze --offline --snapshot` 离线复跑：

```bash
.venv/bin/elliottwaver data fetch AAPL --timeframe 1d --feed sip
.venv/bin/elliottwaver data inspect <snapshot-id>
.venv/bin/elliottwaver brief AAPL --offline --snapshot <snapshot-id> --feed sip
.venv/bin/elliottwaver analyze AAPL --offline --snapshot <snapshot-id> --feed sip
```

离线入口会拒绝与快照不同的 feed 或标的。`brief` 的 JSON、Markdown、HTML 和终端摘要都会显示 `feed`、`adjustment`、`market_asof`、`as_of` 和 `mode`；批量自选也会在每条记录中保留来源和单项失败。

常规盘原生日线按供应商的日线口径处理。程序等到纽约当地次日零点再加访问缓冲后，才纳入该日线。常规盘分钟和小时线使用 RTH 时段，数据截止与日线可以不同。周线使用同一份已验证日线中会话齐备的完整周。需要夜盘、盘前和盘后时，选择全时段口径。 [全时段用法](#us23h-workflow)

Alpaca 盘中实时分析等原始和复权两路响应都收齐。Tushare 盘中栏必须落在交易所时槽内，午休、错位和重叠栏会拒绝入库。Tushare 个股的复权价还须等本次因子版本到达。没有可信接收时间的旧快照仍可用于明确标记的冻结回放，不能用作这两路的实时证据。

当前美股适配器已通过冻结响应、身份错配、分页、DST、假期、提前收盘、完整周、复权和离线入口测试；AAPL、BRK.B、SPY 的真实 SIP 小样本和 AAPL 的 IEX 样本也已通过，验收状态见[美股日用版验收](reviews/2026-11-20-us-equity-acceptance.md)。

原生美股指数（`SPX`、`NDX`、`DJI`、`RUT`、`VIX`）与 ETF 分开路由。免费方案配置 `data.us_index_feed: yahoo-index`，无需 Token，使用 Yahoo chart 数据；授权方案配置 `data.us_index_feed: massive-index` 并提供 `MASSIVE_API_KEY`。

```yaml
data:
  us_index_feed: yahoo-index
```

```bash
.venv/bin/elliottwaver doctor --market US
.venv/bin/elliottwaver analyze SPX --timeframe 5m
.venv/bin/elliottwaver brief NDX --timeframe 1h --format json
```

Yahoo 免费源 1m 只覆盖最近约 7 天，5m/15m/30m/60m 约 60 天；15m/30m/60m 有少量缺失时需显式 `--allow-gaps`。Massive 授权源使用 `MASSIVE_API_KEY` 和 `data.us_index_feed: massive-index`。

指数聚合不提供成交量，报告把 `volume_comparable` 标为 `False`，不会用 ETF 成交量替代。未配置 `us_index_feed` 时，请求 `SPX`/`NDX` 返回 `US_INDEX_FEED_UNCONFIGURED`。

#### 在原生指数入口并列查看夜盘参考 ETF

如果希望输入一个指数代码时同时查看独立的全时段工具，可以在 `config.local.yaml` 增加映射。默认不运行参考工具。

```yaml
data:
  us_index_feed: yahoo-index
  us_index_night_tools: {SPX: SPY, NDX: QQQ, DJI: DIA, RUT: IWM}
```

运行 `elliottwaver SPX` 时，首屏在同一判断截止分别展示原生指数点位和 SPY 的美元价格。指数侧标明最近点位时间、发布窗口状态及下一项可核条件。SPY 用自己的 Alpaca SIP 全时段行情，独立显示方向、价格和证据时间，日线及可用的盘中简报分别归档。SPY 夜盘触价不会触发或撤销 SPX 预案，SPY 快照也不能用于核销 SPX。即使一侧来源失败，CLI 仍会尝试另一侧。SPX 首页只链接可核验发行回执的 SPY 全时段实时报表，其历史可用 `elliottwaver history SPY --session exchange-23h` 查看。也可配置 `VIX: VIXY`，但 VIXY 是波动率期货 ETF，跟踪的不是 VIX 现货值。

离线复盘时，将下列变量换成同一缓存里的 SPX 原生快照和 SPY 全时段 SIP 快照。以 SPX 主快照的截止为准，或自行加上带时区的 `--as-of`。

```bash
SPX_SNAPSHOT_ID='换成 SPX 原生指数快照 ID'
SPY_SNAPSHOT_ID='换成 SPY 全时段 SIP 快照 ID'
elliottwaver brief SPX --offline --snapshot "$SPX_SNAPSHOT_ID" \
  --night-tool-snapshot "$SPY_SNAPSHOT_ID" --details
elliottwaver history SPX --mode frozen --json
```

归档保留两侧自己的快照和原始观察 ID。已登记的原生历史档案分别显示市场截止及实收截止。工具行情不足时，仍可保留已知价格并说明方向待证。若主报告标为「行情不足」并以退出码 `3` 结束，已生成的简报仍可通过终端报告入口或 `history --json` 打开。终端详情、HTML、Markdown 和历史 JSON 可读到两侧证据。

`elliottwaver doctor --market US` 列出五个原生序列、编制方发布时间及本地配置的取数口径。编制方窗口和供应商能否按时提供合格点位是两件事。默认的原生指数入口沿用常规盘中取数口径及各自的供应商原生日线。填报 Yahoo、Massive 或参考工具配置不代表已经实测权限。

VIX 可显式用 Yahoo 的原生发布口径，独立于常规 VIX 和 VIXY。正常日纽约时间的两个发布区间为 03:15–09:25 和 09:31–16:15。`data inspect` 单列供应商在发布终点标记的价格，它们不当作下一分钟的 K 线。特殊日的 VIX 发布时间没有核实前标为未知。[Cboe VIX 方法文件](https://cdn.cboe.com/resources/indices/governance/Volatility_Index_Methodology_Cboe_Volatility_Index.pdf) · [Cboe 特殊交易时段](https://www.cboe.com/about/hours/us-options/)

```bash
elliottwaver data fetch VIX --session native --timeframe 15m
elliottwaver analyze VIX --offline --snapshot <snapshot-id>
elliottwaver history VIX --session native
```

这个口径从实际可见的分钟栏生成七种周期。日、周必须收齐才生成。日收盘取最后一根窗内分钟栏的收盘，不用边界点替代。Yahoo 的分钟回看很短。后续实时运行会在本地保留此前收到的分钟和完整日栏，供应商滚动窗口不再返回旧日时，这些证据仍可读取。若供应商明确把已有分钟改为空，该时槽会在新版视图中变成缺口，旧报告和旧快照不改写。冻结回放不更新实时证据库。盘中查询一次读取有界的近期分钟历史，日周从较长的已保存完整日栏取数。与常规口径不共用历史、预案、核销快照或模型审批。

如果同口径历史已足够且日线预案已发行，15 分钟简报可以承接该预案。日线和盘中各有冻结的生效时刻。确认触发后的 5／20 会话从实际触发的发布日计起。盘中核销需要该 15 分钟报告以及后续同口径快照，结果单列为 `native_index_intraday_plans`。这只是 VIX 指数点位预案，不代表 VIXY 成交或持仓。当前 5 日实收样本足以验证聚合和盘中数浪，不足以验收真实日线预案或 5／20 会话的前向结果。

<a id="us23h-workflow"></a>

#### 选择股票或 ETF 的全时段行情

1.1.0 的全时段入口按离线证据发布。尚未验收实际账户的完整周、5／20 日成熟或交易表现，不应据此推断所有标的或行情订阅都能覆盖四个时段。

日常入口只需输入代码。首次使用可先看常规盘，再用一次显式全时段运行确认手头行情的覆盖。以下命令沿用工作目录里的配置和缓存。 [安装方法](#2-安装与环境检查)

| 要做什么 | 命令或配置 |
| --- | --- |
| 每天看 SPY | `elliottwaver SPY`。先看日线，加上当前已到供应的 15 分钟分析及相应历史对照。休市时看最近已可用的完整日线。 |
| 这次只看常规盘 | `elliottwaver SPY --session regular`。 |
| 这次看夜盘、盘前、常规和盘后 | 有相应 Alpaca SIP 权限时，运行 `elliottwaver SPY --session exchange-23h`。 |
| 单独看 1 分钟变化 | `elliottwaver brief SPY --session exchange-23h --timeframe 1m --details`。详情同时检查 5 分钟背景。 |
| 查找已发简报 | `elliottwaver history SPY --session exchange-23h --json`。按需加 `--timeframe 1m` 等周期筛选。用 `--session regular` 查询常规盘记录。 |

`data.us_session` 默认是 `auto`。新工作区的同标的、同账户、同一行情源及其时钟通过四段实收与日线核对后，自动入口可采用全时段。已有常规历史的工作区，在 `auto` 下通过资格后执行 `elliottwaver us23h adopt SPY` 再切换。需要固定口径可在 `config.local.yaml` 明确设置 `regular` 或 `exchange-23h`。图表和归档从默认的 `reports/SPY/index.html` 进入。自定义输出根目录时，以终端打印的路径为准。

```bash
elliottwaver data fetch SPY --session exchange-23h --timeframe 1m
elliottwaver analyze SPY --offline --snapshot <snapshot-id>
elliottwaver history SPY --session exchange-23h --json
```

快照冻结其时段口径。离线读取时沿用快照；显式指定不同的时段会报错。报告和历史分别保留常规和全时段记录。夜盘按纽约时间归入下一交易日。全时段数据缺栏时，程序会说明受影响的周期；例如分钟数据足以出盘中报告，日线仍可能缺少完整会话。原生指数的可用时段由其数据系列决定。[美股 23 小时实施及核验状态](US_EQUITY_23H_IMPLEMENTATION_PLAN.md#五执行检查点)

**刚启用全时段，没有日线或周线简报怎么办？** 数浪至少需要当前周期的 60 根已闭合 K 线。完整交易周可以取到日周行情，但通常还没有足够的日线或周线历史可供数浪。用 `elliottwaver data inspect SNAPSHOT_ID` 查看该快照的 `bars` 和 `unknown_gap_count`。已有证据的无价时槽不算一根 K 线，栏数达到 60 也不保证其他证据齐备。若 15 分钟数据已够，可以先看 `elliottwaver brief SPY --session exchange-23h --timeframe 15m`，此时可能没有日线预案可承接。常规盘历史可另行查看，不会拼入全时段数浪。

全时段快照带有行情名义延迟。历史日期截止、简报和核销沿用档案中的延迟。延迟 SIP 仍默认 20 分钟。已经持有同标的、同账户和程序版本的实时 SIP 核验凭证时，可在 `data.us_realtime_sip_delay_minutes` 设置凭证登记的值，`elliottwaver us23h status SPY` 会显示实际采用的档位。单填较短延迟不会改变数据权限。

简报按当前周期说明有价、无合格价、已证停牌、未知和未到供应的时槽。详情分别显示最后有价栏、证据的最新可用时刻，以及最近一段连续可核的行情时间。`data inspect` 的 `session_coverage` 对精细快照还会列出能核对的较粗周期。粗周期只有在整栏都被证明停牌时才计为停牌。例如 15 分钟内部分停牌、其余时间均有无合格价凭证时，整栏计为无合格价。有未核子栏时，整栏为未知。两段已知行情之间的旧场所交易日若标为未核，也会计入盘中证据缺口。

已采用的全时段口径失去资格或行情暂不可用时，不会静默回退。`elliottwaver us23h status SPY` 查看本地资格。`elliottwaver us23h withdraw SPY --reason "说明"` 暂停新的全时段实时发行，原预案按冻结条款保留，历史和核销继续可用。重新启用需要撤回后的新封存和实际证据。需要阅读另一口径时显式用 `--session regular` 或 `--session exchange-23h` 查询对应历史。 [资格登记及撤回](protocols/us23h-forward.md#资格登记与撤回)

需要核对正式收盘、停复牌或影子执行所用的 SIP 盘口时，可按需使用下面的取证命令。日常运行仍只需输入代码。

```bash
elliottwaver data fetch-us-close SPY 2026-12-07
elliottwaver data capture-us-status SPY --feed delayed_sip --seconds 60
elliottwaver data capture-us-book SPY --samples 3 --every-seconds 2
```

`fetch-us-close` 从上市市场的 SIP 成交消息查常规时段正式收盘及明确更正，默认查询收盘后的前两分钟，并遵守账户的访问缓冲。查较晚更正时用 `--start-at`、`--end-at` 指定带时区的窄窗，单次不超过 15 分钟。可核实的结果随之后取得的全时段快照保存，简报将它列为**正式收盘原始价**，与数浪使用的全时段分析价分开。缺少或冲突的正式价不会用盘后最后一笔替代。

`capture-us-status` 只读、限时接收指定标的的状态消息。本地缓存保留实际收到的停牌、报价恢复和成交恢复。实时 `sip` 与延迟 `delayed_sip` 的权限独立，订阅成功但零消息不能证明期间正常开市。能配对并覆盖整个已冻结时槽的明确全市场停牌可用于核销，不会补造一根 K 线，也不会移动已经发行的窗口。`elliottwaver data inspect SNAPSHOT_ID` 可查看快照保存的正式收盘和停复牌证据。

`capture-us-book` 是影子研究的可选只读采集命令，不会发单。它只请求 SIP，逐次保存 HTTP 原文和请求／实收时间，默认写入 `<缓存目录>/us-sip-book.sqlite3`，可用 `--ledger` 改路径。输出中的 `HTTP_403`、过期报价或无可证明的来源不能作为可成交报价。测试采集不会启动计划任务，也不计入尚未封存的前向研究。 [美股影子执行与证据用法](protocols/README.md#美股-23-小时影子执行)

首次申请实时 SIP 资格时，使用同一账户、标的和时钟配置执行 `us23h seal`，在注册的行情收讫窗口用 `us23h capture` 保存分钟和完整日栏的快照 ID，再用 `us23h qualify` 复核和登记资格。`us23h clock` 用于维护或周末的开闭市核对，`us23h audit` 用于对账。日常看盘和冻结回放均可直接从上面的日用入口开始。 [首次取证的完整命令](protocols/us23h-forward.md#资格登记与撤回)

全时段股票和 ETF 的日线简报可在数据及数浪证据齐备时给出单标的预案。日线触发以完整全时段日收盘为准。承接日线预案的盘中简报只使用当时已经可读、同一标的和复权口径的发行，并从尚未开始的栏跟踪。触价、收盘确认或突破回踩按发行时的规则判定。确认触发后，短线和波段默认分别以触发交易日为第 1 个交易日计满 5 日和 20 日，并继续跟踪失效、阶段退出、目标及到期。后续行情有缺口时保留已确认的触发，未观察部分标为证据待核。日线简报可以引用已经核实的盘中见证。 [盘中独立观察与核销](#us23h-independent-plans)

全时段取数和快照检查分别显示未知缺口、已证零成交，以及有逐笔成交但不产生合格分钟价格的时槽。已证无价格的时槽不补造 K 线，需要特定收盘价的条件仍按缺证处理。[Alpaca 分钟价规则](https://docs.alpaca.markets/us/docs/market-data-faq#how-are-bars-aggregated)

##### 导入已经归档的美股行情

可把同一系列的已有盘中历史组成清单，校验后生成冻结回放快照。原档以相对路径引用。导入完成后可以查询、画图或出简报，当前账户资格由原有流程管理。

```bash
elliottwaver data import-us-history <manifest.json>
elliottwaver data inspect <snapshot-id>
elliottwaver brief SPY --offline --snapshot <snapshot-id>
```

清单的 `version` 为 `us-history-v1`。需要提供 `symbol`、`asset_id`、`provider`、`feed`、`series_id`、`session_profile`、`adjustment`、`source_timeframe`、`first_session`、`last_session`、`market_cutoff`、`nominal_delay_minutes` 及 `parts`。用事后取得的行情时，`clock` 设为 `NOMINAL`。有真实原始及复权接收时钟时，设为 `RECORDED_RECEIPTS` 并填写 `receipt_cutoff`。截止须含时区。

每个 `parts` 项须有 `kind`、相对清单的 `path` 和 `sha256`。已保存快照用 `snapshot`，填写原快照 `snapshot_id` 和其 `manifest.json` 的 SHA-256。独立的结构化档案用 `bundle`，纯分钟覆盖凭证用 `minute-coverage`，两者填写该 JSON 文件的 SHA-256。可指定 `--timeframe` 生成与源周期对齐的较粗周期。同一原件重复导入只产生同一个快照。重叠价格若相互矛盾，可用 `revisions` 登记原时槽 `start_at`、确认替换可见的 `known_at`，以及 `before` 和 `replacement` 两组栏 ID（顺序均为分析栏、原始栏）。回放截止早于某个已采用的修订时，须从原档按较早截止重新导入。 [实施与复验记录](reviews/us23h-historical-analysis-implementation.md#source-clocks)

旧 ATS 等交易场所的结构化价档，在 `instrument.us_archive_calendar` 记录 `kind: TRADE_VENUE`、`venue`、`regime`、`first_day`、`last_day` 和各交易日 `sessions`。每个交易日用纽约交易日标签 `day`。窗口 `windows` 填写 `phase`、带时区的 `start_at` 和 `end_at`。已核闭市日不列入 `sessions`。无法核对的交易日放进 `unverified_days`，不能当成无价或休市。导入清单的 `session_profile` 使用 `us-archive-v1:TRADE_VENUE:<venue>:<regime>`，结构化价档的来源与日历也须保持同一身份。旧场所档案仅用于冻结回放，可用 `elliottwaver history SPY --session archive --json` 单独查询。

已登记的原生指数历史用 `kind: INDEX_PUBLICATION`。`index_definition` 登记 `publisher_series_id`、`provider_symbol`、`close_rule` 和 `calendar_evidence_sha256`，导入清单以 `calendar_evidence.path` 和 `calendar_evidence.sha256` 指向同一份日期化日历凭证。`POINTS_ONLY` 可以读原生点位，不能补成可触发日线预案的完整收盘。`LAST_COMPLETE_IN_WINDOW_MINUTE` 在全窗口、最后闭合分钟和原始价都可核时，才可用于该独立系列的日线预案与核销。QMI、QIV 不继承 NDX 的历史或预案。`doctor` 中列出的编制方发布段也并不代表本地供应商已交付历史数据。

##### 一起读常规背景和全时段变化

全时段首屏先读常规日周，再看全时段 15／60 分钟和已闭合的全时段日周，也可查看显式选择的盘中周期及其配对背景。常规参考采用较新的可见行情，只有归档判断与选用的行情匹配时才复用。每行显示自己的数据截止和有效栏数，分析不足时保留最后可读价及原因。报告的 `us_equity_desk.periods` 保存 `source_snapshot_id` 和 `input_snapshot_id`，可用 `data inspect` 查原件和对应周期的派生输入。

供应商原生日收盘、交易所正式收盘和全时段最后合格成交各有标签。两个口径可用于对读方向，各自的条件仍用同口径行情核对。“夜盘改变”以同系列开场前已经可见的判断为基线。确证首次触价的时间，以触价栏及此前所需证据全部可用的时刻为准。缺少之前的判断、分析窗变更或期间还有其他阶段的新栏时，报告会显示归因受限的原因。

冻结回放可把全时段分钟快照作为主报告，并附同一证券的常规日线快照。两份快照均须在当前配置对应的本地缓存内。将下列变量替换成实际的 `snapshot_id` 和主快照覆盖范围内带时区的判断截止。常规日线快照可以更早，首屏会标出它自己的数据时间。省略 `--as-of` 时使用主快照的截止。

```bash
NIGHT_SNAPSHOT_ID='换成 SPY 全时段 1m 快照 ID'
REGULAR_SNAPSHOT_ID='换成同一 SPY 的常规 1d 快照 ID'
REPLAY_AT='2026-12-07T09:21:43.071295Z'
elliottwaver brief SPY --offline --timeframe 1m --snapshot "$NIGHT_SNAPSHOT_ID" \
  --regular-snapshot "$REGULAR_SNAPSHOT_ID" --as-of "$REPLAY_AT" --details
elliottwaver history SPY --session exchange-23h --mode frozen --timeframe 1m --json
```

如主报告使用常规盘，可以用 `--exchange-snapshot "$NIGHT_SNAPSHOT_ID"` 附上全时段参考。研究入口可以比较固定 600 栏与最近 23 个纽约交易日的实际窗口。配对时，双方需要覆盖比较日截至该时点已到供应的槽，尚未到供应的槽另列。数据不足或复权基准未证时，结果给出不可比原因。 [历史比较与复跑](reviews/us23h-historical-analysis-implementation.md)

<a id="us23h-independent-plans"></a>

##### 盘中独立观察、可选预案与核销

全时段盘中简报可以独立列出本周期的推进、失效、阶段退出和目标，即使没有日线预案。有已证拐点时冻结判断后的 5 个时槽。核销逐条检查证据。已证无合格价可以排除影线触价，收盘条件仍需要收盘价。只收录收盘的 K 线可以核对收盘条件，影线条件仍待补证。

默认政策是 `OBSERVATION_ONLY`。如需只发行上行条件预案，选择 `INDEPENDENT_LONG`。要允许上下两个方向的主选分别发行，选择 `INDEPENDENT_BIDIRECTIONAL`。这两项都要求结构、推进、失效、目标和价格基准可核，短线和波段仍按各自条款跟踪。每次简报按当时主选方向判断是否发行。下行预案有独立的追价下限。以 1 分钟独立预案为例，把以下设置合并进 `config.local.yaml` 已有的对应段落，再运行全时段入口。

```yaml
index_guidance:
  equity_independent_policy: INDEPENDENT_BIDIRECTIONAL
  intraday_trigger_timeframe: 1m
```

```bash
elliottwaver SPY --session exchange-23h
```

可选周期为 `1m`、`5m`、`15m`、`30m`、`60m`。单代码入口在这个周期有可用 K 线时会一并分析，显式调用 `brief` 时可用 `--timeframe` 选择与配置相同的周期。背景配对分别为 `1m → 5m`、`5m/15m/30m → 60m`、`60m → 1d`。背景证据不足时，正式预案继续等待激活。已有日线预案仍按原发行冻结的确认周期和条件追踪。

**核销一份 1 分钟报告。** 在 `history` 的 `path` 指向的目录中找到原报告的 `brief.json`。可以核销该简报自己发行的预案，也可以核对其中跟踪的旧预案。后续快照须与原报告的标的、时段、周期、feed 和复权口径相容，并保留原信号栏和要核销的后续观察区间。下例以实时报告为例。若核对冻结报告，把查询改为 `--mode frozen`，直接填写留存的后续历史快照 ID。

```bash
elliottwaver history SPY --session exchange-23h --mode live --timeframe 1m --json
# 需要补取后续实时行情时执行
elliottwaver data fetch SPY --session exchange-23h --timeframe 1m
BRIEF_JSON='换成原 1m 报告目录下的 brief.json 路径'
FOLLOWUP_SNAPSHOT_ID='换成后续同口径 1m 快照的 snapshot_id'
elliottwaver settle "$BRIEF_JSON" --snapshot "$FOLLOWUP_SNAPSHOT_ID" --json
```

`equity_intraday_observations` 是观察型条件结果，`equity_intraday_plans` 是正式盘中预案结果。同一栏触及互斥条件时保留先后歧义。核销记录价格路径。使用自定义缓存时，为上述命令传同一份 `--config`。`settle` 也可用 `--cache-root` 指定已有快照和历史登记的目录。 [通用核销说明](#471-到期结算)

##### 查看冻结历史效果

从仓库运行 `python -m scripts.evaluate_us23h_history --manifest <历史研究清单> --output-dir <隔离结果目录>`，会生成逐格明细、`historical-effects.json` 和人读报告。历史样本按时段、周期及方向分列。缺价、弃判、右删失和自然触发会单独计数，分母为零时不报胜率。用 `elliottwaver support-matrix --us23h-historical-result <historical-effects.json> --json` 可核对摘要。该栏目只记录历史效果，不审批概率、不启用实时权限、不证明成交。日常分析不用运行研究命令。 [本轮历史证据与复跑命令](reviews/us23h-historical-analysis-implementation.md)

### 4.3 沪深京指数

无需 API key。指数使用新浪指数日线，来源标记为 `sina-index`，调整口径为 `none`，不计算复权因子。日线和周线默认可用；盘中指数可配置免费 `data.cn_index_intraday_feed: tencent-cn-index`，无需 Token，支持 1m/5m/15m/30m/60m。

```bash
.venv/bin/elliottwaver analyze 000688.SH --timeframe 1d
.venv/bin/elliottwaver analyze 000300.SH --timeframe 1w
.venv/bin/elliottwaver analyze 399001.SZ --timeframe 1d
.venv/bin/elliottwaver analyze 899050.BJ --timeframe 1d
```

指数报告会显示“品种：指数；指数无复权，价格为原始点位”。`000001` 默认仍是平安银行；要分析上证指数请写 `000001.SH`。

指数默认只取最近 `history_years`（默认 5 年）；分析更长历史时设置 `analysis.history_years` 或 `--start`。例如：

```bash
.venv/bin/elliottwaver analyze 000688.SH --timeframe 1w --start 2020-01-01
```

长期数浪还需要按需提高 `analysis.max_analysis_bars`（默认 600，最大 5000），否则锚点搜索只覆盖最近约 600 根 K 线。使用免费配置可直接尝试盘中指数摘要。

```bash
.venv/bin/elliottwaver brief 000300.SH --timeframe 5m --config config.free.example.yaml --format json
```

<a id="431-高级多浪级引擎实验"></a>

### 4.3.1 经典数浪与旧增强引擎

单指数的实时日用入口默认采用 `classical_v1`，无需额外配置即可查看经典子浪和跨周期证据。即使原配置指定旧引擎，日用入口也会提示并采用经典规则。个股和显式历史回放按所选配置运行。需要为个股启用旧增强引擎，或在指数的离线历史回放中使用它，可传 `--config config.advanced.example.yaml`。这个样例选择的是 `hierarchical_v1`，不是新版经典规则。配置样例在源码包根目录，使用 wheel 时可把样例复制到当前工作目录。旧增强模式支持日线、周线和盘中周期。

```yaml
analysis:
  engine_profile: hierarchical_v1
  scales: [1.0, 1.4, 2.4, 3.8]
search:
  max_subwave_depth: 1
```

`scales` 必须包含比父级更细的尺度，否则父腿只能显示 `PENDING/INSUFFICIENT_FINER_PIVOTS`。`max_subwave_depth` 为 0 时保留端点，1 验证第一层子浪，2 继续验证第二层。一次分析可用 `--subwave-depth` 覆盖样例的默认深度 1。深度 2 需要更多可确认的内部拐点。若摘要显示 `SEARCH_LIMITED`，可去掉 `--subwave-depth 2`，先按样例的深度 1 复查。

联网分析可直接运行以下命令。

```bash
.venv/bin/elliottwaver brief 600519.SH --config config.advanced.example.yaml --open
.venv/bin/elliottwaver brief 600519.SH --config config.advanced.example.yaml --subwave-depth 2 --open
```

离线时将 `SNAPSHOT_ID` 设为该标的的日线快照 ID。日线摘要可以从这份快照生成完整周线背景，单周期 `analyze` 可直接选择周线。 [保存快照与离线分析](#8-保存快照与离线分析)

```bash
.venv/bin/elliottwaver brief 000016.SH --offline --snapshot "$SNAPSHOT_ID" --config config.advanced.example.yaml --json
.venv/bin/elliottwaver analyze 000016.SH --timeframe 1w --offline --snapshot "$SNAPSHOT_ID" --config config.advanced.example.yaml --json
```

高级结果：

- `schema_version` 为 `1.1`（分析）或 `1.2`（摘要），引擎标识含 `hierarchical-rules-v3`。
- 每个候选附有 `structure`，记录根节点、逐腿 `child_links`、节点规则及已验证深度。摘要 HTML 可展开子浪和日周关联，Markdown 与终端也输出结构证据。
- 日线摘要的 `wave_relations` 记录日线候选与周线父腿的 `EXACT_LEG`、`CONTAINED`、`INCOMPATIBLE` 或 `UNDETERMINED` 关系。
- 平台三变体、阻挡三角形、截短第五浪、收缩/引导/终结楔形和 WXY 双重三浪在端点与内部结构证据齐备时带 `variant`；引导/终结楔形内部按 3-3-3-3-3 认证，引导同时接受 5-3-5-3-5；未知父级位置不会强行给出引导/终结楔形结论。
- 自选高级用法从 `config.advanced.example.yaml` 开始。亚型的端到端正反例见 [修复复验](reviews/2026-11-20-wave-engine-repair.md)。

`VERIFIED` 表示整个结构达到请求的验证深度。历史日周关系也按该深度核验。仍缺证据时，可从报告查看已通过的层和待补的腿。确定违反硬规则的结构在排名前排除，搜索耗尽显示 `SEARCH_LIMITED`。历史摘要记录子浪证据的变化，条件触发值沿用发行时价格坐标，并保留冻结输入的 K 线 ID。旧 `classic_v4` 报告仍可按原 JSON 校验和核销。 [复验记录](reviews/2026-11-21-wave-engine-followup-repair.md)

### 4.4 长历史与大级别搜索

A 股老指数/老股票原始数据可到 1990/1991 年；引擎日历从 **1991-01-02** 起，更早的数据会被裁剪并给出 `CALENDAR_CLIPPED`。默认只下载 5 年、锚点只看最近 600 根日线，所以长历史需要显式开启：

```bash
# 20 年窗口、默认周线、Top-8、首尾兼顾的锚点、宽桥接搜索
.venv/bin/elliottwaver analyze 000001.SH --long-term --start 1991-01-01 --allow-gaps

# 只放宽搜索，不改变数据窗口
.venv/bin/elliottwaver analyze 000300.SH --large-degree --timeframe 1w

# 子浪规则认证（0/1/2）
.venv/bin/elliottwaver analyze 000001.SH --long-term --subwave-depth 1
```

`--long-term` 等价于：`history_years=20`、`max_analysis_bars=5000`、默认 `1w`、`top_k=8`、`anchor_mode=spread`、`max_bridge_intervals=21`、`beam_width=512`、`max_expansions=200000`、`max_subwave_depth=1`。`--large-degree` 只应用后三项搜索参数，不改变子浪深度。

30 年以上日线会超过 `max_analysis_bars` 上限 5000；请用周线，或接受 `ANALYSIS_WINDOW_TRUNCATED` 警告。长历史可能存在未知行情缺口。`--allow-gaps` 允许继续分析并给出 `ALLOWED_GAPS` 警告，不补造价格。经典规则下，跨缺栏的浪段可以显示轮廓，涉及该段完整高低价的规则仍待证。在现有行情中已经观察到的违规仍可拒绝该数法。

#### 4.4.1 搜索策略与预算

日常直接输入指数代码即可，不需要改设置。中美指数的经典引擎 `classical_v1` 有两种候选保留策略。它们影响有限预算内哪些数法留在池里、哪些先查证，不改变硬规则或评分公式。

| 策略 | 怎么保留候选 | 什么时候用 |
| --- | --- | --- |
| `first_seen` | 按搜索顺序保留先找到的候选，满员后不以新候选替换 | 中美指数日常默认 |
| `stratified_v1` | 按浪型族、方向和闭合／发展阶段分组保留，并轮换必要结构的证明顺序 | 仅用于显式研究对照；可能保留新的反向候选，也可能挤掉原有备选 |

先读简报标出的限制，再决定要不要对照。`SEARCH_LIMITED` 表示候选枚举或结构查证遇到了限额，不等于行情缺失、候选无效或需要提高所有上限。

| 想核对什么 | 单独对照哪个设置 | 登记的离线对照 |
| --- | --- | --- |
| 候选保留受限 | `search.classical_max_candidates`，默认 6,000 | `retain-8000` 将上限提到 8,000 |
| 搜索扩展受限 | `search.max_expansions`，默认 50,000 | `expand-75000` 将预算提到 75,000 |
| 路径优先推进的宽度 | `search.beam_width`，默认 128 | `beam-192` 将束宽设为 192 |

这些是固定快照对照的登记名。对照时固定快照、引擎、起点、周期和截止，每次只改一项。想对比分组保留，用 `stratified-root-v1`，或在独立研究配置中将 `search.classical_retention_policy` 设为 `stratified_v1`，两组都显式使用 `analysis.engine_profile: classical_v1`。`top_k` 管的是展示数量，不是搜索预算。`--long-term` 会同时改窗口、周期和多项预算，不能用它判断某一个设置的影响。一次对照没变，不等于搜完或普遍稳定。 [对照用法](reviews/2026-11-29-v092-search-budget-followup.md#固定快照的单设置预算对照) · [策略验证和限制](reviews/search-usability-implementation.md#su-c-同预算下的候选保留与证明)

更彻底的两阶段搜索、复合调整按需展开和新收敛判据仍是研究方向，不是可切换的日用策略。 [搜索改进计划](SEARCH_USABILITY_IMPROVEMENT_PLAN.md)

### 4.5 一页收盘摘要 `brief`

`brief` 自动选择主周期和起点。下面展示如何调整主周期、日期和输出方式。

```bash
.venv/bin/elliottwaver brief 600519 --timeframe 1d
.venv/bin/elliottwaver brief 600519 --start 2015-01-01
.venv/bin/elliottwaver brief 600519 --timeframe 1d --no-weekly --no-window-check --format json --json
```

默认 `--timeframe auto` 选择日线。输入原生周线快照，或 `--start` 到截止时刻超过 5 × 365 天时，自动选周线。输入盘中快照时，自动采用该快照的分钟周期。显式指定 `--timeframe 1d`、`1w` 或 `1m/5m/15m/30m/60m` 可锁定周期，`1h` 等价于 `60m`。`--start` 设置搜索下界，`--anchor YYYY-MM-DD` 指定起浪日；盘中还可使用带时区的精确锚点。需要 `--long-term` 等搜索预设时，使用前文的 `analyze` 示例。

小时线的日线背景使用同源快照中截至决策时刻已可用的原生日线。原生日线不足时仍可查看小时线，简报会提示背景不可用。父子浪关联有未知子周期缺口时显示待核，即使使用了 `--allow-gaps`。

盘中示例：

```bash
.venv/bin/elliottwaver brief 600519.SH --timeframe 60m --format json
.venv/bin/elliottwaver brief AAPL --timeframe 5m --feed sip --format json
.venv/bin/elliottwaver brief AAPL --offline --snapshot "$SNAPSHOT_ID" --format json
```

打开摘要后按下面的顺序阅读。

**0.9.2 单指数首屏。** 「行情」显示最近可见栏、应见栏和来源。「判断」分别写浪型方向、下一段倾向、结构待证和实际搜索限额。日线与背景只并列陈述，不替任一周期判方向。「观察」只在端点、确认栏和价格口径都可核实时给价位。标着「仅观察」的条件不会触发预案、提醒或核销。已有正式预案仍按发行时冻结的条款处理。展开「核对依据」可查看原始端点栏和确认栏。旧简报未记录这类证据时显示「未记录」，不会回写旧档。 [实施与验证范围](reviews/search-usability-implementation.md)

**首屏如何合并等价数法。** 1.1.0 沿用 0.9.3 起的展示规则。当数法的方向、阶段、父位、条件和关键证据都等价时，首屏合并显示并标出成员，详情和 JSON 仍逐条保留。即使细分待证，只要已确认拐点的原始端点栏或确认栏不同，就不会折叠。首屏优先保留反向备选，并显示已经记录的具体缺证原因，例如「三角形父位未证」。比较新旧判断前仍需确认规则、配置和行情口径可比。旧报告读取和历史库回退见[升级说明](#upgrade-to-110)。

**需要核对搜索上限时。** 源码附带的[固定快照预算对照](reviews/2026-11-29-v092-search-budget-followup.md#固定快照的单设置预算对照)用于离线研究，日常简报不会自动多跑一次。先看两侧复跑状态和未检查的名次，再看判断差分与合格池。三角形的展示投射另列，不计入合格池方向得失。只运行一次时报告会注明未复跑，扩大候选池也不代表数法更准确。

**旧版首屏的观察与情景（0.9.3）。** 0.9.4 的单指数首屏见[快速入门](#单指数快速入门)。 首屏按可核的判断条件最多突出三个情景，判断与观察共用这组情景，每条观察都有对应的判断。同一观察情景可以列出多个数法，但不同的失效条件、父浪位置或已确认行情见证不合并，不累加权重。搜索受限时，仍可显示本次能核实的观察位、推进条件、失效位或重数位，不要求四项齐全。提示会区分收盘价和栏内高低价。只有已证明的日周父子浪关系才解释对应浪段。即使周线数法仍在发展，已证的闭合父腿也可单独解释。已证反弹段描述的是这段结构，不替代后续日线或周线判断。命令不变，旧报告无需迁移。

离线对照如用 `--brief-cache .cache/elliottwaver` 将 `retain-8000` 的有效结果写入日常缓存，单代码入口会在**终端**首屏按需读出一行摘要。设置了 `cache.directory` 时使用同一个目录。实时钟模拟只在分析输入和两道截止完全匹配时显示，不会替换用于历史参考的冻结对照。旧的冻结 `analyze` 对照只标为带日期的历史参考。没有可用缓存时不显示。提示不进入 JSON、报告归档、历史状态或正式预案。 [缓存说明](reviews/2026-11-29-v092-search-budget-followup.md#预算参考接入日常首屏)

标题里的「轮廓已闭合」只描述端点是否闭合。「首层分浪已证，深层待证」表示已核实本浪的直接子浪，更深一层尚未证实，也不等于整个结构均已查完。

1. **先看当前判断。** 首屏显示主备浪型、当前浪和后续观察期限。日线观察发行后的 5 个完整交易日，周线观察 2 个完整交易周，盘中观察发行后尚未开始的 5 根主周期 K 线。盘中首屏同时显示市场当地时间、决策截止和最后一根已完成 K 线的可用时刻。目标可以立即观察，也可能要等推进信号。报告列明看最高价、最低价还是收盘价，以及等于边界时是否触发。触发价保留比较精度，标有「约」的目标区仅在显示时简化，小数边界可查 JSON。
2. **再看何时重新数浪。** 「失效条件」满足后会否定当前候选或浪段。「需重新数浪」表示阶段退出，需要更新当前判断。证据不足、行情过期或日历不全时，摘要会说明短期观察为何不可用。日周方向、换起点复核和上一次的判断变化用中文显示。
3. **需要时查看核对依据。** 这里有决策截止时间、分析范围、起点来源、子浪证据和评分。质量分衡量形态吻合程度，证据覆盖率是可用评分证据的比例，候选权重表示本次候选之间的相对支持度。概率模型的证据不足时，报告会说明概率尚未校准。 [概率研究与结果解读](#48-离线评估与概率研究)
4. **核对原始字段。** 显式指定快照、`--as-of` 或 `--end` 的人读报告显示「使用已保存行情回放」，JSON 的模式为 `FROZEN_DATA_REPLAY`。事件 ID、状态码、未展示候选及完整搜索诊断可从 `brief.json` 和 `daily.json` 查到。只需要终端和 JSON 时，可以加 `--format json`。

短期事件包括 `ADVANCE_FIRST_5D_V1`、`OUTLOOK_TARGET_FIRST_5D_V1`、周线对应版本，以及盘中 `ADVANCE_FIRST_{1M,5M,15M,30M,60M}_5B_V1` 和 `OUTLOOK_TARGET_FIRST_*_5B_V1`。周线另可核销 `CLOSE_BAND_2W_V1`。没有 `outlook` 字段的旧报告保持原事件清单；旧盘中报告若带周线 `2W` 观察窗，结算返回「旧观察窗与主周期不匹配」。发行、离线回放和 `settle` 使用同一组冻结交易期、价格坐标和观测截止；周中发行只从下一个完整周开始计算，日线发行跳过发行时已经开盘的会话，盘中发行只取 `start_at >= issued_at` 的主周期时隙。

LIVE 历史只从上一简报实际可读后判断触达。缺发行回执或现有影线跨过发行边界时，不把它当成确定的首次触达。不复权快照的分析栏与原始栏报告的价格有冲突时，日周及盘中冻结窗口不会用该栏作确定核销。原始栏仅有收盘价时，仍可核对双方一致的收盘条件，但不能证实影线触达。

`--no-weekly` 和 `--no-window-check` 分别关闭摘要的周线背景和换窗复核。主周期候选的终端摘要有规则状态计数，网页可展开「规则复核」，Markdown 列出各规则和实测值。规则状态沿用当次分析的 `PASS / FAIL / PENDING`，分别表示通过、违反和证据不足。结构化规则字段位于同目录的 `daily.json`。导出文件和目录见[找到并查看报告](#5-找到并查看报告)。

### 4.6 历史查询与上次判断

每次发布完整的 `brief` 后，程序把摘要和路径登记到本地 SQLite 索引。`history` 读取已有报告，`--mode live` 筛选日常记录，`--mode frozen` 筛选回放记录。按日期筛选时，`--as-of` 表示行情日期上界。

```bash
.venv/bin/elliottwaver history 600519
.venv/bin/elliottwaver history 600519 --mode frozen --json
.venv/bin/elliottwaver history AAPL --timeframe 5m --mode frozen --json
```

查询返回最近 50 条匹配记录。省略代码和模式时，`history` 查当前默认指数日常实时发行的记录，回放可用 `history --mode frozen` 查看。`--timeframe` 可按主周期筛选；盘中记录按最后一根已完成 K 线的时刻排序，并显示市场当地时间。JSON 数组中每条记录的 `path` 指向原报告目录。生成摘要时若用了自定义缓存，查询时也要使用同一份配置。报告移走或校验失败时，终端标记为「报告不可读」，JSON 状态为 `UNREADABLE`。

`brief.json` 中的 `previous` 记录同模式的上一次较早判断。盘中报告按最后一根已完成 K 线选择前一份记录，因此同一天的两份判断也能比较；重复生成同一根 K 线时沿用此前合格记录。常见结果有 `FIRST_RECORD`（首次）、`SAME_COUNT`（维持）、`ALTERNATE_PROMOTED`（备选升为主选）、`STAGE_ADVANCED`（浪段推进）和 `COUNT_CHANGED`（结构改变）。配置或引擎版本变化显示 `CONFIG_CHANGED`。周期、feed、复权口径变化或没有可比较的行情时显示 `NOT_COMPARABLE`。`DATA_REVISED` 只计算截至上次决策的重叠 K 线和因子修订。JSON 另保留 `previous_last_bar_end_at`、`structure_change`、`revision_count` 和 `factor_revision_count`。

冻结回放只承接决策时点已可见的报告。同一根 K 线有多份报告时，选较新的决策截止，无论补跑的写入顺序如何。15 分钟回放关联日线预案时遵循同一规则。实时模式按实际发行的可见时刻判断能否承接。

从 `projection-v5` 升级到 `projection-v6` 后，旧报告和原发行回执留在原处，无需迁移。跨引擎对比可能显示 `CONFIG_CHANGED`，不能把这类差异直接当成换浪。旧版已批准模型仍可查阅，但不会被新引擎用于实时概率。要恢复概率展示，需按新引擎重训，经留出验证和批准后再注册。命令本身不变。

### 4.6.1 单指数短线与波段预案

输入一个指数代码即可查看日线预案，无需配置交易工具或费用。默认两档持有期为 5、20 个交易会话。每档显示当前状态、下一条件、目标区、距触发和目标的点位与 ATR、冻结失效位及最迟触发时间。达到资格的上行主选以日线收盘判断触发。接近点位时仍等待有效收盘，超过指数追价上限会取消。方向向下、未知缺口、日周冲突、换窗方向分歧及接近且方向相反的主备会显示相应等待原因。

```bash
.venv/bin/elliottwaver brief 000688.SH
.venv/bin/elliottwaver history 000688.SH --timeframe 1d --json
.venv/bin/elliottwaver settle "$BRIEF_DIR" --snapshot "$LATER_SNAPSHOT" --json
.venv/bin/elliottwaver history 000688.SH --acknowledge "$TRANSITION_ID"
```

通过完整性校验的本地报告会记录预案发行和状态变化。同一变化在 SQLite 中只记录一次。用 `history` 查看首次可见和已查看时间。配置模板中的 `index_guidance` 可设持有期、临近距离和追价上限。持有期从指数收盘触发的会话起计为第 1 日。

实时日线预案以覆盖连续观察会话的原始和分析 K 线均已收到为准。新发行的指数原生日线预案把最后一场的交易所收盘、日栏名义可用和实际收件截止分开。日栏名义时刻使用 `data.delayed_access_buffer_minutes`，实际收件截止再加 `index_guidance.daily_receipt_grace_minutes`（默认 5 分钟）。恰在截止收齐仍可触发，更晚不补记成按时触发。盘中触发仍遵循原市场窗口。冻结回放使用名义可用时刻，旧归档保留原来的条件和截止。

结算校验输入身份、完成时点及价格口径，再按冻结会话核销触发、目标、失效、歧义及到期。如果选定快照太早、缺少已记录的激活证据，或修订了证据所指向的行情，可能返回 `INDEX_SETTLEMENT_OBSERVATION_UNCOVERED`。查看原判断时使用支持该观察的快照。要评估修订行情下会发生什么，可用初次发行的简报重新结算。

`settle --json` 的 `index_plans` 保存指数点位记录。指定一批历史报告时，`index_plan_statistics` 提供按发行和激活起算的研究统计，另有拐点确认对照和相邻主选切换率。数据未成熟、缺失或同根先后不明各有状态。同根只触及目标和阶段退出位时，结果保留先后歧义，该根不会计入硬失效的可能范围。ETF 模拟已有独立入口，按需使用。 [单指数 ETF 回放与影子研究](#463-单指数-etf-回放与影子研究)

如有明确有效期的手工工具和账户输入，可在 `index_guidance.sizing` 下以主指数代码填入 `instrument`、`as_of`、`valid_until`、`risk_budget`、`risk_per_unit`、`cost_per_unit`、`cash`、`liquidity_limit`、`lot_size`、`sellable_quantity`。结果按风险、现金和流动性三者的限额取最小值后按整手向下取整，可卖数量采用输入值。含账户输入的简报留在本地受控目录。

### 4.6.2 单指数的盘中确认与市场背景

默认日线简报增加主指数近 20 会话收益、日波动历史分位和当时已能观察到的隔夜跳空。可在 `index_guidance.references` 为主指数指定一个同市场、同币种的参照。实时自动拉取允许使用本次拉取结束时已经收齐、且对应行情不晚于主行情截止的参照日栏。若参照实收晚于主证据截止，`brief.json` 中的 `index_context.reference_evidence_as_of` 单独记录参照截止，不推进主行情或主判断的证据截止。离线模式可同时提供 `--reference-snapshot`，比较两边共同的连续交易日，结果单位为百分点。

```bash
.venv/bin/elliottwaver brief 000688.SH --offline \
  --snapshot "$MAIN_SNAPSHOT" --reference-snapshot "$REFERENCE_SNAPSHOT"
.venv/bin/elliottwaver brief 000688.SH --timeframe 15m
.venv/bin/elliottwaver history 000688.SH --timeframe 15m --json
```

15 分钟简报从本地同一模式的历史查找在当时已经发行的日线预案。日线、60 分钟和 15 分钟数据各自保存来源及可用时刻。默认用完整 15 分钟收盘确认，同时记录触价和回踩的备选观察。背景待齐、点位不可比、缺口、追价越限、同根冲突及父预案失效都有各自状态。跨 feed 需要两天完整的重叠原始指数行情核对。相对量使用同源且同一当地时段的历史中位量。原有 5 根盘中事件观察窗可独立结算。日线预案发行时冻结触发方式、回踩容差及数据时效，之后的配置调整只影响新预案。实时扫描使用实际接收时刻核对完整证据，隔夜仍有效的预案继续追踪前一会话的突破。未确认的盘中提醒可在历史页单独查到。

可选事件与广度输入由 `index_guidance.context_files` 指定。每份 1.0 版 JSON 绑定主指数代码，支持 `membership`（成分生效时间、权重、公告和接收时刻）、`closes`（成分每日收盘、可用时点和价格口径）、`events`（调样或业绩、预计/实际时间、版本与撤回）和 `event_coverage`（来源覆盖区间和标的）。使用带时区的 ISO 8601 时间。导入后在缓存中按内容摘要留档。休市窗口始终按交易日历显示，公告和业绩覆盖缺失时显示对应状态。窗口内用每一天当时已知的同一组成分权重计算暴露和覆盖，分别报告最高暴露及最低覆盖。收市后，无有效预案的持有期从下一场交易会话计数，当天的已知事件仍可显示。

经典规则的日线和 15 分钟简报还可从这份文件读取 `wave_rosters` 和 `wave_bars`。两项都可不填，不影响日常数浪。旧 `membership` 和 `closes` 仍用于市场背景，不会自动升格为按浪证据。

- `wave_rosters` 每条是一份完整成分快照，含 `source`、`revision`、`announced_at`、`received_at`、`effective_from`、`effective_through` 和 `members`。每个成员有 `symbol`、`weight`，整份权重合计为 1，不能只列成交最活跃的几只。
- `wave_bars` 每条绑定一个 `symbol`、`source`、`revision`、`timeframe`、`session`、`start_at`、`end_at`、`available_at`、`received_at` 和 `basis`。广度使用同价制的 `close`，代理量使用带 `volume_unit` 的 `volume`。未完成栏用 `is_final: false`，不参与计算。日线可用核实的交易所开收市时点，盘中必须匹配同周期和实际区间。

「按浪成分证据」给出沿该腿方向上涨或下跌的可比成分比例。原生量不可用时才核对成分代理量，按成分分别计算两窗中位量之比，再统一使用第一窗的成分权重汇总。两窗时长不等、更换成分或可核覆盖低于 `breadth_min_coverage` 时不报数，成员不变时只更新权重不会更换比较基准。代理量不等于指数原生量，也不改数浪、概率或预案。报告 JSON 保存输入文件摘要、成分和行情版本证据，可与缓存中的 `index-context/<摘要>.json` 核对。

配置中的 `market_context`、`event_context` 和 `intraday_tracking` 可独立开启或关闭。背景与事件只用于展示。盘中触发结果以指数点位及原始 K 线留证。

**美股全时段简报。** 分时段跳空分别对照上一全时段收盘和上市地常规正式收盘。正式价保留原始见证，与全时段分析价比较时要求价格转换有可核对的原始及复权行情。首栏证据不齐时不以较晚价格冒充开盘。相对量按同一交易阶段、槽序和时长比较。提前收盘日 13:00 的盘后第一槽，比较正常日 16:00 的盘后第一槽，不比较正常日 13:00 的常规栏。已成交、缺量和未实收分别影响结果与样本覆盖。指数没有原生量时不能把工具或成分代理量写成指数原生量。

全时段股票、ETF 与原生扩展时段指数的可选背景文件使用 `version: "1.1"`。`subject_role` 取 `STOCK`、`ETF` 或 `INDEX`，`session_profile` 必须等于快照中的 `provenance.session_profile`。股票只引用自身财报，不设成分权重。ETF 读取整份当时已知的持仓，指数读取整份当时已知的成分。两者使用上文的 `wave_rosters` 和 `wave_bars`，不把旧 `membership`、`closes` 当成完整名单。21:00 后的事件按下一交易日归属。确认过的停复牌另列原始状态的发生和实收时刻。背景 JSON 的版本与摘要保留在本地，冻结复跑时可把 `context_files` 指向当时归档的那份文件。

### 4.6.3 单指数 ETF 回放与影子研究

使用 `scripts/evaluate_briefs.py` 的单指数执行协议，将已发行日线预案或已存档的盘中触发关联至一只 ETF。指数条件用于判断何时启动及退出，ETF 自身的原始价格用于成交、止损、目标及资金约束。默认只模拟现金账户做多，并从触发可见后的下一次合格 ETF 开盘撮合。短线和波段共享现金和风险额度，优先级随协议冻结。ETF 的持有会话从首笔买入开始计数。开盘报价超过工具追价上限时取消该入场，指数提前退出及研究截止仍各有时间约束。

以买卖盘口和可见开盘量作保守成交依据。只有日线原始 OHLC 时，另跑明确标记开盘价代理的情景；同根止盈、止损仍登记顺序歧义，退出指令按下一次合格开盘处理。真实开盘数据未覆盖、数量不足、停牌或风控限额都会留在订单记录。初版只接日线执行报价，盘中信号也使用后续合格开盘，ETF 盘中撮合留待更细报价资料。

退出比较提供固定目标、停滞、分批止盈和按前一已观察高点更新的跟踪退出。系统尽可能匹配相同成交时刻、价位和数量的入场，单列无法匹配或仍持有的样本。工具收益和指数顺逆向点数各用自己的尺度。

仅按价格阈值比较的 `GEOMETRY` 基线也需要完整交易时段的原始和分析日栏。部分时段日栏即使在收件截止前到达且收盘价越过阈值，也不能作为入场依据。

历史回放在本地可复算，无需 Modal。影子验收从预先封存开始，在真实时间收集发行及报价证据，待观察窗成熟后评分；采集可用持续运行的本地主机或服务器。真实委托及费用对账需另外提供成交回报。 [执行协议与命令](protocols/README.md#单指数-etf-执行研究)

### 4.7 自选批量

```bash
mkdir -p reports
printf '600519.SH\n000300.SH\n' > reports/my-watchlist.txt
.venv/bin/elliottwaver watchlist reports/my-watchlist.txt --workers 2 --retries 1 --json
```

文件每行一个标的，空行和以 `#` 开头的注释会被忽略，合法代码按规范写法去重。`--workers` 可设为 1、2、4 或 8，`--retries` 可设为 0 至 5，`--retry-delay` 设置两次尝试之间的秒数。非法代码按原文记录，其他标的继续处理，命令最后返回首个失败标的的退出码。已生成但状态为 `INSUFFICIENT_DATA` 或 `STALE_DATA` 的摘要也计为失败，可用 JSON 条目的 `path` 和 `error` 排查。

批量摘要保存在 `reports/watchlist/`，各标的的入口页链接到 JSON 原件。要生成某只标的的网页简报和图表，单独运行 `brief SYMBOL --charts`。如需给整批选用其他周期，传 `--timeframe 1w`。批量行情来源通过 `--config` 配置，美股仍需要对应 feed 的凭证。`--model-registry DIR` 可指定已有的模型注册表，默认使用缓存目录下的 `models/`。

### 4.7.1 到期结算

先生成 `brief` 并保留其报告目录。以下示例核对贵州茅台的一份日线摘要。从 `history` 结果选择要核对的日线记录，将它的 `path` 加上 `/brief.json`。等待观察期结束后下载覆盖到期日的快照。

```bash
.venv/bin/elliottwaver history 600519 --timeframe 1d --json
DAILY_BRIEF_JSON='替换为所选日线报告的完整 brief.json 路径'
.venv/bin/elliottwaver data fetch 600519 --timeframe 1d --refresh
OUTCOME_SNAPSHOT_ID='替换为新下载行情的完整snapshot_id'
.venv/bin/elliottwaver settle "$DAILY_BRIEF_JSON" \
  --snapshot "$OUTCOME_SNAPSHOT_ID" --output reports/settlements-600519.json --json
```

目录参数会递归读取报告，也可以传一份报告的 `brief.json`。结算只读取缓存，省略 `--snapshot` 时使用每份报告自己的源快照。替代快照应与报告的标的、周期、feed 和复权口径相容，并覆盖所需到期日。周线报告也可使用由日线快照派生的周线行情。混合标的或口径先按报告分别结算。使用自定义缓存时，传同一份 `--config` 或传 `--cache-root` 指向存放快照的目录。

- 查看 `records[].status` 和 `records[].latest.outcome`。进入 `SETTLED` 后可读实际标签。尚未覆盖必要行情时显示 `RIGHT_CENSORED`，应有交易会话缺数据时显示 `INCOMPLETE_DATA`。行情补齐后以新快照重跑。
- 结算使用报告发行时的收盘价、ATR、候选边界和预定会话。LIVE 的 5 周、20 周收盘和 8 周首次确认、首次到价，按原发行窗口核对。首次确认和首次到价逐周检查，不能跨过缺证的周。收盘事件只用到期周末场的收盘价，但到期周也必须收齐所有实际交易会话的原始和分析日栏。各栏都须覆盖完整会话，只给一根周线或末场日栏不能补齐证据。休市日不算缺栏。已冻结的会话不足时，只在已知交易所日历内补足，不顺延原窗口。
- 短期触价使用截止时已可用的完整 K 线。盘中事件按冻结的 5 个精确时隙逐根核销，结果记录触发 K 线的 `bar_id`、起止时刻和价格口径。同根触及目标与失效时保留 `AMBIGUOUS_SAME_BAR`，前面有未知缺口时先记 `INCOMPLETE_DATA`。结算快照与发行的会话安排冲突时，短期事件显示 `SETTLEMENT_CALENDAR_MISMATCH` 并保留待核。美股换用修订的复权快照时，无法确认价格换算比例会显示 `PRICE_BASIS_UNVERIFIED`。
- 每个 `brief_digest + event_id + scope` 只算一次。同一判断导出为多个格式时会去重。行情修订后保留 `initial`，更新 `latest` 和 `latest_revision`。路径无效、没有报告或有报告/快照处理失败时，退出码为非零。

全时段股票和 ETF 的盘中核销按各份报告的周期选取快照。1 分钟独立预案和 15 分钟日线承接预案分别传各自周期的后续快照。 [盘中核销的 1 分钟示例](#us23h-independent-plans)

### 4.7.2 支持矩阵

```bash
.venv/bin/elliottwaver support-matrix
# 完成 4.8 训练后，可读所产出的模型汇总
.venv/bin/elliottwaver support-matrix \
  --model-summary reports/models/summary.json \
  --output reports/support-matrix.json --json
```

输出各资产类型、周期、事件的 `model_status`、`applicable_model` 和未通过原因。传入训练汇总时，研究结果显示在 `research_status`。有完整简报和模型登记时，可核对特定标的、行情源、周期、卡片及时间。当次简报的输入身份在矩阵中显示为 `REPORT_LINKED`。

```bash
.venv/bin/python scripts/support_matrix.py --run-tests --test-receipts reports/support-tests
.venv/bin/elliottwaver support-matrix \
  --test-receipts reports/support-tests \
  --model-registry .cache/elliottwaver/models \
  --brief-report "$BRIEF_DIR" --json
```

`BRIEF_DIR` 指含 `manifest.json` 的简报目录。模型默认按该简报的行情截止时间核查，全时段实时简报按冻结的发行时点核查。可用带时区的 `--at` 复核撤回前后的状态。全时段研究行另列 `session_profile`、`phase_holdout`，有匹配简报时列出 `signal_phase`。缺少当前源码对应的测试回执时，矩阵显示 `UNVERIFIED`。

全时段验收可另传 `--us23h-seal` 和 `--us23h-audit`。输出分开显示定向离线签收与前向对账摘要。摘要中的成功行须有必要的回执身份和时钟；`AUDIT_SUMMARY_ONLY` 表示矩阵没有重新读原始行情与发行回执，不授予自动启用资格。对指数的独立工具有行情，并不改变原生点位的支持范围。 [封存和审计命令](protocols/us23h-forward.md)

新实时简报保存 `issuance.json`，记录报告可读时刻并绑定清单。日线、周线和盘中推演均以尚未开始的完整观察期为准。跨过首期开盘时，CLI 用新的发行时点重算。历史归档仍可查询和结算，正式前向评分要求可校验的实时发行回执。

### 4.8 离线评估与概率研究

评估、训练与支持矩阵是可独立运行的研究流程。先用 `data inspect` 确认协议中的每个快照在指定的 `cache_root` 中。仓库保存了[四标的冻结协议及取数说明](protocols/README.md)。新环境按该说明准备自己的协议副本。

```bash
PROTOCOL=docs/protocols/roadmap-repair-2026-heldout-smoke.json
.venv/bin/python scripts/evaluate_briefs.py \
  --protocol "$PROTOCOL" --output-dir reports/eval
.venv/bin/python scripts/train_forecasts.py \
  --protocol "$PROTOCOL" --decisions reports/eval --output-dir reports/models
.venv/bin/elliottwaver support-matrix --model-summary reports/models/summary.json
```

评估输出 `decisions.jsonl`、`events.parquet`、`summary.json` 和 `manifest.json`。周线样本可以从日线快照派生。先看 `summary.json` 的样本量、成熟比例和分组结果，需要核对单条判断时再看明细。

协议可用 `grid.outcome_as_of` 截止标签观测。精确时刻必须带时区，日期按交易所当地日理解。到截止尚不可见的标签不计入训练。旧评估如果保存了超过截止才可见的标签，应重新计算再合并。

| 事件 | 衡量什么 |
| --- | --- |
| `CLOSE_BAND_5D_V1` / `CLOSE_BAND_2W_V1` | 期限末收盘价相对判断时的收盘价 ± 1 个 ATR，高于上界为 `UP`，低于下界为 `DOWN`，其余为 `RANGE` |
| `CLOSE_BAND_5W_V1` / `CLOSE_BAND_20W_V1` | 同一价格分档，期限分别为 5 个、20 个交易周。LIVE 到期周须有完整日线证据 |
| `CONFIRM_FIRST_20D_V1` / `CONFIRM_FIRST_8W_V1` | 候选在 20 个交易日或 8 个交易周内，是否在失效前先满足确认条件 |
| `TARGET_FIRST_20D_V1` / `TARGET_FIRST_8W_V1` | 候选在同一期限内，是否在失效前先到达主目标区 |
| `ADVANCE_FIRST_5D_V1` / `ADVANCE_FIRST_2W_V1` | 候选在短期观察期内，是否在硬失效或阶段退出前满足推进条件 |
| `OUTLOOK_TARGET_FIRST_5D_V1` / `OUTLOOK_TARGET_FIRST_2W_V1` | 候选在短期观察期内，是否在硬失效或阶段退出前到达可观察的主目标区 |
| `ADVANCE_FIRST_{1M,5M,15M,30M,60M}_5B_V1` | 盘中候选在冻结的 5 根主周期 K 线内，是否先满足推进条件 |
| `OUTLOOK_TARGET_FIRST_{1M,5M,15M,30M,60M}_5B_V1` | 盘中候选在同一 5 根窗口内，是否先到达可观察目标区 |

盘中协议在 `samples[].source_timeframe` 写分钟周期，`grid.cadence` 使用 `EVERY_BAR`，`grid.step` 选择每隔多少根 K 线生成一个决策点。`events.parquet` 额外保留 `decision_at`、`due_at`、`period_starts`、`period_ends`、`trigger_bar_id`、`trigger_start_at` 和 `trigger_end_at`。评估、回放和结算使用同一个盘中观察窗解析器。

单指数盘中概率研究可用 `feature_version: "5"`。它记录有符号门槛距离、实际背景周期和数据年龄，按原卡片位置、精确的决策时刻及完整 5 根 K 线的接收时刻做训练和留出。展示概率前还会核对标的适用范围、该指数的校准分箱和模型有效期。当前真实单指数冻结样本仍显示 `INSUFFICIENT_EVIDENCE`，简报保留条件与点位，概率字段留空。 [盘中训练与前向协议](protocols/README.md#单指数盘中概率研究)

事件的期限、价格坐标和候选条件在决策时冻结。触价事件若在同一根 K 线上同时达到目标和失效边界，会标记 `AMBIGUOUS_SAME_BAR`。评估可以使用后来取得的冻结快照，`DECISION_TIME` 表示按模型批准时间选模，研究结果仍是冻结数据回放。

样本较多时，可以把原协议分别复制到多个文件，每份只改 `samples`，从同一份源码分别跑评估，然后按完整协议合并。合并会检查样本覆盖、配置和生成各批结果的源码指纹。

```bash
.venv/bin/python scripts/merge_evaluations.py \
  --protocol "$PROTOCOL" \
  --input reports/eval-part1 --input reports/eval-part2 \
  --output-dir reports/eval-merged
```

合并完成后，训练时使用 `--decisions reports/eval-merged`。

训练校验评估清单和文件哈希，按市场、证券类别、周期、feed 与复权口径分别生成模型，并按事件预定到期日剔除跨分段样本。单组模型在输出目录保存 `model.json`、`summary.json` 和 `manifest.json`。多组运行时，用顶层 `summary.json` 中各组的 `model_path` 找到具体模型。仓库协议的 `release` 字段记录以下发布门槛。

- 相对类别频率、20 根动量、完整价格组三项基线，Brier 和 log loss 改善的配对 95% 区间下界均大于 0；
- 每个展示可靠性档至少 50 个成熟观测和 10 个不同决策日期，且来自至少两个有样本的时间块。预测均值减实际发生率的 95% 区间须在 ±0.10 内。
- 测试样本至少 50 行、10 个日期、5 个标的；
- 支持档覆盖率至少 0.5。

训练结束后先看各事件的 `status` 和 `reasons`。仓库当前没有批准的真实行情模型，日常摘要保持未校准。合格的模型由维护者通过 `elliottwaver.forecast.ModelRegistry.register` 登记到缓存的 `models/` 子目录，须包含至少一个 `APPROVED` 事件，批准日须晚于留出期最后一天。训练目录中的模型文件应保留原路径，供注册表读取。

美股全时段用独立候选和登记。批准时间须晚于协议的精确留出截止。简报按信号栏所属阶段选择已验证范围，例如 04:00 结束的夜盘栏即使到盘前才可用，也不借用盘前审批。只有同一标的、行情源、周期和阶段都匹配，并且总体与本阶段支持档都覆盖模型输出时才显示数值。否则继续保留数浪、观察与失效条件，概率留空。 [全时段研究协议](protocols/README.md#美股全时段与原生指数评估网格)

- `brief` 在默认缓存的 `models/` 中按决策时间查找兼容的已批准模型，并按事件和候选位置批量选择。不同事件可以由不同模型提供，同一事件的主选和备选也可分别注册；旧事件仍可回退到旧模型。可用 `--model-registry DIR` 指定其他注册表。显式 `brief --model /path/to/model.json` 会在加载成功后将摘要标记为回顾性重算。三分类事件中任一分量落入未获支持的档位，整个事件显示 `UNSUPPORTED_BIN`。
- 短期事件的历史评分使用 `data_status: HISTORICAL_HOLDOUT`，输出 `study_mode: RETROSPECTIVE` 和 `operational_allowed: false`。训练的 `freeze` 记录实际完成时刻，`--frozen-at` 可指定模拟的历史切分时刻。旧版候选仍可做历史评分。 [短期事件的实验和验证命令](protocols/README.md#短期事件的历史与前向评分)
- `evaluate_briefs.py --model-registry DIR` 使用决策时已批准且未撤回的模型。另可用 `--model /path/to/model.json` 重算兼容的历史决策，省略批准时间时全部标记为回顾性。如果确实有批准记录，可加带时区的 `--model-approved-at`，只把早于批准时间的决策标记为回顾性。批准日须晚于模型留出期末日。查看明细的 `model_id`、`model_approved_at`、`retrospective` 和汇总的 `model_usage`。

用 30 只沪深个股和 7 个指数重算 2026 年留出后，个股和指数各四项日线事件仍为 `INSUFFICIENT_EVIDENCE`。指数 20 日目标先达的价格基线对照与概率校准均未过。[留出重算与历史压力测试](reviews/2026-11-20-cn-index-probability-recheck.md)

指数目标先达的旧校准候选及对照参数仍可用于冻结历史留出研究。旧版评分不验证当时的发行和标签实收，产物不可注册为运营模型。[历史评分与前向验证边界](protocols/cn-index-target-forward.md)

### 4.9 盲标导出与一致性评分

首版可直接用 AI 编写的独立端点规则复核。输入盲标 JSON 和同一缓存中的快照，输出每例的证据和通过状态。输入完整的日线可逐段核对影线，缺端点或缺证据保留待定。输出范围限于端点形态，子浪证据单列。

```bash
.venv/bin/python scripts/review_wave_cases.py \
  --cases reports/blind-cases.json --cache-root .cache/elliottwaver \
  --output reports/rule-review.json
```

下方人工标注流程可用于研究独立判读认可概率。

先用 `brief` 生成要评审的报告。下面从默认目录中的贵州茅台摘要导出一个可直接打开的静态标注页面。

```bash
.venv/bin/python scripts/label_wave_cases.py export \
  --briefs reports/600519.SH/archive/brief \
  --cache-root .cache/elliottwaver --bar-window 60 \
  --output reports/blind-cases.json --html reports/blind-cases.html
```

导出时校验报告清单和文件，跳过不完整或校验失败的报告。端点按出现顺序编号。页面覆盖「候选」「被拒绝的结构」与「无候选」三类，`--max-per-stratum` 可限制每层数量。源快照无法读取时，仍可导出端点并标记 `BARS_UNAVAILABLE`。要从自备案例 JSON 导出 JSON，可用 `export --input cases.json --output reports/blind-cases.json`。

1. 用浏览器打开 `reports/blind-cases.html`。每位标注者填写自己的 `annotator_id`，独立完成判断。
2. 每个案例可多选浪型、单独选方向，也可选择弃权。确认没有适用浪型时，可留空浪型并勾选「已完成本案例判断」。只有已完成的案例会进入下载的 CSV。
3. 各自下载 CSV。评分前合并 CSV 为 `reports/labels.csv`，只保留一行表头。同一个案例和标注者的组合仅允许一条记录。导入、评分与训练都会拒绝重复提交。

```bash
.venv/bin/python scripts/label_wave_cases.py import \
  --input reports/labels.csv --output reports/labels.json
.venv/bin/python scripts/label_wave_cases.py score \
  --labels reports/labels.json --cases reports/blind-cases.json \
  --output reports/labels-score.json
```

如需计算实际未来涨跌，可从案例引用的快照中取到期收盘价。完整结果单独存档。数据尚未覆盖到期时会标记 `RIGHT_CENSORED`。

```bash
.venv/bin/python scripts/label_wave_cases.py direction \
  --cases reports/blind-cases.json --cache-root .cache/elliottwaver \
  --horizon 5 --output reports/direction-labels.json
```

需要训练识别模型时，先冻结按案例分配的训练、校准和留出集。在合并后的 CSV 中新增 `split` 列，填 `train`、`calibration` 或 `test`，同一案例的全部标注必须使用同一值。重新执行 `import`，再运行训练和预测。

```bash
.venv/bin/python scripts/train_label_models.py \
  --cases reports/blind-cases.json --labels reports/labels.json \
  --output-dir reports/label-models

# 只对 APPROVED 模板预测
.venv/bin/python scripts/label_wave_cases.py predict \
  --cases reports/blind-cases.json --model reports/label-models/label-model.json \
  --output reports/label-predictions.json
```

手工编辑 CSV 时，沿用页面下载的字段 `case_id, annotator_id, selected_patterns, direction, abstain, reason`。`selected_patterns` 可用 `|` 分隔，`direction` 可填 `UP`、`DOWN` 或 `ABSTAIN`。核对 `labels-score.json` 中各模板的以下指标。

- `recognition_probability` 按案例均权汇总认可比例。
- `double_valid_cases`、`double_positive`、`double_negative`、`discordant_count/cases`。
- `positive_rate_left/right`、`annotation_positive_rate`、`case_positive_rate`。
- `raw_agreement`、`cohen_kappa`。
- `gate` 要求至少 50 个不同标注者双人有效案例、10 个双阳性、10 个双阴性，且 κ ≥ 0.60。未通过时 `eligible_for_calibration=false`。

`--cases` 可提供 case 清单，用于按 case 的 `split` 分组和统计 `missing_cases`；`score` 顶层输出 `by_split`、`abstain`、`empty_selection`、`cases_without_valid` 和 `cases_with_extra_annotations`。`directions` 单独报告标注者涨跌方向的一致率和 Cohen κ。

每个模板的识别模型估计独立标注者认可该浪型的概率。只有通过双人标注门槛和留出校准的 `APPROVED` 模板才会出现在 `predict` 输出中。当前真实标签模型尚未获批，收盘摘要中的价格事件概率另按 4.8 节评估。

美股全时段的独立读图用 `scripts/wave_theory_blind.py` 导出。登记网格后，开发样本用 `export --development-slot "$SLOT"`，正式盲留出用 `seal` 后的 `export --seal`。只把 `review/` 交给判读人。返回标注 JSON 后合并私有档案，不能把同一物理市场区间放入不同切分。 [全时段理论研究与证据格式](protocols/README.md#美股全时段理论回放与匿名盲标)

```bash
.venv/bin/python scripts/wave_theory_blind.py import \
  --review "$PACKET_A" "$REVIEW_A_JSON" --review "$PACKET_B" "$REVIEW_B_JSON" \
  --out reports/scoped-annotations
.venv/bin/python scripts/label_wave_cases.py score \
  --cases reports/scoped-annotations/cases.json --labels reports/scoped-annotations/labels.json \
  --output reports/scoped-agreement.json
.venv/bin/python scripts/train_label_models.py \
  --cases reports/scoped-annotations/cases.json --labels reports/scoped-annotations/labels.json \
  --output-dir reports/scoped-recognition
```

识别训练的 `summary.json` 按队列给出 `model_path`。预测时选择同一标的、时段及来源的模型。对照输出中的汇总一致率只用于描述，是否支持某个模板要读对应队列的样本和门槛，证据不足不显示概率。

## 5. 找到并查看报告

查看某只股票或指数时，打开 `reports/<标的>/index.html`。例如 `reports/000688.SH/index.html` 汇集科创 50 的日线、盘中和详细分析。终端在每次分析后给出该入口。页面更新时会校验简报的归档文件和实时发行回执。某份报告校验失败时，列表使用该周期上一份有效报告。页面另列回放、演示和最近归档。只导出 JSON 时，入口直接链接可用的 JSON 文件。

```text
reports/
  000688.SH/
    index.html
    archive/
      brief/<行情日期>_<产物摘要>/
      analysis/<行情日期>_<产物摘要>/
```

结算和研究脚本可读取 `reports/<标的>/archive/brief/` 中的原始摘要。用 `elliottwaver history SYMBOL --json` 可查询本机已登记的摘要路径。指定输出根目录时，固定入口和归档也一起写到该根目录。

验证、实验和研究的本地存档不在标的入口页中，按用途查阅[报告目录说明](../reports/README.md)。旧布局的 `reports/CN/`、`reports/US/` 和 `reports/watchlist/` 下的 `CN/`、`US/` 日常归档已从本工作区清理，历史验收记录中的旧路径只用于说明当时的运行位置。

<a id="brief-storage"></a>

### 简报按需出图与五日保留（1.5.1）

**升级前请注意**，第一次成功发布日用报告时，程序会清理本次输出根目录中已过期的日用简报、单周期分析报告、配套图表及多指数批次，包括能识别的旧版日用报告。需要长期留档时，请先用外部工具保存，或在实际使用的配置中合并以下设置。程序直接删除到期产物，没有回收站或恢复命令。

```yaml
output:
  brief_charts: false
  retention:
    enabled: false
```

`brief_charts` 默认为 `false`，`retention.enabled` 默认为 `true`。按每个市场最近已开始的五个交易日计算，按发布时间归属，同一天的多份都保留。假设上周和本周一正常开市，周末休市，本周一开市前仍保留上周一到周五，开市后首次成功发布则保留上周二至本周一。中途没运行的交易日也计数。中美混合批次在涉及的市场都过期时才删除。补图、查看、重建不延长保留期。回放与研究不触发日用清理。

多个配置共享输出目录时，程序会核对简报在当前缓存历史库中的登记。不能确认归属的简报会保留并提示，待使用原缓存时再清理。组合中某个批次损坏时会跳过该批次，其余可验证批次仍按期清理。美股 23 小时交易的独立分时预案在原报告到期后继续按原回执跟踪。

对同一已发行的实时指数判断重试，可通过 `--format html,md` 或 `--output-dir` 另存展示副本，沿用原摘要和原发行时刻。原件到期后不会重新发行。若历史观察因数据口径改变而不可比，未列在主备卡片中的观察也会结束跟踪。

清理过期简报时，程序先核验并登记决策和发行回执，再将原目录移出正常读取路径，最后删除文件。若删除过程中断，历史查询仍可读取已登记决策。下次在同一缓存和输出目录成功发布时，会重试清理残留目录。

到期后 `history SYMBOL --json` 中的 `report_state` 显示 `EXPIRED`，`path` 为空。意外缺件单列 `UNREADABLE`。查看过期批次用 `show --run` 会收到到期提示，`rebuild` 只重建仍可读的入口。五日仅限制日用文件。请保留历史库和快照，跨期比较和 20 日核销仍需要它们。可以执行 `elliottwaver settle 完整的brief_digest --snapshot 后续快照ID --json`，缓存位置不同时加 `--cache-root`。新增的 `wave_observations` 逐条件列证据，独立条件的后续触及不改变整套假设的首次事件，也不计入正式预案统计。

默认简报可直接离线阅读。临时带图运行 `elliottwaver brief SPX --charts`，也可显式使用 `--renderer svg` 或 `--open`。只写 JSON 时不能同时要求图表。查已有简报的图，用 `elliottwaver reports chart 简报目录 --open`，参数是含 `brief.json` 的目录。它先核对原件，已有图直接复用。否则从匹配的缓存离线补图到 `archive/charts/`，不更新行情或重新发行。缺输入时请核对 `--config` 所指的缓存。专门看图可继续用 `analyze` 和 `demo`。

| 摘要文件 | 内容 |
| --- | --- |
| `index.html`、`report.md` | 默认生成的收盘摘要 |
| `daily.json`、`daily.html` | 主周期完整结果，图表按需生成。主周期为周线时沿用同样的文件名，可看 JSON 的 `timeframe` 确认 |
| `weekly.json`、`weekly.html` | 有完整周线背景时保存结果，图表按需生成 |
| `brief.json`、`manifest.json` | 摘要数据和产物校验清单，始终保存 |

`brief --format json` 的原始摘要只保存 JSON 产物。`--format html,md` 包含 HTML 和 Markdown，`--renderer svg` 可更换图表渲染器。同一个业务判断以 `brief_digest` 标识。实时重试沿用原发行，新增图表在原件之外保存。

`analyze` 和 `demo` 输出单周期报告。终端最后会给出类似信息。

```text
报告入口 · reports/600519.SH/index.html
快照：<快照ID>
```

默认真实分析写入 `reports/`，演示写入 `reports/demo/`。归档目录名的日期为最后一根纳入分析的 K 线所属交易日。指数报告使用相同结构，并在报告头部标注“品种：指数”。

```text
reports/
  600519.SH/archive/analysis/2026-11-16_<产物摘要>/
    chart.html       交互图表
    report.md        文字报告与评分依据
    analysis.json    完整结构化结果
    manifest.json    文件校验值与输入/结果身份
```

HTML 包含 K 线、成交量、MACD 三个面板。可以通过图上方的下拉框切换候选，通过工具栏缩放、平移和重置视图。鼠标移到已确认拐点上，可查看极值时间与确认时间。

图中的蓝色折线表示已确认拐点，橙色虚线表示未确认的进行中端点，绿色点线表示条件性参考路径，绿色区域表示目标带。失效价为红色水平线，其他条件线为蓝灰色；具体比较条件以 `report.md` 或 JSON 为准。参考路径横轴按主周期 K 线根数表示，不是确定的日历日期。

指定输出根目录或导出格式：

```bash
.venv/bin/elliottwaver analyze 600519 --output-dir reports/my-scan --format html,md

# 直接生成 PNG，无需 Kaleido
.venv/bin/elliottwaver analyze 600519 --renderer svg --format html,png,md

# 完整 JSON 输出到终端，文件报告仍会生成
.venv/bin/elliottwaver analyze 600519 --format json --json
```

`analysis.json` 和 `manifest.json` 始终写入；`--format json` 时，分析归档只有这两个基础文件。要额外导出 Plotly 的 PNG，需安装 `.[png]` 并满足 Kaleido 的浏览器要求；上面的 SVG 渲染命令可直接生成 PNG。

分析归档中的 `latest_<周期>_<配置摘要>_<feed>.json` 是程序使用的路径指针。日常打开标的目录中的 `index.html` 即可。

## 6. 怎么理解分析结果

先看数据截止日期和总体状态，再比较候选，最后阅读条件及证据。

### 6.1 总体状态

| 状态 | 含义与处理方式 |
| --- | --- |
| `OK` | 存在达到当前评分门槛的候选；继续查看规则、覆盖度和失效条件 |
| `UNCLEAR` | 候选不够清晰，或没有达到门槛的候选；这是正常结果 |
| `SEARCH_LIMITED` | 搜索达到预算限制，候选枚举不完整；可检查配置和搜索诊断 |
| `INSUFFICIENT_DATA` | 数据根数不足，或分析范围内存在未知缺口；先检查输入数据 |
| `STALE_DATA` | 输入未覆盖请求截止时刻；更新行情，或明确使用旧快照 |

数据在分析前校验失败时，命令可能直接输出错误，不生成图表。报告已经生成也不等于数据状态为 `OK`，仍需查看状态字段。

### 6.2 候选、评分与阶段

| 字段 | 怎么读 |
| --- | --- |
| S1、S2、S3 | 本次展示的不同数浪候选，按评分排序 |
| 质量分 | 0–100，表示工程评分规则下的证据质量 |
| 证据覆盖 | 适用特征中已取得证据的比例；缺特征不会凭空提高质量 |
| 候选权重 | 已枚举、达标候选之间的相对评分权重，不是成功概率 |
| `omitted_weight` | 达标但未进入 Top-K 的候选权重；因此展示权重之和可能小于 100% |
| `ambiguity` | 结构歧义，`LOW / MEDIUM / HIGH` 表示当前候选之间的区分程度 |
| `W3_DEVELOPING` 等 | 当前处于第 3 浪等进行中阶段，最后端点尚未确认 |
| `B_DEVELOPING / C_DEVELOPING` | ABC 模板中的 B 浪或 C 浪进行中 |
| `COMPLETE` | 当前模板已完成；查看 `next_leg_bias` 判断程序评估的下一段方向 |
| 浪级 | 经典规则区分由精确父子证据核实的相对浪级、九级名称的跨度提示和未证绝对浪级。不同浪级不宜直接比较。旧规则仍用五档跨度估计。 |
| 父级上下文 | `VERIFIED` 要求候选与更高浪级的已确认父腿端点吻合，方向一致，且子模板符合该浪段的规则。`PROVISIONAL` 表示仅有时间包含关系、端点仍在形成，或父模板的内部规则待确定。`UNKNOWN` 表示本次枚举未找到符合条件的关系。 |
| 父级关系 | `EXACT_LEG` 表示两个端点的时间、价格和高低类型均对齐。`CONTAINED` 表示候选的时间区间位于父腿内部。`UNKNOWN` 表示没有父级关系。 |
| 子浪状态 | `VERIFIED` 表示所有父腿都已确认并通过位置和子模板硬规则。`UNVERIFIED` 表示认证未完成。`UNAVAILABLE` 表示缺少适用规则或足够的细尺度拐点。 |

单指数经典规则枚举普通推动、截短及延长、ABC 锯齿、三类平台、收敛及扩散三角形、引导及终结楔形、双重及三重复合调整。必要的内部证明不因关闭可选子浪深度而跳过。缺必要证据时报告区分几何轮廓和已证亚型，不把搜索受限当作规则失败。`pattern_direction` 是整个模板方向，`next_leg_bias` 是下一段方向，二者在完成态可能不同。 [可核对的理论范围](protocols/elliott-wave-theory-coverage.md)

推动浪与楔形按各浪自身起点计算浪 1、3、5 的百分比长度。浪 3 短于浪 1 时，进行中的浪 5 按同一口径显示失效价。`ew-rules-v5` 在计算和展示时共用同一个精确触线价格。上涨看最高价、下跌看最低价，触线有效，严格越界才失效。完成三角形的 E 浪须形成净回撤。顺势三角形允许 B 浪越过 A 浪起点。 [规则与复验](reviews/2026-11-20-elliott-rule-conformance.md#修复复验) · [分价边界复验](reviews/2026-11-21-wave-engine-followup-repair.md)

### 6.3 条件、目标与证据

`report.md` 中会列出以下项目：

| 项目 | 含义 |
| --- | --- |
| `INVALIDATION` | 失效条件；触发后当前结构假设不再成立 |
| `CONFIRMATION` | 确认条件；达到指定价格条件后取得新的确认依据 |
| `STAGE_EXIT` | 当前阶段的退出边界 |
| `target_zones` | 条件性目标价格区间，附计算方法与独立方法数 |
| `EXCLUDED_STRUCTURE` | 硬规则通过、证据覆盖达标，但质量分未达门槛的结构；列在 warnings 中，不参与候选权重归一化 |
| 规则 `PASS / PENDING` | 当前约束未被证伪 / 尚待后续行情确认 |
| 证据 `UNAVAILABLE` | 尚未取得该项证据；不能按已验证处理 |

条件中的 `HIGH`、`LOW`、`CLOSE` 分别指最高价、最低价、收盘价，`< / <= / > / >=` 指明比较方式。例如 `LOW < 100` 表示最低价低于 100 时触发。

`COMPLETE` 模板的目标区使用 38.2%、50%、61.8%、78.6% 和 100% 回撤位；如果价格已经越过 61.8%，仍会给出更深的条件性目标，而不是直接显示无目标。

默认的 `ew_score_v2` 评分中，第五浪的 Fibonacci 证据同时比较浪 5/浪 1 与浪 5/浪 3，并纳入 1.618、2.618、4.236 等扩展位；两种关系取较优拟合，不要求同时满足。这是新的工程评分口径，不能据此认定预测效果提高。

如需原第五浪评分，在 YAML 中配置 `scoring.profile: ew_score_v1`：只比较浪 5/浪 1，核心比例为 1.0/0.618，次优比例 1.618 的权重为 0.7，sigma 为 0.10。它保留旧评分公式，其他目标推演和报告仍使用当前引擎。报告底部的引擎标识和 JSON 的 `engine_version` 会追加当前 profile，例如 `.../0.1.0/ew_score_v2`；切换 profile 或升级引擎后，配置/结果摘要会相应变化，不应期待旧结果 ID 保持一致。

旧规则以 K 线跨度估计浪级。日线约 `<=60 / <=250 / <=1000 / <=2500` 根对应 `MINOR / INTERMEDIATE / PRIMARY / CYCLE`，更长为 `SUPERCYCLE`，周线约 `<=13 / <=52 / <=260 / <=520`。不同浪级的候选同时出现时，应优先在同一浪级内比较。

`classical_v1` 分开显示「绝对浪级未证」和可核实交易跨度的提示。例如同属 Minor 提示的两个候选，仍可能有已证的父子关系。「子结构低一级」只说明已核实的父腿与子树，不代表已推出全局绝对浪级。跨度提示不决定主备取舍。 [经典规则状态](IMPLEMENTATION_STATUS.md#090-经典规则本地验收)

切换周期时，可对照报告里各周期实际用了哪段已完成行情。盘中适合看短时摆动，日线用于观察日间摆动，周线把较长走势压缩为完整周。当前周没有闭合时，日线仍可能有更新，周线不会用这几根日线补出一个已完成父腿。报告的「所用行情」范围可能包含预热栏，不等同于首选数浪的起点。

如果同一根行情的极值既可作为推动浪仍在延长的暂定端点，又已确认是另一套平台数法的 B 点，经典规则简报可显示「同一极值的两种数法」。这组解释不改变主选、预案或概率，也不代表平台 C 已完成。历史按原报告的价格口径分别核对两支条件。看到「未触及」只表示在已核对的窗口内没触及，不等于该数法已证。若同一根行情无法说明本支条件的先后，则保留歧义。

历史中的「暂定端点移动」和「阶段推进」都是数法延续，不等于换浪。「原备选成为主选」会保留它来自上次的排行卡还是曾额外并列显示的数法。如果已证分组或父位被替换，报告另列结构变化。盘中行情来迟时，报告不会把尚未收到的行情当成已知失效。

经典规则报告把当前浪的观察位、下一浪的确认位、失效位和阶段退出位分开。用 `settle --json` 核对这类简报时，`latest.condition_audit` 保存各条件原价、比较方向、原始行情栏和可核实时刻。观察位的触及不是下一浪确认。若一根 K 线同时触及失效位和阶段退出位，无法判断先后时保留两条条件及歧义，不当成某条条件先触发。

推动的第 1、3、5 浪按各自起点算百分比，不能只比较点数。只有第 3 浪确实短于第 1 浪时，才给形成中第 5 浪一个等长边界。上涨时高价严格越过才失效，下跌时低价严格跌破才失效，触及不算越界。报告使用当次冻结的原价，新报告不会改写旧简报的核销口径。

「延长分组备选」只在相应作用腿已证出自己的五浪时出现，不会因为幅度刚好达到 1.618 倍就确认。单腿延长较常见，两腿各有证明时也会保留双腿解释。三条作用腿各自有证据，也不能合成同级三腿同时延长。更深一层缺证不会抹掉已证的内层五浪。报告把内外层分开，列出价格和栏数的中位比与内层证据可见时间，比例不是交易信号或校准概率。

楔形的「核对依据」现在把收缩或扩散的轨宽变化、浪 4/2 与浪 5/3 的长度，以及浪 4 的正统终点和实际区间极值分开列出。终点没进入浪 1 而区间极值进入时，也会注明对应的原始栏。浪 3 相对于浪 1 的常见长短和楔形的重叠程度都是参考，不会因为不典型就改判失效。父位和细分需另有证明，不能只凭轨形叫引导或终结楔形。

看到「收缩终结楔形第五浪截短」时，第 5 浪终点没有越过第 3 浪，包括恰好触及。程序还要核对第 5 浪期间的真实最高或最低价没有越界，并确认第 5 浪本身是完整锯齿。报告会给出这两个终点、区间极值的原始栏和末腿证据可见时间。差一档但缺子证不会标成截短，引导楔形和扩散楔形也不能用这个例外。该形态是当前数浪的解释，不是单独的进出场信号。

普通推动也可以出现第五浪截短，但末腿必须证出允许的驱动细分，不能借用终结楔形的末腿锯齿规则。末腿终点偏短而中途真实影线已经越过第 3 浪时，不按截短确认。看到「末腿驱动细分已验证」也不代表外层其他子浪或更深层都已证。楔形若只证了几何，报告会明确写「楔形父位未证」。

锯齿 B 浪可以恰好触到 A 的起点，但只要 B 内的真实最高价或最低价越过，原数法就不成立。「锯齿短 C」比较的是整个 C 浪与 A 浪的终点，只有 5-3-5 有证据才确认。「普通推动第五浪截短」比较的是一个推动内部的第五浪与第三浪。一段行情可以是正常推进的 C 浪，同时它内部的第五浪截短，报告会分别列明。

在经典规则的完整平台数法中，详报会列出 B 回撤 A 的比例，以及 C 与 A 两个终点的距离占 A 浪幅度的比例。B 完成时至少要回撤 90%。B 超过 105% 且 C 越过 A 的终点是扩散轮廓。B 越过 A 的起点而 C 未越过 A 的终点时，还要证出各腿的 3-3-5，才确认顺势平台。C 距 A 的终点不超过 A 浪幅度的 25% 只支持「普通平台」的描述，超出不自动淘汰数法。报告注明对应原始栏和可核时刻。

三角形的「收敛、扩散、阻挡」比较 A–C 和 B–D 两条边在相同时间的宽度。阻挡形态的 B–D 边近水平，A–C 近水平不能给它相同标签。B 越过起点描述走法，不会单独把它定成扩散。收敛的 E 可以穿过 A–C 延长线，但真实影线不能越过 C；E 完成时还须相对于整个起点形成净回撤。跨周期详报会把已证亚型、轨宽、B 端点关系分别写出。

扩散三角形的 B、C、D 各自长度须在前一腿的 1 到 1.5 倍之间，C、D、E 另须严格越过前一个同向端点。详报中的 1.05 到 1.25 倍只是常见区间，处在常见带外仍可能是有效数法。若形态还在形成，只有 C 已确认并支持扩散解释时才出现比例提示，且只列已确认的腿。周线主备未展示某个已合格的父数法时，如果日周证据足以核实其浪 4，详报也可单独列出这条关联。

复合调整可以在同一个价格前缀上保留双重已闭合和三重仍在形成两种数法。看到「轮廓已闭合」和「组件待证」时，表示端点齐全但内部组合还没证实，不能当成双锯齿或双重三浪。详报的端点对照分别记录 X 或 X1 对 W、X2 对 Y 的回撤，以及 Y、Z 相对上一作用段终点是否推进。回撤较浅、触及前一段起点，或后续作用段没有创新极值，都不是组合层的自动失效。尚未确认的腿不显示数值，父浪自身的硬边界仍适用。日周父子浪详情会列出已经证明的组合亚型及各组件，即使这一数法不是主备卡。同一父腿若另有可证的普通锯齿数法，也可并列查看。

升级分析规则时，先用旧条款检查截至当前已经可见的行情。已经触发的预案继续沿用旧触发、失效、目标和持有期限。仍在等待的旧预案只记录一次政策取消。盘中回执和结算按完整冻结条款绑定，因此编号相同也不能拿另一份预案的回执来确认。

「作用浪」表示这条腿顺着直接父浪的方向走，不代表它一定是驱动结构。没有展开或证实子浪时，详报只标方向。若输入只提供收盘，或高低价是用不同步的成分股极值拼成，经典引擎不会据此确认波浪、影线触线或盘中预案。图上该栏只画收盘点。

详报若出现「同根双向歧义」，可核对原始 K 线、当时可见时间和尺度门槛。这可能是同一收盘让起始方向不明，也可能是一根 K 线同时触及延伸与反转条件，而开盘没有确定先后。程序不会凭这根 K 线确认转折。详报显示最近六条，分析 JSON 保留完整记录。

同一段日线楔形可能同时符合两个周线解释。例如在一个数法中是 A 浪的引导楔形，在另一个数法中是 C 浪的终结楔形。详报会分别列出两个已证父位，不把它们合成唯一方向。某个父浪不在周线主备列表，也不意味着这一条关联没有证据。展开日周父子浪详情即可查看，JSON 还保留相应的父计数与价格坐标。

经典规则报告的「越轨观察」将线性轨和半对数轨分开。接近指收盘离轨线不超过一个最小报价单位。收盘越轨之后，第一根收回轨内的 K 线仍待确认，下一根完整且继续收在轨内的 K 线才确认回归。只有影线穿轨时不能确定栏内先后，也不能替代收盘证据。推动浪使用重绘平行轨，有相容已证父位的终结楔形使用其内部 1–3 轨。若终结结论只在某一跨周期父腿成立，越轨也只显示在那条父腿下，不并入别的数法或全局主图。可核时间晚于行情结束时，两者分别显示。这是形态观察，不是反转、失效或下单信号。可用 `classical_guidance.disabled` 中的 `G09` 关闭。

推动浪的 1–3 初始轨和 2–4 重绘轨都属于 `G07`，在各自锚点确认后才显示。`G08` 控制锯齿的 0–B 平行通道以及半对数轨。关闭 `G08` 后，其他指引的线性轨仍可用。新轨只进入新报告，历史报告保留当时的轨道。

详报的「条件比例参考」会列出起算价格、被丈量的端点、计算比率和来源组。例如从 150 起算，参考浪从 100 到 120，点数等长是 170，百分比等长是 180。两者是同一组端点的两种口径。不同数法即使算到同一价格，也会分别列出，不视为共同确认。已确认的同级推动浪还可比较价幅和可核验的交易栏耗时。

详报的「交替观察」把普通推动浪 2、4 的回撤、耗时、影线极值和内部形态分开。只有子浪已证，才说它是尖锐、横向或复合。没有显示形态交替、或两腿同型，都不使数法失效。ABC 的 A、B 可以另作对照，C 是否为合格的驱动腿仍须独立查证。可用 `G01`、`G02` 分别关闭两项指引。

「回撤区域参考」显示已证的较小一级浪 4 区间和正统终点。外层浪 4 正在形成时，它参考同一数法中浪 3 的内部浪 4。若完整上涨推动中第五浪的延长分组已经证实，还可查看其内部浪 2 低位。这些位置是观察参考，不是交易触发或失效价。

引导楔形和终结楔形的回撤参考不同。前者从结束端点向起点量 78.6%，后者直接观察楔形起点。两套解释若同时成立，详报分别列在有证据的父腿下，不给一个合并目标。父位未证时不强行选一个。

如果同一推动的浪 1 既能数成普通推动，又能独立证出引导楔形，而且浪 2 已证为锯齿，详报会将这组回撤比率明确列为「同一父位的独立备选」。它不替换原分浪，也不是交易触发价。

`G16` 另比较楔形内部浪 2、4 的实际回撤与 66%–81% 常见带。若在同一推动数法中，浪 1 已证为引导楔形且浪 2 已证为锯齿，另显示浪 2 的 78.6% 参考。普通锯齿的 B 腿会等内部子型可核，再从通用 38%–79% 改用子型专属带。这些是参考，不作为硬规则或交易触发。

日周详报也会列出已证锯齿或平台 B 内的三角形，即使相关周线数法没有入榜。每份回撤参考只用该数法自己的 0、A、B，不借另一数法的起点。日线子证是普通三角形时，周线锯齿 B 的常见带为 38%–50%，顺势三角形则为 10%–40%。平台 B 不套这两档范围，两类 B 浪都不生成浪 4 短推。

「浪级协调性」按同一数法并列同级同向腿的价幅和已核交易栏数。中间有缺栏时只报告可核的端点价幅，不猜耗时。有可核的较小一级结构时，可到子浪详情对照走势外观。不能凭形似排除合法备选。经典引擎默认只显示这些证据，不用它们重排主备。要比较外观对排序的影响，可在研究配置中把 `classical_guidance.appearance_rank_weight` 从 0 调到 0–5 的非零值。加分另列，不改变基础质量分和硬规则。

「黄金分段」列出实际采用的浪 2 或浪 4 分界、后段比例和对应点位。普通浪 5 与有证据的延长备选分开。若浪 5 已结束，报告写明已确认端点，分段价只供复核。超出浪 5 硬边界的点位不显示，形成中已触及的参考也不会继续列作未触及点位。可用 `G17` 关闭。

日周详报中的「同一父链双来源参考」表示周线浪 5 尚在形成，而且用周线浪 1 长度和该数法内部日线浪 4 三角形宽度，独立算出了两个尚未触及的相近价位。两种算法可共用浪 4 终点作为起算点，但不会把换轴或换倍率当成新增来源。其他数法在同一价位有自己的参考时，不会合并。这个价格区间只供人工核对，不是交易触发条件，可用 `G17` 关闭。

「榜外推动证据」可查未进候选榜的合格延长分组和有子浪证明的正统浪 4 端点。每份标原序位、正统点及证据时点。若实际高低价超过正统端点的范围，详报列出越界原价、原始行情栏及解释它的本腿证据。内部摆动即使解释了某个极值，也不能豁免浪 4 真实影线进入浪 1 的硬违规。嵌套延长按父腿分开，不调整主备、权重或交易条件。完整子树和两侧越包络报价可在分析 JSON 查看，收盘简报对应 `daily.json`。

「已完结浪段比例对照」显示正统端点、实测比例和该浪型的参考比率。推动的点数与各段起价百分比分开算，同一丈量不重算两个来源。横向组合不套用多重锯齿比率，收敛和阻挡三角形用 0.618，扩散三角形用 1.618。日周父子浪有自己的比例证据，不会因两种数法的价格接近而合并，也不产生新交易条件。

有已证浪 4 父位的完成三角形会记录短推。首次突破按当时那根 K 线的 B–D 轨和收盘核对，后续斜轨移动不撤销突破。触及短推参考与收盘越过参考是两件事。收盘越过时只标「仍可能延长」，不自动判断反转，也不把已触及的参考价重新当成下一目标。反向越过 E 点才结束当前短推观察。若同一根 K 线首次触及参考与退出位，无法确认先后。缺栏和到期会停止继续核对，但已记录的原始行情和可核时间仍可读。剩余窗口不足时不会发行更长的固定期限事件。可用 `G10` 关闭该指引。

日线三角形即使没有进入主备卡，也可以在「日周父子浪」中随已证周线推动浪 4 展示。它与该区间的其他合法数法并列，只说明这个父位下的短推，不改日线主选、概率或指数预案。父位晚于突破才证实时，报告同时保留原行情时间和较晚的可核时间。

在经典规则的同一个已证三角形里，五腿须逐一核对，最多一腿是复合锯齿或合法的内嵌三角形。若只有一条双锯齿，详报会标出它是哪一腿。收敛外层的 C、D、E 允许有证据的内层三角形，详报把这种数法展开为九段，注明是采用的分浪还是同端点的独立备选。跨周期显示的可核时间不会早于父位证实。平台或两条复杂腿不能组成一个已证三角形。

日周父腿若已有一套可用分浪，另外查到的合法嵌套分浪仍会在详报并列。搜索额度不足会标出哪一腿的额外查证尚未完成，不撤销已有证据，也不把备选变成交易条件。

三角形也可以在双重组合的 X、三重组合的最后 X2，或横向双重三浪的末 Y 中成立。详报会列出整套已证组件和三角形的确切位置。若它在推动浪 2 内，合法数法是整个组合，不是把浪 2 直接叫作三角形。

看到「Y 浪扩散几何（未证实）」时，原始拐点符合扩散轮廓，但不能据此确认横向组合的末 Y，也不能用它生成交易条件。与之并列的其他数法要分别核对，合法的收敛末 Y 仍可获证。

如果完整组合的末 Y 或 Z 是锯齿或平台，详报也可标出 `Y.C` 或 `Z.C` 的终结楔形。这里要求 C 的五腿均已证为锯齿。组合仍在形成或这段 C 属于中间组件时，不能用同样的几何外形确证终结位置。

详报的「复合调整阶段」可以同时显示已经闭合的 WXY 轮廓和仍在走 X2 的 WXYXZ，即使两者都没有进入主备卡。若 X2 已确认但 Z 仍在形成，报告不会提前列出 Z 的正统终点。看到「轮廓已闭合」仍要核对组件是否已证，闭合本身不是确认或交易信号。

「时间观察」从已经确认的正统端点起算 5、8、13、21 档，并分开显示交易栏、交易会话和日历日。15 分钟图的午休不算交易栏，休市日不算交易会话。周图只有能唯一核对到原始日线极值，才显示与日期相关的计时。已经过去的时间点不会继续列为未来观察。报告也可列出同级关联腿的耗时、幅度和参考比率。有可核的 A–C、B–D 收敛轨时，图上的交点仅供观察，不是三角形完成日、目标价、反转或下单信号。用 `G11` 可单独关闭时间指引。

「浪位观察」按实际浪型说明已确认的数字浪、ABC、三角形或 W／X／Y 等浪腿，列出价幅、栏数和可核的 DIF 动量。推动浪比较浪 1 启动和浪 3 中段，不预设哪段一定更快。浪 5 的价格续创和同向动量减弱分开判断，二者同时出现也不确认反转。

「浪中段原生量」是该腿中段三根原始栏的成交量中位数，不是量比。浪 3/1 和浪 5/3 的量比另列，只比较同来源、单位明确且实际交易分钟数相同的完整窗口。遇到提前收盘造成时长不等、缺栏、无量或来源口径不可比时，不显示量比，价格分析仍然保留。未证绝对浪级不套用明确的浪级解释。广度、情绪和成分代理量不能用指数价格代填。`G12` 控制浪位观察，`G13` 控制原生量与量比，`G15` 控制推进速度观察。

经典规则的详细终端和归档报告在「核对依据」中解释数字浪、字母浪及旧称。只有报告的证据截止前已有核实父位，才说明某个候选在该父位内的用途。短期涨跌与数字编号不能单独判定长期牛熊。此处的术语说明不影响主备、目标或失效条件。[术语与证据约定](protocols/elliott-wave-engine-contract.md#经典术语与旧称)

经典规则的实时简报还会列出「实时证据截止」和「信号栏实际接收」。前者是此次分析使用资料的接收边界，后者是最后一根已纳入分析的 K 线实际到达的时间。两者可能晚于请求的市场截止。即使获取时行情跨入下一根 K 线，原报告也不会提前用到它。冻结回放的时点不能当成真实发行回执。

在「核对依据」中，「这一浪仍在形成」指阶段尚未完成。末端价格即使已经出现，只要拐点未确认，就不是已完成端点。「端点已见，但必要细分未证实」则指外层点齐备、内部证明不足，不等于缺行情或触发硬失效。报告会分别提示未知行情缺口和搜索达到上限。较晚资料能支持新报告，不会补写已经发行的报告。

经典规则中的 `COMPOUND_COMPONENT_EVIDENCE_NOT_READY` 表示复合调整的大轮廓看得到，但本周期的固定子组件没有足够的已确认拐点。它不进入主备排序，不表示价格违反了规则，也不排除更细周期能补足证据。分析 JSON 的 `compound_outlines_deferred` 按阶段列出数量和样例端点。

经典规则把较低优先级路径暂存起来，尝试在同一额度内继续查完。只有实际达到展开或保留上限才把相应的根搜索标为受限。分析 JSON 的 `root_frontier_stop`（如果存在）指出首个未完成的根查询及其原始 K 线。没有该字段也可能是后续子浪证明用完额度，这时看 `truncation_reason`。

三角形通过 A–C 与 B–D 轨道的斜率和宽度判断收敛或扩散。楔形采用收敛、非截短的端点模板，检查第 2 和第 4 浪的回撤边界、第 1 和第 4 浪重叠及第 3 浪长度。平台 B 至少回撤 A 的 90%，可越过 A 起点，C 须回到 A 端点附近。双锯齿 X 至少回撤 W 的 50% 且不能触及 W 起点，Y 完成时须越过 W 端点。这些规则用于筛选端点形态候选。

旧增强规则下，已完成收敛三角形使用经典 A 组规则。整体 `VERIFIED` 要求至少四条腿是已验证的锯齿族结构，复杂腿最多一条。首组选法失败时，程序会检查各腿在支持尺度上找到的备选组合。旧报告的 E 腿嵌套三角形以 `PROVISIONAL` 候选提示保留，不用当前经典规则改写旧归档。[旧版规则选择和复验](reviews/2026-11-18-cn-triangle-classic-v6.md)

`--subwave-depth 1/2` 额外检查一层或两层子浪。程序用父腿端点和更细尺度的已确认拐点组成子候选，按父模板和浪段选择允许的子模板，再检查硬规则。普通推动浪第 3 浪只允许 `IMPULSE`。单指数经典规则即使深度为 0，也查证截短、楔形角色及复合调整等形态的必要结构。`--long-term` 默认深度 1。确认证据不足时应查看已证明层数和停止原因。

目标带、条件价和图中分析价格属于同一复权坐标；原始收盘价另存为 JSON 的 `latest_raw_close`。比较不同历史截止日期的 A 股结果时，还应核对复权基准和 `price_coordinate_id`。

父级上下文只使用本次枚举到的候选建立关系，搜索未枚举到的更大结构仍为 `UNKNOWN`。子浪认证覆盖当前实现的 5 浪推动/楔形和 3 浪锯齿/平台，复杂组合调整、running flat、扩散楔形和截短五浪仍未覆盖。单周期分析中的候选字段 `calibrated_event_probability` 保持 `null`。通过发布门槛的事件概率由 `brief.json` 的 `forecasts` 单独提供。

## 7. 日期、时间和锚点

不指定日期时，按当前时间选择已经结束并达到可用时间的 K 线。默认可用时间缓冲为 20 分钟，未完成 K 线不会纳入。

```bash
# 以某个已完成交易日为截止时刻
.venv/bin/elliottwaver analyze 600519 --as-of 2026-11-16

# 分钟分析，必须携带时区
.venv/bin/elliottwaver analyze 600519 --timeframe 5m --as-of '2026-11-16T14:00:00+08:00'

# 限定候选锚点搜索的最早日期，以及数据截止日期
.venv/bin/elliottwaver analyze 600519 --start 2025-01-01 --end 2026-11-16
```

`--as-of YYYY-MM-DD` 对 A 股解释为该日收盘后加缓冲，对美股解释为纽约当地次日零点加缓冲。精确时间必须带 `+08:00`、`-05:00`、`Z` 等时区信息；不能请求未来尚不可用的时刻。

`--end` 限制纳入的交易日期。指定它时，分析报告归入冻结回放。`--as-of` 控制数据当时是否已经可用。`--start` 影响锚点搜索范围，程序仍可保留更早数据用于指标预热和图表展示，因此不应把它当成严格的下载或显示起点。

高级用法：`--anchor YYYY-MM-DD` 将起浪日期限定为该日。该日期必须有可用 K 线；如果没有匹配的合法当前计数，会出现 `EXPLICIT_ANCHOR_UNMATCHED`。盘中还可传入带时区的精确开始时刻，匹配 K 线的 `start_at`：

```bash
.venv/bin/elliottwaver analyze AAPL --timeframe 5m --anchor '2024-01-05T13:35:00-05:00'
```

指定时刻对应的 K 线必须已可用；否则返回明确的锚点错误。日期锚点仍按交易日期匹配，精确时间锚点不会退化为同日任意一根 K 线。

用现在下载的历史行情运行上述命令，结果属于冻结数据回放。供应商历史数据与复权因子可能已经修订，不能据此声称复现了当时真实可取得的数据版本。

## 8. 保存快照与离线分析

正常分析会自动保存快照。也可以先下载数据，再决定如何分析：

```bash
.venv/bin/elliottwaver data fetch 600519 --timeframe 1d
```

命令输出 JSON，其中 `snapshot_id` 是该快照的完整 ID。将其填入下面的变量，保留引号：

```bash
SNAPSHOT_ID='替换为刚才返回的完整snapshot_id'

.venv/bin/elliottwaver data inspect "$SNAPSHOT_ID"
.venv/bin/elliottwaver brief 600519 --offline --snapshot "$SNAPSHOT_ID"
.venv/bin/elliottwaver analyze 600519 --offline --snapshot "$SNAPSHOT_ID"

# 日线快照也可以生成完整周线分析
.venv/bin/elliottwaver analyze 600519 --offline --snapshot "$SNAPSHOT_ID" --timeframe 1w
```

默认快照目录为 `.cache/elliottwaver/`。快照文件及元数据会校验 SHA256，不要直接修改其中的文件。

`analyze --offline` 默认沿用快照周期和截止时间。`brief` 在明确给出盘中快照时自动采用该快照的主周期；没有盘中快照时仍按日线/周线自动选择。标的和 feed 必须匹配快照。日线快照可以派生周线。盘中背景使用同源行情，小时线的日线背景取自快照携带的原生日线。主分析需要对应周期的快照。

若通过配置修改了缓存目录，取数、分析、历史查询和回放时都传同一份 `--config`。验收时使用的 `.cache/live-smoke/` 与默认缓存是两个目录。

显式请求超过快照覆盖的时刻会报 `STALE_DATA`。确需查看旧数据时可添加 `--allow-stale`，结果仍会标记陈旧；该参数不会延长行情覆盖或消除缺口。

## 9. 历史回放

沿用上一节设置的日线 `SNAPSHOT_ID`：

```bash
.venv/bin/elliottwaver replay "$SNAPSHOT_ID" \
  --start 2025-01-01 \
  --end 2026-11-16 \
  --step 5 \
  --output reports/replay-600519.jsonl
```

回放在每个选中时点，仅向同一个分析引擎提供当时已可用的 K 线前缀。至少需要 60 根历史 K 线。`--step 5` 表示每隔 5 根符合日期条件的主周期 K 线计算一次，周线和分钟线也按主周期根数计数。回放默认严格检查缺口。原生周线快照未附 K 线时间格时，从快照声明的交易会话推断预期交易周。复现使用 `--allow-gaps` 的分析时，给 `replay` 也传 `--allow-gaps`，并使用与分析相同的搜索配置和主周期快照。

美股全时段和原生 VIX 分钟回放中，步长从有足够前缀起按**应有时槽**计。缺栏和经证明无成交的槽保留原位置，既不产出价格判断，也不会把下一根有价栏移来补数。manifest 的 `scoped_slot_audit` 列出应选、实得、已核无价、缺栏及前缀不足的数量。即使所选时槽全缺也保留空结果和分母。未保存名义延时的旧快照只按其存档时槽审计，不外推分母。这个回放仍是冻结数据回放，不是历史实收认证。

输出两个文件：

- `reports/replay-600519.jsonl`：每行一份完整分析结果。
- `reports/replay-600519.jsonl.manifest.json` 记录源快照、引擎、配置、日期范围、步长、缺口策略与文件校验值。

这两个名称指向同一代发布产物。切换前失败时，已有的上一代仍被选中。命令返回 `publication_status`，其中 `DURABLE` 表示切换及目录同步均已完成。若返回 `VISIBLE_DURABILITY_UNCONFIRMED`，两个文件已同时切换到新一代，但最后一次目录同步失败，无法确认系统崩溃后仍会保留该切换。这两种状态的退出码均为 0。自动化若要求持久化已确认，须检查 JSON 字段为 `DURABLE`。程序若在并发发布期间读取两份工件，可用 `read_replay_artifact` 一次选定不可变的版本并核对校验值。保留隐藏的 `.replay-600519.jsonl.generations/` 目录才能让两个名称继续可读。

`replay` 用于观察计数随时间变化和验证前缀计算，模式为 `FROZEN_DATA_REPLAY`。如需按固定交易会话核对收盘、确认和触价结果，使用[离线评估流程](#48-离线评估与概率研究)。

## 10. 配置与批量处理

配置文件是可选的，不传时使用内置默认值。可以复制并编辑样例：

```bash
cp -n config.example.yaml config.yaml
.venv/bin/elliottwaver analyze 600519 --config config.yaml
```

常用设置：

| 配置项 | 默认值 | 用途 |
| --- | --- | --- |
| `analysis.timeframe` | `1d` | 默认主周期 |
| `analysis.top_k` | `3` | 默认展示候选数 |
| `analysis.history_years` | `5` | 请求历史年数；分钟历史仍受供应商限制 |
| `analysis.max_analysis_bars` | `600` | 锚点搜索窗口；长历史可提高到 5000 |
| `analysis.max_anchors` | `4` | 最多锚点数；长历史预设为 8 |
| `analysis.anchor_mode` | `recent` | `recent` 取最近锚点；`spread` 首尾兼顾 |
| `analysis.scales` | `[1.4, 2.4, 3.8]` | 多尺度 ATR ZigZag 的阈值 |
| `scoring.profile` | `ew_score_v2` | v2 扩展第五浪评分；可选 `ew_score_v1` 保留原公式 |
| `search.beam_width` | `128` | 搜索束宽；大级别模式 512 |
| `search.max_expansions` | `50000` | 有限搜索的扩展预算；大级别模式 200000 |
| `search.classical_max_candidates` | `6000` | 经典引擎的候选保留上限，不是报告展示数量 |
| `search.classical_retention_policy` | `first_seen` | `stratified_v1` 是研究选项，见[搜索策略与预算](#441-搜索策略与预算) |
| `search.max_bridge_intervals` | `5` | 允许跳过的最大间隔（奇数 1–21）；大级别模式 21 |
| `search.max_subwave_depth` | `0` | `0/1/2`；1 认证一层子浪，2 再向下认证一层 |
| `data.us_feed` | `sip` | 默认美股 feed |
| `data.delayed_access_buffer_minutes` | `20` | K 线结束后的可用时间缓冲 |
| `cache.directory` | `.cache/elliottwaver` | 快照、摘要历史、结算记录和默认模型注册表的根目录 |
| `output.directory` | `reports` | 真实分析默认报告根目录 |
| `output.formats` | `[html, md]` | 默认报告格式；JSON 始终保存 |

配置字段必须符合样例结构，未知字段会报错。`search.max_subwave_depth` 允许 `0/1/2`；`1` 对已确认父腿做一层子模板规则认证，`2` 再向下认证一层。`--long-term` 会把它设为 1，显式 `--subwave-depth 0` 可覆盖。`demo` 有独立的默认输出目录和格式，需要通过其 `--output-dir`、`--format` 修改。

已暴露为命令参数的设置，其优先级为：显式命令参数 > `ELLIOTTWAVER_` 环境变量 > YAML 配置 > 内置默认值。例如只对一次调用改变候选数：

```bash
ELLIOTTWAVER_ANALYSIS__TOP_K=5 .venv/bin/elliottwaver analyze 600519
```

需要自己的脚本读取结果时，使用 `--json`，诊断和错误会走 stderr：

```bash
mkdir -p reports
.venv/bin/elliottwaver analyze 600519 --format json --json > reports/600519-result.json
```

批量收盘摘要使用 [`watchlist`](#47-自选批量)。如果需要为每只标的生成单周期图表，可逐只调用 `analyze`。例如依次分析 3 只股票，失败时输出股票代码并继续：

```bash
for symbol in 600519 000001 300750; do
  if ! .venv/bin/elliottwaver analyze "$symbol" --timeframe 1d; then
    printf '分析未成功：%s\n' "$symbol" >&2
  fi
done
```

## 11. 常用参数速查

以下为 `analyze` 的参数；其他命令支持的参数以各自 `--help` 为准。

| 参数 | 用途 |
| --- | --- |
| `--timeframe 1h` | 主分析周期；默认日线，离线时默认快照周期 |
| `--top-k 5` | 最多展示多少个达标候选 |
| `--as-of ...` | 指定可用信息截止时刻 |
| `--start / --end` | 锚点搜索下界 / 纳入行情的交易日期上界 |
| `--anchor ...` | 指定起浪日期 |
| `--feed sip` | 美股 feed；A 股不接受该参数 |
| `--refresh` | 跳过缓存复用，从行情源重新获取 |
| `--snapshot ID --offline` | 使用已有快照，不联网 |
| `--allow-stale` | 显式接受快照覆盖不足，保留陈旧标记 |
| `--allow-gaps` | 长历史个股停牌/未知缺口继续分析，输出 `ALLOWED_GAPS` |
| `--long-term` | 20 年窗口、周线默认、Top-8、首尾锚点、大级别搜索、深度 1 子浪认证 |
| `--large-degree` | 只放宽桥接/beam/扩展预算，不改变数据窗口 |
| `--subwave-depth 0/1/2` | 子浪规则认证深度；0 关闭，1 认证一层，2 再向下认证一层 |
| `--output-dir PATH` | 报告根目录 |
| `--format html,png,md` | 附加产物格式，JSON 和 manifest 始终保存 |
| `--renderer plotly` | `plotly` 为默认交互图；`svg` 为另一渲染器，可直接导出 PNG |
| `--json` | 将完整结果输出至 stdout |
| `--config PATH` | 读取 YAML 配置 |
| `--open` | `analyze` 尝试打开 `chart.html`，`brief` 尝试打开 `index.html` |

```bash
.venv/bin/elliottwaver --help
.venv/bin/elliottwaver analyze --help
.venv/bin/elliottwaver brief --help
.venv/bin/elliottwaver brief --help-all
.venv/bin/elliottwaver init --help
.venv/bin/elliottwaver intraday --help
.venv/bin/elliottwaver history --help
.venv/bin/elliottwaver watchlist --help
.venv/bin/elliottwaver settle --help
.venv/bin/elliottwaver support-matrix --help
.venv/bin/elliottwaver demo --help
.venv/bin/elliottwaver data fetch --help
.venv/bin/elliottwaver data inspect --help
.venv/bin/elliottwaver replay --help
```

## 12. 常见问题

| 现象 | 检查方式 |
| --- | --- |
| `elliottwaver: command not found` | 使用 `.venv/bin/elliottwaver`，或先 `source .venv/bin/activate` |
| 缺少 Python 模块 | 检查使用的是项目虚拟环境，运行 `doctor`；按安装步骤补齐依赖 |
| 网络解析失败、超时、`SOURCE_UNAVAILABLE` | 在运行该命令的终端检查网络和代理；离线演示及已有快照分析不需要网络 |
| Alpaca 401/403 或权限错误 | 检查密钥、paper/live 端点以及显式选择的 feed 权限；`doctor` 不验证在线权限 |
| `UNCLEAR` 或候选表为空 | 当前没有足够清晰的合法候选；可以对比其他周期及更多历史，不需要把它当作程序崩溃 |
| `At least 60 completed bars` | 已完成数据少于 60 根；换用有足够历史的周期或快照 |
| `UNKNOWN_SESSION_GAPS` | 分析范围存在未知缺口；检查停牌/源数据，程序不会自动补造价格 |
| `ANCHOR_FALLBACK` | 没有找到合格背景周期锚点，改用明确标记的回退窗口；不代表下载失败 |
| `EXPLICIT_ANCHOR_UNMATCHED` | 人工指定日期没有匹配合法当前计数；检查日期，或去掉 `--anchor` 使用自动锚点 |
| `STALE_DATA` | 检查请求时间与快照覆盖；更新数据或显式使用旧快照 |
| `INDEX_INTRADAY_UNSUPPORTED` | 指数目前只支持 `1d` / `1w`；分钟线尚未启用，改用日线或周线 |
| `CALENDAR_CLIPPED` | 请求起点早于 XSHG 日历 1991-01-02；更早的原始数据被裁剪 |
| `DATA_START_CLIPPED` | 请求的 `--start` 早于实际第一根 K 线；检查数据源覆盖 |
| `ANALYSIS_WINDOW_TRUNCATED` | 数据根数超过 `max_analysis_bars`，锚点只用最近 N 根；提高该值或改用周线 |
| `ALLOWED_GAPS` | 存在未知缺口，已按 `--allow-gaps` 继续分析。经典规则不会把跨缺栏的未证影线边界标为通过 |
| `MIXED_DEGREE_SCENARIOS` | 同时展示了不同浪级的候选；先在同一浪级内比较 |
| `PARENT_CONTEXT_PROVISIONAL` | 当前只看到时间包含关系，端点仍在形成，或缺少父模板的内部规则。具体原因见候选说明。 |
| 子浪状态 `UNVERIFIED` | 部分父腿子模板未通过，或父级最后一条腿仍在进行中；查看 `subwave_evidence` |
| 子浪状态 `UNAVAILABLE` | 缺少适用的内部规则或足够的更细尺度确认拐点。 |
| 输入 `000688` 被当成深市个股或身份失败 | 上证指数要写 `000688.SH` 或 `sh000688`；`000001` / `000001.SZ` 默认是平安银行 |
| `SH880xxx sector indices are not supported` | 同花顺行业指数当前未接入；请使用 `SH000*`、`SZ399*`、`BJ899*` 官方指数代码 |
| 快照不存在 | 检查完整 ID、当前工作目录，以及是否使用相同 `cache.directory` |
| 快照周期不匹配 | 使用快照原周期，或从日线派生周线。小时线需单独获取，`brief` 读取分钟快照时须显式指定对应周期 |
| 批量报告没有图表 | `watchlist` 的入口页链接到 JSON。运行 `brief SYMBOL --charts` 生成网页摘要和图表 |
| 概率显示 `UNCALIBRATED` | 当前分析未使用适用的已批准模型，可以继续看浪型、权重和确认/失效条件 |
| 结算显示 `RIGHT_CENSORED` | 事件所需的后续交易会话尚未被快照覆盖。到期后用对应标的的新快照重新结算 |
| 1 分钟线每天少两个时隙 | 新浪现代沪深股票 profile 对 14:57、14:58 起始的无成交集合竞价时隙有明确处理；其余未知缺口仍会阻断分析 |
| PNG 导出失败 | 使用 `--renderer svg --format html,png,md`，或安装并配置 Plotly/Kaleido 的完整运行条件 |
| HTML 没有自动打开 | `demo` 不支持 `--open`；无桌面环境时手动下载并打开 HTML |

常用退出码：`0` 表示命令正常结束，`2` 表示输入或配置错误，`3` 表示数据不足/陈旧，`4` 表示来源或权限失败，`6` 表示报告导出失败。`UNCLEAR`、`SEARCH_LIMITED` 可以正常结束，因此自动化脚本还应读取 JSON 的 `status`，不能只看退出码。

当前交付范围和真实数据证据见[实现与验收状态](IMPLEMENTATION_STATUS.md)；算法与后续开发设计见[详细实现方案](IMPLEMENTATION_PLAN.md)。
