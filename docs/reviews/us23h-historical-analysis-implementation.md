# 美股全时段历史分析改进实施记录

开发基线为 `v1.1.2`。实施范围、逐批签收条件和 H1–H5 来源见[实施方案](../US_EQUITY_23H_HISTORICAL_ANALYSIS_PLAN.md)。

## A　历史清单、固定输入与离线复跑

市场资料上限固定在 2026-12-08 09:22:17 UTC。16 个行情格和 10 份相关历史原件已复制到独立证据目录，原始资料只读。清单冻结精确截止、源与复权、档案清单校验值，带原始实收的检查单列证据截止。

从一个代码入口的离线 `brief` 对 SPY 夜盘连续片段成功生成可读简报。原件有 127 格，72 根价格栏与 55 个已证无价格，信号原栏为 `e189c2cf3e183b6ac3084ba3`，状态 `OK`。较大的原档仍有 49 个未知分钟，首次回放返回 `INSUFFICIENT_DATA`。历史输入和首次结果在本地 `reports/audit-evidence/us23h-history/`，Git 保留本文件和生成入口。

`scripts.evaluate_us23h_history` 已接入隔离清单、档案校验、逐格收据和结果摘要。常规盘供应商快照从请求起点保存的覆盖期外格子已与覆盖期内缺栏分开。SPX 实际覆盖期内有 6 个缺栏，SPY 全时段 15 分钟样本在 25 个时槽中有 8 个有价。盘前一根栏跨过双路实收截止的复验，有价数恰增 1，待收数恰减 1。

从 H2 五根原始日栏复算 SPY 周栏，开／高／低／收／量为 `741.95 / 763.04 / 741.025 / 754.37 / 206674566`，与原周快照一致。H3 的常规末 600 根 15 分钟栏横跨 24 个交易日，首栏开于 2026-11-02 17:30 UTC，末栏止于 2026-12-04 21:00 UTC。与 1.1.2 安装包归档相比，H1 连续夜盘段的信号栏、价格、全部主备卡片与展望一致。

通过 16 项定向离线回归。当前执行环境的用户 systemd 无法访问，回放和回归改为串行、有超时的单进程地址空间限制，未改主机交换区。

```bash
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 100s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q -m 'not network' tests/test_us23h_history.py tests/test_us_equity_23h_workflow.py tests/test_us_equity_23h_evidence.py
```

最终读回 16／16 个历史格和 10／10 份佐证记录，检查点复跑产生相同摘要字节，两个独立运行的决策字段一致。该次枚举及分析约 84 秒，峰值 RSS 约 503 MiB。清单 SHA-256 为 `9c13043796bfce1d9ec78a8e39e1aff7e70514b5d3b30d164228852dde5a9215`，`a-verified/summary.json` SHA-256 为 `3afe59416c918d7f7889480d0c43ee80e90feaeab9119559eecc2e09af1bdebc`。证据以该目录的源码和输入指纹为准。

<a id="source-clocks"></a>

## B　来源时钟与覆盖

历史简报、显式日期截止、市场背景与核销现在读取全时段和原生指数快照所记的名义延迟，覆盖 0 分钟、15 分钟和未登记时钟的旧快照。该改动通过 43 项定向离线回归，覆盖全时段工作流、历史清单、实收证据、VIX 和分时段背景。

来源档位共用版本化的 SIP 时钟。低于 15 分钟只在同标的、同账户、当前候选程序、实际 feed 及配置与核验凭证相符时启用。没有适用凭证的显式取数保持原延迟档位。快照记录档位及名义延迟，原始／复权计算与实收时刻仍各自保留。本轮低延迟分支仅作离线回归，无真实低延迟回执。

`data import-us-history` 通过只读快照目录、带校验值的结构化价档或覆盖档导入。每个文件分别核对资产、来源、时段、复权、两道截止、日历区间和内容摘要。导入可按同一可核价格代合并覆盖并去除重复，互相矛盾的重叠价格须另行冻结版本或在实收时钟上登记替换。发布的是独立的冻结分析快照，不写账户资格。简报显示当前周期覆盖，`data inspect` 可展开较粗周期的子栏证据。

在本机 `reports/audit-evidence/us23h-history/b-import/` 通过正常命令导入五份真实历史。SPY 原档仍为 421 格，258 根有价、114 格已证无合格价、49 格未知。SPY 连续片段维持 127 格、72 根有价、55 格已证无合格价，同一文件重复导入得到相同 ID，常规离线简报出现原信号栏。双路实收之后恰好多一根 SPY 盘前原始栏。BRK.B 的三笔排除成交只留下覆盖凭证。JSON、Markdown、HTML 已读回核对。

从 SPY 连续片段的副本去掉一个真实无合格价凭证，覆盖恰少一个有证无价格、多一个未知格，价格栏 ID 完全一致。VIX 的原生历史另读回 3,871 根原栏及五个发布边界点，边界点保留自己的身份。对照产物是 `proof-deletion-check.json` 和 `vix-boundary-check.json`。

历史导入、账户资格、全时段工作流及交易日历的 37 项定向回归通过，峰值 RSS 约 208 MiB。加入 VIX 和全时段市场背景后，相关模块共 63 项通过，约 61 秒。两轮有重叠，分母不相加。包括旧 forward 验收和回补模块的更大组合在 155 秒时中止，未记为通过。后续按模块单独核对。

已接入独立的历史场所／发布日历。已知旧档必须提供原场所、制度、交易日标签及有时区的窗口，维护期不入分母。档案不会取得现行账户资格，也不自动继承常规盘或现行全时段的预案、校准或历史。固定档案未找到原认证旧 ATS 价档，真实场所效果未验证。离线合约反例覆盖 180 个场所分钟、12 根原窗口聚合栏、跨午夜归日、已证无价、正式简报读回、档案历史隔离及禁止跨系列核销。这一轮相关 20 项测试通过。

```bash
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 110s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q --tb=short -m 'not network' tests/test_us23h_history.py tests/test_us_equity_23h_workflow.py tests/test_us_equity_23h_evidence.py tests/test_us_native_vix.py tests/test_us_23h_market_context.py
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 95s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q --tb=short -m 'not network' tests/test_us23h_history.py tests/test_us_equity_23h_workflow.py tests/test_us23h_access.py tests/test_us_equity_23h_calendar.py tests/test_us_native_vix.py tests/test_us_23h_market_context.py
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 105s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q tests/test_us23h_history.py tests/test_us_native_vix.py tests/test_us_equity_23h_workflow.py tests/test_report_index.py
```

## C　等纽约交易日搜索窗口

用同一引擎、评分、候选预算和展示深度独立计算每对的四行，并记录价格首尾、真正用到的锚点、分析前缀、每个交易日的预期／已有／未知／未到供应。等日数行启用 `us-trading-dates-v1`，不再让 252 栏备用锚点缩短日期窗。若设了更小的分析上限仍使用其限制。定向的日历算术、提前收盘／节日和复权反例与历史导入回归共 7 项通过。

| H3 真实对照 | 适用的完整日期 | 结果 |
| --- | --- | --- |
| SPY 常规对全时段 | 0／22 | 常规固定 600 根涉及 24 日，2026-11-02 17:30 UTC 开始，2026-12-04 21:00 UTC 结束。等日期有 560 根，纳入未开盘的 12 月 7 日和提前收市，共计划 586 槽。全时段当前的 92 槽中，25 槽已到供应，8 有价、17 未知，另 67 槽未到。无共同 OHLC 栏，价格基准未证，不能比较两种口径的主备效果。 |
| SPY 常规原档独立算两次 | 22／22 | 两套窗口的同政策信号和前三位结构、方向及原栏见证一致。固定窗为 `OK`，等日数窗为 `SEARCH_LIMITED`，该状态未被“窗口可比”掩盖。 |
| SPY 常规对物理裁去左段的副本 | 11／22 | 等日数原窗为 560 根，截短版为 274 根，实际起点由 11 月 4 日改为 11 月 19 日。识别 `PRICE_WINDOW_MISMATCH`，没有比较排名。 |

用于计数的独立日历断言是每个正常日 26／92 槽，23 个完整正常日 598／2,116 槽。上表的真实窗口有部分交易日，未硬套正常日算术。三组 12 行全部记录，离线秩证据见 `c-verified/summary.json`。封存输入 SHA-256 为 `c5896f973fbb21fdcd171175d926df6306d2245bc5e5624ef6c270a2188d7e64`，结果 SHA-256 为 `51e6c58f7969f497228b986a290bcd20ab7e81270107d60ce8949f34e28843b2`。本机约 52 秒，峰值 RSS 约 338 MiB，不是发布性能门槛。

```bash
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 150s prlimit --as=2464153600 -- .venv/bin/python -m scripts.evaluate_us23h_history --manifest reports/audit-evidence/us23h-history/baseline/window-comparison-manifest.json --output-dir reports/audit-evidence/us23h-history/c-verified --only-comparisons
```

## D　常规背景和全时段首屏

终端、标的目录入口和 Markdown／HTML 共用 `us_equity_desk` 的阅读结构。全时段简报保留本口径主判断和可能缺数的盘中背景，并列常规日周原价和分析。常规收盘、供应商原生日收盘、全时段最后合格成交维持不同身份。来源不足不会把另一侧变成空白。沿用已核可见的归档报告时引用其摘要和路径，不另行发行背景预案。带真实接收的即时判断与只有名义时钟的历史档分别标识。

五份 SPY 历史入口报告均读回。在 H1 中，1 分钟 72 根为 `OK`，信号原栏 `e189c2cf3e183b6ac3084ba3`、原价 727.83。5 分钟背景 25 根不足，15 分钟 8 根不足，60 分钟 1 根不足。H2 较早的常规日线 1,257 根、供应商原价 730.20，周线 260 根、周末价 754.37。H3 主报告只有 8 根 15 分钟价栏，正常入口仍归档两侧，返回行情不足的退出码 3。撤去常规档只会令常规侧不可用。终端、HTML、Markdown 和 JSON 的关键值一致。

把较早决策时间冻结在 2026-12-07 09:02 UTC，物理移去 3 根未来原价／复权栏和 2 份未来无价证明，信号栏、数浪卡片、各周期读数一致。该真实首夜没有在开场前发行的可比同系列报告，显示 `PRIOR_UNAVAILABLE`，不拿常规日线补造一个夜盘归因。期望值和五次入口产物在 `d-verified/`，摘要 SHA-256 为 `f8f0f34a4b8e695388c693f9b7c170158b0c6a8bd06bd0d26c49b0d2180c6af2`，用时约 88 秒，峰值 RSS 约 407 MiB。定向离线 40 项通过。

```bash
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 170s prlimit --as=2464153600 -- .venv/bin/python -m scripts.verify_us23h_equity_desk --manifest reports/audit-evidence/us23h-history/baseline/manifest.json --output-dir reports/audit-evidence/us23h-history/d-verified
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 120s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q --tb=short -m 'not network' tests/test_us_equity_23h_workflow.py tests/test_us_history_windows.py tests/test_report_index.py tests/test_us_23h_market_context.py tests/test_us23h_history.py
```

## E　独立盘中观察和双向预案

美股全时段盘中简报能独立列出本周期已确认拐点、已有条件、目标、选定周期和判断后 5 槽。默认不发行正式独立预案。显式配置 `INDEPENDENT_LONG` 或 `INDEPENDENT_BIDIRECTIONAL` 后，只有同周期结构、推进、失效、可用目标及价格代均可核才发行。旧日线承接保留原默认 15 分钟。新选择冻结 1／5／15／30／60 分钟、配对背景、时效、方法和回踩容差。当前图表周期不合的已有预案不在该图上登记触发。

真实 H1 常规入口输出无日线父预案的 1 分钟观察 `234421d1e056e88a9aedc679`，保留 5 分钟背景不足、原确认栏 `c0aea73605031e3069529530`。用后续 H4 同系列归档正常执行 `settle`。5／5 有价，首槽原栏 `d7bc1e8f6e38f5783d8ca666` 的高点 729.58 超过冻结的阶段边界 728.10，名义可见时刻 09:43 UTC。它是阶段条件观察，不是正式触发。

以同一 H4 真实价档单独冻结两组合约验算条款。向上首次 `收盘 ≥ 729.30` 的原价 729.36，可见于 09:43 UTC。向下首次 `收盘 ≤ 729.20` 的原价 729.0901，可见于 10:05 UTC，原栏 `78fa527a3d1fac477a804c2e`。两个可见时刻各往前 1 微秒均无激活。重复回放各只出现一个首次激活。移走配对背景都不激活。两组合约是功能验算输入，不是历史策略收益，归档于 `e-verified/summary.json`，SHA-256 `b1638a8766aa9968cc6e8b1816de1fb77a7f11c94c8d93a3efb4d2ee5aa6aa58`。H1 核销证据 `e-verified/h1-watch-settlement.json` SHA-256 `198166616ddc041514c5d0da4c43c921f2f6c0395f2a58a2eac36ee632ef704c`。

冻结功能验算条款走通了正式发行、归档读回、隔离历史登记和 `settle`。两个预案分别冻结 5／20 日，均在原栏 `d7bc1e8f6e38f5783d8ca666` 第一次激活，09:43 UTC 可核。重复跑后仍各只有一个首次激活，短线预案的触发日计为第一个交易日。在本机约 6 秒、峰值 RSS 约 187 MiB。`e-issue/summary.json` SHA-256 为 `b42567b23aeb8da9c572dff70607cf86c96821ae1645d8be4a849a83b3c603bf`。本案例使用真实后续行情，但结构准入和条款是冻结的功能验算输入，未计作自然历史信号。

现有预案、原生 VIX、旧报告以及五种周期的缺栏回归共 117 项通过。接入独立观察核销后，历史导入、窗口对照、旧预案和美股工作流的 92 项复验通过，与前一轮有重叠。未获取任何新市场数据。

```bash
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 55s prlimit --as=2464153600 -- .venv/bin/python -m scripts.verify_us23h_equity_plans --manifest reports/audit-evidence/us23h-history/baseline/manifest.json --output-dir reports/audit-evidence/us23h-history/e-verified
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 133s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q --tb=short -m 'not network' tests/test_us_scoped_theory.py tests/test_index_plans.py tests/test_us_23h_market_context.py tests/test_us_equity_23h_workflow.py tests/test_us_native_vix.py tests/test_report_index.py
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 115s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q --tb=short -m 'not network' tests/test_us_equity_23h_workflow.py tests/test_us_history_windows.py tests/test_us23h_history.py tests/test_index_plans.py
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 100s prlimit --as=2464153600 -- .venv/bin/python -m scripts.verify_us23h_independent_issue --manifest reports/audit-evidence/us23h-history/baseline/manifest.json --output-dir reports/audit-evidence/us23h-history/e-issue
```

## F　原生指数和夜间工具分开记录

五个登记的原生指数和参考工具共用同一组报告组件，分列价格单位、最新证据、快照、已证时段及方向。原生条件只看自己的价格口径。发布窗口没有核实、目前窗口外、在窗但缺证，以及只有收盘价的记录均保持不同状态。编制方登记不代表供应商已提供全部原生点位。QMI 和 QIV 作为不同系列预留独立的档案路径。已登记的发布档须附日期化日历证据，只有绑定了合格收盘规则且完整闭合的日栏能供对应的新预案及核销。未发现可供真实验收的 QMI／QIV 或其他新增原生延长时段价格档，已核的是登记、拆分、拒绝错误主体和读档行为。

| H3 · 截止 2026-12-07 08:36:01 UTC | 自身价格 | 可见的原行情见证 |
| --- | --- | --- |
| SPX | 7,297.06982421875 点 | 12 月 4 日 21:00 UTC，`c73c896c64e9347e59d99e02` |
| SPY | 727.62 美元 | 12 月 7 日 08:15 UTC，`78a23f39c323d8c883980f67`，只有 8 栏，未作方向判断 |
| VIX | 22.239999771118164 点 | 12 月 7 日 08:16 UTC，`cd93a55005aca37a2b6a1294` |

正常 `brief` 写出三份简报，`history --json` 读回配对原栏。向 SPX 核销传 SPY 快照，明确拒绝 `SETTLEMENT_SOURCE_MISMATCH`。额外用 H5 的 SHA 绑定 Yahoo 原响应复算，15 分钟／日／周为 260／5／1 栏，保留 6 个独立边界点。12 月 4 日 20:00 UTC 为在窗有价，22:00 UTC 为已核窗口外。H3 配对结果 `f-paired/summary.json` SHA-256 为 `38a6dc8ac0ecebf1a8dc95a809c166fdcec2983da29927396a628c77a22c705c`。首次以较高预算试跑超时，留下 `f-verified/`，未记为通过。独立的最终配对用 7,000 搜索展开上限，约 72 秒，峰值 RSS 约 406 MiB。

```bash
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 150s prlimit --as=2464153600 -- .venv/bin/python -m scripts.verify_us23h_index_desk --manifest reports/audit-evidence/us23h-history/baseline/manifest.json --output-dir reports/audit-evidence/us23h-history/f-paired
```

## G　历史效果及集成验收

`baseline/effect-study-manifest.json` 继续指向 A 批原件，另行冻结三个配对格、四个结果格及研究配置。检查 16／16 行情格和 10／10 原件。三组配对包含 1 个真实跨口径格、2 个同系列诊断。真实格没有共同的完整价格窗及可核价格基准，且缺同一 SPY 常规收盘标签，方向有效比较为 0／1。四个结果格有三个读回当时简报，1 个夜盘开场前的格子没有可用分析输入。H1 的 1 分钟判断回放为 `OK`，5 根后续栏证实先越阶段条件。未产生自然合格独立预案或夜盘突破，不能计算夜盘确认率。盘口只有 SPY、BRK.B 两份旧 403 回执，合格报价 0／2，不能得出成交或价差结论。

用 H2 常规原档单独核算法，不和夜盘效果混算。10 月 14 日信号收盘 769.60，逐栏复算 `ATR(14)=6.417555737654615`。第 5 个交易日 10 月 21 日收 773.09，在一倍 ATR 内，标签 `RANGE`。第 20 个交易日 11 月 11 日收 759.81，在下界外，标签 `DOWN`。以 11 月 18 日开盘前另起一格，档案到封存时只覆盖窗口内 1 日，5／20 日分别应到 11 月 24 日、12 月 16 日，均为 `RIGHT_CENSORED`。监督标签与正式预案命中率使用不同分母。

`g-verified/` 保存结果、逐格收据、支持矩阵、原始栏独立复算及整组测试日志。首次研究约 52 秒，峰值 RSS 约 320 MiB。复跑产生相同摘要字节，矩阵明确显示 `HISTORICAL_NOT_APPROVAL`，不改变账户资格或阶段概率审批。`summary.json` SHA-256 为 `f87684fd52d06b2e0ae0e0027b0e40431a723d0a57372ffe470ee6f70acb1adc`，`independent-oracles.json` 为 `eead79e6a698e2d3711fcf5d107235f83fc8718ae96de0ae4da08b7fb6202b69`。

```bash
run_root=reports/audit-evidence/us23h-history
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 240s prlimit --as=2464153600 -- .venv/bin/python -m scripts.evaluate_us23h_history --manifest "$run_root/baseline/effect-study-manifest.json" --output-dir "$run_root/g-verified"
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 25s prlimit --as=1100000000 -- .venv/bin/python -m scripts.verify_us23h_history_oracles --manifest "$run_root/baseline/effect-study-manifest.json" --historical-effects "$run_root/g-verified/historical-effects.json" --output "$run_root/g-verified/independent-oracles.json"
.venv/bin/elliottwaver support-matrix --us23h-historical-result "$run_root/g-verified/historical-effects.json" --json
```

### 回归及放行边界

主集成回归 210 项通过，用时约 75 秒，峰值 RSS 约 309 MiB。该回归覆盖会话日历、稀疏证据、主动及历史预案、夜间参考、分阶段概率、报告、历史和核销。单代码入口、验收台账、回补和影子报价补测 54 项通过，约 71 秒，峰值 RSS 约 322 MiB。扣除重跑的 4 个效果用例，两组共 260 个不同用例。Ruff 检查、格式和 `git diff --check` 均通过。未运行完整离线套件，不把旧版本全套通过数计入本轮。所有验收市场输入都已在 Goal 启动前留存。没有启动前向采集、调度或 Modal，没有改仓库版本，也没有提交、推送或发布。

另外用正常 `brief` 入口和独立缓存验证三份已保存的行情。常规 SPY、原生 VIX 均按小样本固定预算出报告并显示 `SEARCH_LIMITED`，沪深指数 `000688.SH` 为 `OK`。三份都读回正确的原快照身份。读回五份旧简报及其原有文件摘要，`v1.1.2` 安装包的 SPY 冻结简报仍通过新 schema。旧 SPX 迁移预案按原档正常 `settle`，结果仍为 `TARGET_REACHED`。证据 `g-verified/compatibility/summary.json` 的 SHA-256 为 `0cbdea591e16f38228edbafeba277729466f14a5eef9598451ca20e4a46db5b2`。复跑脚本和配置与结果同目录，原档未被改写。

```bash
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 250s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q --tb=short -m 'not network' tests/test_us23h_history.py tests/test_us_history_windows.py tests/test_us_history_effects.py tests/test_us_equity_23h_calendar.py tests/test_us_equity_23h_evidence.py tests/test_us_equity_23h_workflow.py tests/test_us23h_access.py tests/test_us_native_vix.py tests/test_us_index_reference.py tests/test_us_scoped_theory.py tests/test_us_scoped_forecasts.py tests/test_us_23h_market_context.py tests/test_index_plans.py tests/test_settlement.py tests/test_report_index.py tests/test_history.py
env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 timeout -k 5s 150s prlimit --as=2464153600 -- .venv/bin/python -m pytest -q --tb=short -m 'not network' tests/test_cli.py tests/test_us23h_acceptance.py tests/test_us_equity_23h_backfill.py tests/test_us_shadow_receipts.py tests/test_us_history_effects.py
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
git diff --check
```

## 独立审查后的修复

| 优先级 | 修复及复验边界 |
| --- | --- |
| P1 | 自行发行的实时独立预案按核销截止检查可读性，继承预案仍须在当时的判断截止前可读。 |
| P1 | 已采用修订的历史档案记录最早可安全读取的实收时刻。早于该时刻的简报、聚合及条件窗口须从原件重建。 |
| P1 | `us23h capture` 支持首次实时 SIP 资格取证。核对封存窗口、账户、标的和候选版本，保存原始快照供 `qualify` 对账。 |
| P2 | 两个已知交易日之间的未核实场次计入盘中证据缺口。等窗对照要求两侧在比较日收齐所有已到供应的槽。 |
| P2 | 常规与全时段的方向评分按快照时段归属，交换左右输入仍得到相同的计数。 |
| P2 | 首屏选择较新的可见常规证据。采用的参考源和派生输入在报告发行前保存。 |
| P2 | 原生指数历史简报分别保存市场截止和另行登记的实收截止。 |
| P2 | 粗周期须有覆盖全栏的停牌证据才标为停牌。观察条件各自判断缺口，夜盘首触的可见时间包含此前所需栏的全部实收时间。 |

复验结果保存在 `reports/audit-evidence/us23h-history/review-repair/`。五份 SPY 简报读回时均加载了首屏引用的原件和派生快照，逐行核对周期、标的和信号原栏。物理移除 3 根未来价栏与 2 份无价证明后，早截止简报的市场结论一致。`desk/summary.json` SHA-256 为 `4c740fedbe000e7a7acb32013c161b73785febcaca46bbf7000ed28933e7fc61`。

同一批冻结历史的三组等窗对照中，常规原档自比可比，常规对全时段及截短常规档均报告已到供应的时槽证据不齐。SPY 常规 5／20 日标签及 VIX 原生聚合均与原栏独立复算一致。`effects/summary.json` SHA-256 为 `591ea8cef3ceb37cdf16fa7bdb418b199c0cb9e3a1b8d1dc37a495b47011a286`。本次效果样本没有已采用修订的行情。修订资料的早期结果窗口另外由带修订时钟的离线回归核对。实时 SIP 首次资格使用模拟供应商验证 CLI、账户绑定、登记和发行隔离。

最终定向回归为 27 项通过。冻结功能条款用真实后续原栏再次走通正式发行、历史和两档核销，复跑结果相同，见 `issue/summary.json`，SHA-256 为 `f05777833974a555781c575781df4b0af636e0a39f75cdb0ac4526eef8a4724d`。Ruff、格式及差异检查通过。较大的回归组合达到 300 秒时限后中止，保留运行日志。回放、测试均串行执行。
