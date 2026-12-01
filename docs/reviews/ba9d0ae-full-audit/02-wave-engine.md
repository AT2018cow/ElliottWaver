# 第 02 批 · 数浪引擎、候选搜索和父子证明

固定基线 `ba9d0ae`。本批进行中，现有 6 项复现（其中一项为模型读回防御缺口）。不能据本记录认定 37 个主审文件已全部审完。

## B02-01 · 同代码不同资产身份仍可签为精确日周父子腿（P2，已复现）

[跨周期来源契约](../../../src/elliottwaver/engine/period_evidence.py#L21)比市场、代码、币种、provider、feed 和复权模式，不比 `instrument_id`、`asset_id` 或身份已验证状态。[日周关联入口](../../../src/elliottwaver/engine/timeframe_link.py#L283)把它作为首个来源闸；[盘中关联入口](../../../src/elliottwaver/engine/intraday_link.py#L290)也调用同一检查，盘中本轮仅作静态追踪。

对基线已有正例保持全部行情、日期、价格、周期、proof、规范代码与 feed 不变。把日周输入分别赋予两个不同的、声明已核实的 Alpaca 身份，关联仍返回 `VERIFIED / EXACT_LEG` 和相对浪级 1。对同时段同一代码的不同永久资产 ID，不应以价格吻合作同一证券的证据。单源正常 CLI 的同一快照派生背景通常不会构造这一反例；这里确认的是不同输入进入关联层后的错误签认，不声称自然出现过代码复用。

验收以同 ID 的正对照仍通过、仅改变已验证 ID 的负对照日周及盘中均不得出具 `VERIFIED` 或相对浪级为准。区分确证不同与旧快照没有永久 ID，后者需要明确未证状态或完整的同来源派生证据，不能把“未知”当成“已验证等同”。保留同一合法资产的别名和复权桥接正例。

### 复现

从项目根目录抽取下方代码到 `/tmp/elliottwaver-audit-ba9d0ae/b02-identity.py` 并执行，不修改基线测试。使用基线已有正控是为了固定一条能形成精确父腿的案例，唯一变化是两个资产 ID 是否一致。

```bash
env PYTHONPATH=tests PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  timeout -k 5s 60s prlimit --as=1610612736:1610612736 -- \
  .venv/bin/python /tmp/elliottwaver-audit-ba9d0ae/b02-identity.py
```

```python
from unittest.mock import patch

import test_hierarchical_engine as fixture
from elliottwaver.engine.timeframe_link import link_timeframes
from elliottwaver.schemas.market import MarketDataBundle

def WithAsset(bundle, asset):
    return MarketDataBundle.model_validate(bundle.model_copy(update={
        "instrument": bundle.instrument.model_copy(update={
            "instrument_id": "alpaca:" + asset,
            "identity_verified": True,
        }),
        "provenance": bundle.provenance.model_copy(update={
            "provider": "alpaca", "asset_id": asset
        }),
    }))

def run(weekly_asset, daily_asset):
    def exact(dctx, daily, wctx, weekly, **kwargs):
        return link_timeframes(
            dctx, WithAsset(daily, daily_asset), wctx, WithAsset(weekly, weekly_asset),
            **kwargs
        )
    with patch.object(fixture, "link_timeframes", side_effect=exact):
        relations = fixture._link_contexts(classical=True, depth=0)
    return [(x.status, x.relation, x.relative_degree.levels if x.relative_degree else None)
            for x in relations if x.parent_wave_label == "1" and x.daily_scenario_id]

same = run("asset-a", "asset-a")
different = run("asset-a", "asset-b")
assert ("VERIFIED", "EXACT_LEG", 1) in same
assert different == same
print("B02-01 same ticker/feed, weekly asset-a daily asset-a:", same)
print("B02-01 same ticker/feed, weekly asset-a daily asset-b:", different)
```

```text
B02-01 same ticker/feed, weekly asset-a daily asset-a: [('VERIFIED', 'EXACT_LEG', 1)]
B02-01 same ticker/feed, weekly asset-a daily asset-b: [('VERIFIED', 'EXACT_LEG', 1)]
```

## B02-02 至 B02-07 · 本轮发现

运行命令、完整反例和标准输出见[独立复现](02-reproduction.md)。B02-02 用真实程序接线上的合成 LIVE 时钟；B02-03 用冻结演示；B02-04 至 B02-07 的适用边界见表，不能计作自然市场实证。

| ID | 严重度与状态 | 观察与影响 | 修复验收条件 |
| --- | --- | --- | --- |
| B02-02 | **P2，已复现到 `AnalysisContext.anchors`** | [宏观锚点](../../../src/elliottwaver/engine/span_selector.py#L54)派生周或月栏只用分析序列，ZigZag 用名义时钟。只推迟确认周末根原始日栏的接收 8 分钟，迟收前该特定锚点不出现，接收后被登记为 `MACRO_LOW`，但确认时间仍是 `2024-12-27T21:00Z`，实际依赖原始栏 `21:08Z` 才收到。主分析输入已剔除不可见对，错误在随后出具的锚点证据时刻，不是早一次计算已用了迟收栏。 | 每种背景确认带入原始和分析证据对，以市场截止过滤区间，以独立接收截止限制证明。21:08 前不得出具该锚，21:08 时不能回写成 21:00。冻结回放对照保留名义 21:00，且不更动旧归档。 |
| B02-03 | **P2，已复现默认周线搭配的 `build_brief`** | [周线派生请求](../../../src/elliottwaver/service.py#L361)只清除 `anchor` 未清除日线的 `anchor_at`，而[简报](../../../src/elliottwaver/brief.py#L809)只捕获 `DataError`。对一根不是周栏起点的有效日栏，传日期正常生成日周报告，传精确开始时刻且关闭周线时正常生成日线，开启周线时整个请求报 `InputError: Explicit anchor timestamp must identify an available bar start`。本反例走公开 Python 数据契约和正常简报入口。手册仅承诺盘中精确锚点，未将此计为文档承诺日线支持。 | 明确日线入口是否支持精确时点。若支持，只在主周期执行该锚点，后台仍应有独立选择且错误不能丢掉合格日线结果；若不支持，在入口一致地拒绝，不能让开关周线决定同一参数是否有效。日期锚点、盘中时点和用户主动指定的周线锚点保持可用。 |
| B02-04 | **P2，已复现旧 `classic_v4` 子浪输出** | [旧子浪递归](../../../src/elliottwaver/engine/subwaves.py#L269)在次级不可用时原样返回已标请求深度的第一层结果。唯一较细尺度 2.4 可给收敛三角形找全五组锯齿，但没有任何更细尺度供第二层。在深度 1 和 2 都称 `VERIFIED`、拟合 1.0，深度 2 的每条腿都写 2。请求深度被误当作已验证深度。并非证明新 `classical_v1` 递归有同一问题。 | 新发行区分请求和达到；只有一层时保留一层证据，但不可说深度 2 已验证。覆盖无更细尺度、有尺度而父腿内没有可用拐点、已有两层证据三类，并单独验证既有旧档仍按其历史版本读回。 |
| B02-05 | **P2，已复现结构模型的防御缺口** | [`WaveStructure` 验证](../../../src/elliottwaver/schemas/wave.py#L1168)核对部分亚型和已登记子链接，却没有通用地按子树推导 `verified_depth`。[关联层验证函数](../../../src/elliottwaver/engine/hierarchical.py#L1161)又接受根上的两个状态值。由真实分析产生的普通推动浪 PENDING 树仅一节点、五条 PENDING 子腿。只模拟发布方把根和树的摘要标错为 `VERIFIED/2`，标准 JSON 模型读回接受，关联层函数返回真。没有发现生产引擎自然发出这一损坏结果，也未改签或发布任何档案。 | 对当前证据版本验证根存在且唯一、树/根深度一致并且与实际可达子节点和每腿要求相符。拒绝缺子节点、循环、自指、非证明腿和伪报深度，保留合法深度 0 的有界轮廓、已证一/两层树及确切旧版本读回对照。 |
| B02-06 | **P2，已复现合法栏被跨周期完整性闸误拒** | [盘中关联完整性](../../../src/elliottwaver/engine/intraday_link.py#L245)要求每个子栏无缝首尾相接，忽略同一后端已登记的 Sina A 股 1m 收盘竞价稀疏日历。2024-06-03 共有 238 个合规分钟、48 个合规 5m 栏，缺口数均为零。最后 5m 聚合的实际输入是 14:55、14:56、14:59 三栏，OHLC 与 5m 相符。前一个父栏能查到 5 个子栏，最后父栏却查到 0，进入 `INCOMPLETE_DATA`。影响经过该父栏的结构整段核验，未验证实际市场影响。 | 同源的聚合与关联复用同一个交易时隙契约。允许且只允许该来源、周期、会话日期登记的空槽。对照实际删掉 14:56、插入午休栏、非 Sina 源同样缺栏，都应当拒绝，合法的 3 子栏组合仍须逐一核对同版本 OHLC 与实际接收时刻。 |
| B02-07 | **P2，已复现指引发出缺证影线读数** | [重叠指引](../../../src/elliottwaver/engine/classical_guidance.py#L1249)用 W4 区间现有数组的最低或最高价，未检查窗口缺栏、原始与分析栏的 OHLC 覆盖及实收时钟。合成路径端点为 100、150、128、166、151、171。W4 缺失 2024-01-11 时，两条硬规则仍待证，G02 却把端点和影线都标成 `OBSERVED +1`（无重叠）。若缺栏低价为 149，端点不变但完整影线值为 −1。未观察到硬规则放行，也未验证它可产生预案。 | 保留独立的端点读数。影线只在整段原始与分析 OHLC 可查且按实收时钟可用时测定，或明确写为部分观察且不可断言整段不重叠。覆盖向上/向下、完整可见、真缺栏以及先迟收后可见但不可回填的个案。 |

## 已审路径、独立穷举和断点

- **搜索与预算。** 核对 `matcher.py` 根步进、正统边、去重、缓存证据分区和止点，`search_facts.py` 的后缀可达性与区间实收，`root_retention.py` 的配额与借席，`proof_frontier.py` 的预借和提交，`component_bounds.py` 的最小过渡数。新穷举用真实走步产生拐点但用独立 `Fraction` 手算边界，单尺度、完整数据、普通已完成推动限定域内 **720 格一致**，包括点数与百分比给相反结论两例及浪 5 一档低/等/高对照。此域未证明所有复杂形态。
- **硬规则与子树。** 核对 `rules.py`、`templates.py`、`compound_grammar.py`、`hierarchical.py`、`subwaves.py`、`parents.py` 的完成/进行中区分、三角形/楔形父位、复合整组、正统包络与必需证明层数。经典相关定向用例的缺口/迟收被明确阻断或待证，旧深度标识例外见 B02-04。检查 `schemas/wave.py` 的树、证明时钟、榜外树、跨周期腿、各类指引绑定及旧版兼容。通用树深度没有全部从可达证明推导，见 B02-05。
- **时钟与跨周期。** 核对 `span_selector.py`、`zigzag.py`、`indicators.py`、`degree.py`、`period_evidence.py`，追踪 `service.py` 日周和盘中派生入口、`timeframe_link.py` 全跨度周查证与父位补查、`intraday_link.py` 的源/日历/价格和预算。B02-01、02、03、06 是分立条件，不将缺证、缺栏与资产不一致混写。
- **兼容与展示附属。** 检查 `structure_identity.py` 对真实分浪冲突和首次得证的区分，以及 `compound_stages.py`、`extensions.py`、`impulse_details.py`、`leading_retracement.py` 的榜外保留、父树身份及辅助证明边界。检查 `classical_guidance.py` 端点和区间、退回与比例、三角形穿越、时间和通道、成交量与其他量测的证据来源。条件价和发行影响另在 03/04 交叉核对。
- **定向回归。** 根搜索 86、递归证明 103、跨周期 93，合计 282 项通过。跨周期在一次有回执的外部超时后只续跑剩余 3 节点。[确切节点](02-links-receipt.json)和[复现命令](02-reproduction.md#基线回归断点)不等于全量通过。

主审范围共 37 个文件，22 个有定向执行证据，15 个完成静态审查，见[台账](coverage.tsv)。未验证项包括更广多尺度非相邻、特殊正统端点的全域召回、既有自然收据的可移植性、同一资产的盘中跨 feed 对照、B02-05 到完整归档或发行的可能流转，以及冻结格统一跨模块复验。最后两项由后续批次续查。
