# 03 · 条件价、目标区、单指数预案与盘中跟踪

已完成本批 10 个主审文件。保留结果目标、正式观察事件、可执行预案与概率登记四种不同口径。发现均可复现，影响级别与实证边界分别说明。

## B03-01 · 已退出阶段的目标在同一份报告中仍像可用目标（P2，已复现）

同一场景的基础算法仍产出目标区与路径，但[正式观察窗](../../../src/elliottwaver/outlook.py#L199)认为发行时停止条件已经触发，不再给目标。这两种结果由[分析服务](../../../src/elliottwaver/service.py#L745)分别挂在场景和投影上。[简报卡片](../../../src/elliottwaver/brief.py#L202)复制基础目标，[SVG 图](../../../src/elliottwaver/visualization/chart_builder.py#L402)不区分是否已经退出阶段，继续画绿色目标区和虚线路径。

走真实 `build_brief` 入口的 SPX 合成冻结带。备选完成楔形的六点为 100、120、110、147、140、147。发行栏收于 148，已经触发大于 147 的阶段退出。正式卡文本称需重新数浪，两个观察事件都为 `UNDEFINED/STOP_ALREADY_HIT`，没有目标。简报 JSON 的同一数法卡却带 5 个目标区，全部标记 `conditional=False`，分析图仍绘出通向 129.046 的未来路径。对照同一报告的有效向上主选，正式目标保留 `ACTIVE/DEFINED`。没有证明因此发行了指数预案或发生了错误核销。

**修复验收。** 当前可观察的区间、详细分析和图表应共享已退出/待推进/可观察状态。若为审读保留基础几何，JSON 中须与可观察目标不同字段或明示状态，图上须标明只作历史参考。加同份归档 JSON、文字和图的跨输出断言，覆盖等于严格退出边界、不等式刚越界和仍有效的目标，以及日周/盘中切换和旧归档读回。有效主选不能受影响。

### 复现

使用基线定向测试中的已登记合成输入，消费实际分析、简报和渲染函数。将 Python 写到临时目录，仓库根目录执行如下命令。单次 2.72 秒，进程峰值 RSS 205,964 KiB。

```bash
env PYTHONPATH=tests PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  MKL_NUM_THREADS=1 MPLCONFIGDIR=/tmp/elliottwaver-audit-ba9d0ae/mpl MALLOC_ARENA_MAX=2 \
  timeout -k 3s 25s /usr/bin/time -v prlimit --as=1610612736:1610612736 -- \
  .venv/bin/python /tmp/elliottwaver-audit-ba9d0ae/b03/typed-target.py
```

```python
from test_outlook_condition_audit import issued_path

from elliottwaver.visualization.brief_text import summary_cards
from elliottwaver.visualization.chart_builder import svg_chart

_, _, run, _, _ = issued_path.__wrapped__()
brief = run.brief
case = brief.outlook.cases[2]
card = next(c for c in brief.cards if c.scenario_id == case.scenario_id)
index, scenario = next(
    (i, s) for i, s in enumerate(run.result.scenarios) if s.scenario_id == case.scenario_id
)
assert (scenario.pattern_type, scenario.stage) == ("DIAGONAL", "COMPLETE")
assert [w.pivot.price for w in scenario.completed_waves] == [100, 120, 110, 147, 140, 147]
assert run.prepared.bars[-1].close == 148
assert [(c.role, c.condition.op, c.condition.price) for c in case.conditions] == [
    ("STAGE_EXIT", ">", 147)
]
assert case.target_mode == "NONE" and case.target is None
assert all(e.state == "UNDEFINED" and e.reason == "STOP_ALREADY_HIT" for e in case.events)
assert scenario.target_zones == card.target_zones and len(scenario.target_zones) == 5
assert all(not zone.conditional for zone in scenario.target_zones)
assert scenario.projected_path[0].target_price == 129.046
svg = svg_chart(run.result, run.prepared, index).decode()
assert "fill: #6ec59c" in svg and "stroke: #379e78" in svg
print("bar close", 148, "exit > 147", "case", case.target_mode, case.events[-1].reason)
print("brief card/analysis zones", len(card.target_zones),
      "all conditional=False; chart path begins with", scenario.projected_path[0].target_price)
print("typed card text", summary_cards(brief)[2][1][0])
print("active-upside control", brief.outlook.cases[0].target_mode,
      brief.outlook.cases[0].events[-1].state)
```

```text
bar close 148 exit > 147 case NONE STOP_ALREADY_HIT
brief card/analysis zones 5 all conditional=False; chart path begins with 129.046
typed card text 发行时已触发停止条件，需重新数浪
active-upside control ACTIVE DEFINED
```

## B03-02 · 日线激活窗口的最后一场按原生名义时钟无法触发（P1，已复现）

[发行预案](../../../src/elliottwaver/index_guidance.py#L368)把最后激活会话的交易所收盘冻结为 [`activation_deadline`](../../../src/elliottwaver/index_guidance.py#L430)。[状态机](../../../src/elliottwaver/index_guidance.py#L707)另要求完整证据可用时刻不晚于该截止。两者在日线源上可以互斥。美股原生日栏按 [`bar_window`](../../../src/elliottwaver/data/calendar.py#L99) 次日当地零点结束再缓冲，A 股收盘后也有缓冲。

固定第一天收盘 98、最后一天收盘 101，触发线大于 100，追价和失效都未触及。按真实美股数据构造的时钟，观察窗口收于 21:00Z，数据在次日 05:20Z 名义可用且即时收到。LIVE 与冻结回放都到期，结算同样为到期。只把输入日线时钟改成市场准点收盘，立即触发。另从第 07 批锁定的真实源各抽末 40 个会话，只核对时间：新浪科创 50 全部晚 20 分钟，Yahoo SPX 全部晚 500 分钟。真实快照不用于声称这些行情曾导致实际漏触发。若 `activation_sessions=1`，对这两种名义时钟没有任何合格的日线激活会话。

**修复验收。** 区分最后一场的市场收盘、该源可取到该栏的最早时刻，以及明确冻结的实收截止，保留日线、盘中各自的全时段规则。若产品真要求交易所收盘前可见，应在发行时去掉无法达成的日线会话并明确实际窗口。若仍称最后一场日线可激活，应让按配置正常到栏的最后一场可以触发，实际超过冻结接收截止仍拒绝。覆盖中美正常日和提前收盘、缓冲非零、实收恰等于或晚于截止，以及旧版已发行预案不按新政策回写。

## B03-03 · 只有两小时的日栏被接受为完整会话收盘（P2，已复现到结算）

[`plan_bar_pairs`](../../../src/elliottwaver/index_guidance.py#L628) 以会话日期配对，[观察入口](../../../src/elliottwaver/index_guidance.py#L694)只用冻结会话的收盘检查何时开始扫描，不验证来源栏确实覆盖该会话。用含对齐原始和分析栏的合法日线 Pydantic 输入，将合格会话的日栏截成开盘后两小时，仍可在收盘后把 101 读成收盘价。16:30Z 请求不触发，21:00Z 请求把触发和可见时点都记为 16:30Z。正常 `settle_index_track` 收录了这根两小时栏的原始 ID。没有证明常用供应商自然输出这种栏。

**修复验收。** 把来源日栏允许的开始、结束、常规交易覆盖和可用时钟与冻结会话同时核对，不直接要求 Yahoo 的日栏等于 RTH 起止。两小时、错会话、错边界或不明来源不得发出触发。覆盖原生美国全天日栏与中国实际会话、半日、周末和带缓冲日线，观察和结算必须给出一致结果。

## B03-04 · LIVE 初次发行把下一价格的可见性提前到名义可用时刻（P2，已复现）

[`build_index_guidance`](../../../src/elliottwaver/index_guidance.py#L454) 初次发行用分析栏 `usable_at` 选取下一个价格并传给 [`next_index_price`](../../../src/elliottwaver/index_guidance.py#L147)，未传播原始与分析栏的最晚接收时刻。仅把已合格的下一栏的原始侧推迟五分钟，确认拐点和发行截止都不变，最终价格本身仍允许发行。带 LIVE 证据截止的预案却继续记 21:00Z、确认到价格耗时 86,400 秒。原始栏实际 21:05Z 才到，正确耗时应为 86,700 秒。缺陷在延迟统计和证据字段，不是逆向改变已触发状态，也未证明先前报告看到了未到栏。

**修复验收。** 首次发行和延续观察用同一个经过准备的、原始和分析两侧时钟的前缀。先前价格仍可按市场先后选，但它最早可见时刻不得早于对应证据。覆盖时钟相等、原始或分析迟到、在确认时一起到齐以及超过决策接收截止。冻结回放依旧采用名义时点，旧纪录按发行版本保存。

以上三项的[完整命令、断言和输出](03-daily-clock-reproduction.md)。

## B03-05 · 盘中证据原始栏没有越线，但仍发出收盘触发（P2，已复现到跟踪结果）

[`verify_price_basis`](../../../src/elliottwaver/index_intraday.py#L115) 对同源无复权只核身份和类型。[`_check_track`](../../../src/elliottwaver/index_intraday.py#L278) 用分析栏的高/低/收判断和报价格，却把原始栏 ID 作为触发证据；同时间成对 OHLC 没有数值核对。将一根原始栏的最高改为 99.5、分析栏仍收于 102，完整的合成无复权快照经正常模型和 `prepare_bundle` 仍可返回 `CLOSE/TRIGGERED 102`，引用的原始证据甚至没有达到 100 的线。两侧都实收 102 的对照触发，两侧都不到线的对照等待。没演示某个真实供应商自然发出不一致对，也没有写入提醒。

**修复验收。** 同源无复权情形核对两侧完整原始 OHLC；同一数据本应相等时拒绝差异，不能只比收盘而放过触价、失效或回踩。允许的独立价制应留可审计转换绑定。覆盖仅分析穿越、仅原始穿越、都达到、同根歧义和跨源已登记容差。

## B03-06 · LIVE 可选参照指数的数值未按接收截止过滤（P2，已复现到市场背景）

[背景收盘过滤](../../../src/elliottwaver/index_context.py#L29)只传名义时钟，[参照构造](../../../src/elliottwaver/index_context.py#L122)用两腿名义的 `usable_at` 作为最新可用时间。合成 NDX 参照的末根分析栏名义 20:00Z，LIVE 证据截止 20:02Z。把原始侧实际接收从 20:00 改到 20:05，参照仍为 `AVAILABLE`、价差 0、最新可用报 20:00。该结果是可选背景项，不是主选、预案或实盘交易动作。

**修复验收。** 明确选择可复核的 LIVE 接收截止或单独披露后取背景及其时点。LIVE 20:02 版本不应使用 20:05 的原始栏；没有同日可见栏时应标参照落后。两侧均到齐的控制、晚到新报告、真实历史冻结的名义对照与旧报告原件均需保留。

## B03-07 · 候选模型通过运营载入，却让正常简报整体失败（P2，已复现）

[`_finite`](../../../src/elliottwaver/forecast.py#L47) 用 `float` 检查但不归一化文件值，[推断](../../../src/elliottwaver/forecast.py#L1036)直接将 JSON 值转为数组。用相同的已知合格模型夹具，数值版经注册并读出三类各 1/3。只把 `mean` 项的数字写成等值字符串并更新内容摘要，运营加载、注册和历史时间查询均通过。实际 AAPL 冻结简报的推断随后抛 `UFuncTypeError`。使用隔离注册表，不证明已发行模型或现实概率数据有错。

**修复验收。** 落库前对推断字段作严格 JSON 数值类型判定或统一转换并与摘要明确绑定，不能把能转成数的字符串当作已可执行。覆盖参数向量、矩阵、温度以及非有限项。模型失效的日线和盘中要降级到无概率，仍能出具基础数浪，且受控回退应保留原因。

上述三项的[完整命令、断言和输出](03-context-reproduction.md)。

## 覆盖与未验证范围

- **条件与目标。** `outlook.py`、`schemas/outlook.py`，另交叉检查 `engine/{projector,target_confluence,triangle_thrust}.py` 及场景/简报接线。核对时隙、晚发行、状态对应、推进/退出角色与触价。一份真实构建的合成简报确认 B03-01；尚未覆盖全部渲染入口或同类目标期外事件的研究字段。
- **预案与盘中。** `index_guidance.py`、`index_intraday.py`、`schemas/{index_plan,index_execution}.py`。覆盖初发、期限、价格门、未触发和已触发的衔接、冻结政策、跨源原始双日比较、同根歧义、晚到前缀、尺寸限制与执行输入契约。执行撮合、研究重算和提醒核销的独立证据留第 05 批。未用实际账户或自然 LIVE 行情验证。
- **背景与指引。** `index_context.py`、`schemas/{index_context,classical_guidance}.py`，交叉检查成分价格口径、时间窗口、覆盖和上下界，回读指引的价格/比例、时间锚、通道、三角形短推状态及证据。没有验真实公告数据源和实际跨 feed 延迟。B02-07 的缺证影线读数仍是第 02 批问题，不重复编号。
- **概率。** `forecast.py` 的包加载、审批时间、注册/撤回及回退、引擎/标的/周期/卡位与证据分箱、显式模型与正常审批模型的分流。B03-07 验了运营加载和正常简报接线。训练、时间分割和前向证据身份的完整交叉核对留第 05 批。

定向回归 [104/104 通过](03-regression.md)，[逐节点回执](03-regression-receipt.json)不替代全量。台账为 6 个有定向运行证据、4 个完成静态审查。
