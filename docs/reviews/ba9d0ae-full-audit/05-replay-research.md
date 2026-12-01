# 05 · 回放、核销、训练与研究

本批 38 个主审文件已审。普通回放、日周与盘中核销、评估、时间切分和 ETF 信号验真已有独立反例。两组共 [173 项离线回归](05-regression.md)通过，理论回归不代替第 07 批冻结行情实跑。

## B05-01 · 失败回放会替换旧主文件，但留下旧清单（P2，已复现）

[普通 CLI 回放](../../../src/elliottwaver/cli/main.py#L1476)先将 JSONL 替换到正式路径，再替换独立清单。若后一步失败，命令已失败且旧配对被拆开，与同函数“失败不会替换完整文件”的承诺相反。[手册](../../USER_GUIDE.md#9-历史回放)将主件与清单作为配套结果。

先用实际命令在临时目录保存 1 月 29 日的一行和清单，然后回放 1 月 30 日，只在第二次清单替换注入 I/O 错误。进程失败，JSONL 已变成 30 日，清单仍是 29 日，摘要不匹配。不注入错误重试，两个文件恢复一致。未验证突然断电或多进程互踩。

**修复验收。** 将 JSONL、清单与必要的标识作为同一个可见代提交，或用经校验的不可变文件组加原子指针。第一个写入、第二个写入、替换前后和并发冲突分别失败注入。同一逻辑入口不能读到一半的新版本；已有完整版本在任何失败后仍可核验、可定位。

## B05-02 · 普通回放取单侧时钟，返回错误会话或重复盘中决策（P2，已复现）

[回放选择器](../../../src/elliottwaver/evaluation/replay.py#L24)按分析栏的名义可用时点分析，没有锁定原始侧配对时钟，也没给盘中请求设所选栏的确切结束时间。日线只回放 1 月 30 日，分析 21:00 可用、原始 21:17 才名义可用。请求仍发在 21:00，输出却是 1 月 29 日，而且不再对合格的 30 日输出真实选择。控制两侧准点返回 30 日。同一会话的两个 15 分钟栏只把第一个的名义可用改成与第二个相等，输出两条输入快照 ID、结果摘要和截止相同的最后决策。每条都使用了已可见的价格，不宣称内核拿了未来收据；错误是所选格身份与实际前缀不一致。结构化评估另有 [成对名义时钟和被后栏取代的记录](../../../src/elliottwaver/evaluation/decisions.py#L754)，不能把那条路径的保护归给普通回放。

**修复验收。** 在每个被选择的日期或精确盘中槽固定配对和实际前缀。用相同名义时钟的连续两槽、原始比分析晚、分析比原始晚、正常一栏一卡及步长控制，显式区分可独立分析、被后栏同时取代、不可分析。只返回一个较早的合法分析不代表当前选中格完成。研究行继续保留冻结模式，不替代实际接收回执。

## 可复现命令

以下两段分别保存为临时 Python。只读基线，独立夹具，仓库根执行。两段进程分别约 1.36 秒和 2.52 秒，峰值 RSS 169,264 和 76,384 KiB。

```bash
work=/tmp/elliottwaver-audit-ba9d0ae/b05
doc=docs/reviews/ba9d0ae-full-audit/05-replay-research.md
mkdir -p "$work"
probe=1
awk -v n="$probe" '/^```python$/{count++; copy=(count==n);next} /^```$/{if(copy) exit} copy' \
  "$doc" > "$work/replay-probe.py"
env PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system timeout -k 3s 35s /usr/bin/time -v \
  prlimit --as=1610612736:1610612736 -- .venv/bin/python "$work/replay-probe.py"
```

### 配对回放文件失败注入

```python
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from typer.testing import CliRunner

from elliottwaver.cli import main as cli
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore

with TemporaryDirectory() as temp:
    root = Path(temp)
    cache = root / "cache"
    config = root / "config.yaml"
    config.write_text(yaml.safe_dump({"cache": {"directory": str(cache)}}))
    source = demo_bundle("AAPL")
    snapshot = SnapshotStore(cache).save(source)
    output = root / "replay.jsonl"
    manifest = Path(str(output) + ".manifest.json")
    old_day, new_day = (bar.session_date.isoformat() for bar in source.bars[-2:])
    runner = CliRunner()

    def replay_one(day):
        return runner.invoke(cli.app, ["replay", snapshot, "--config", str(config),
                                       "--start", day, "--end", day, "--output", str(output)])

    initial = replay_one(old_day)
    assert initial.exit_code == 0, initial.output
    old = output.read_bytes()
    old_manifest = manifest.read_bytes()
    assert json.loads(old_manifest)["sha256"] == sha256(old).hexdigest()
    original_write = cli.atomic_write

    def write(path, contents):
        if path == manifest:
            raise OSError("simulated manifest I/O failure")
        return original_write(path, contents)

    with patch.object(cli, "atomic_write", write):
        interrupted = replay_one(new_day)

    assert interrupted.exit_code != 0 and isinstance(interrupted.exception, OSError)
    terminal = output.read_bytes()
    assert json.loads(terminal)["market_asof"] == new_day
    assert manifest.read_bytes() == old_manifest
    assert json.loads(old_manifest)["sha256"] != sha256(terminal).hexdigest()
    print("B05-01 replay failure", interrupted.exit_code, "old manifest day",
          json.loads(old_manifest)["end"], "replacement JSONL day",
          json.loads(terminal)["market_asof"], "pair checksum matches", False)

    clean = replay_one(new_day)
    assert clean.exit_code == 0, clean.output
    assert json.loads(manifest.read_bytes())["sha256"] == sha256(output.read_bytes()).hexdigest()
    print("retry without fault", clean.exit_code, "pair checksum matches", True)
```

```text
B05-01 replay failure 1 old manifest day 2025-01-29 replacement JSONL day 2025-01-30 pair checksum matches False
retry without fault 0 pair checksum matches True
```

### 前缀与同时可用

```python
from collections import Counter
from datetime import timedelta

from elliottwaver.data.demo import demo_bundle
from elliottwaver.evaluation.replay import replay
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.service import AnalysisService

engine = AnalysisService()
daily = demo_bundle("AAPL")
target = daily.bars[-1]
last_receipt = target.usable_at + timedelta(minutes=17)
raw = (*daily.raw_bars[:-1], daily.raw_bars[-1].model_copy(update={"available_at": last_receipt}))
delayed = MarketDataBundle.model_validate(
    daily.model_dump() | {"raw_bars": raw, "as_of": last_receipt}
)
true, = replay(daily, engine, start=target.session_date, end=target.session_date)
wrong, = replay(delayed, engine, start=target.session_date, end=target.session_date)
assert true.market_asof == target.session_date
assert wrong.market_asof == daily.bars[-2].session_date and wrong.as_of == target.usable_at
assert wrong.latest_raw_close == daily.raw_bars[-2].close
print("B05-02 requested day", target.session_date, "raw nominal availability", last_receipt.isoformat(),
      "actual decision clock", wrong.as_of.isoformat(), "returned market day", wrong.market_asof)

minutes = demo_bundle("AAPL", timeframe="15m")
before, after = minutes.bars[-2:]
assert before.session_date == after.session_date
shared = after.usable_at
pair = (*minutes.bars[:-2], before.model_copy(update={"available_at": shared}), after)
simultaneous = MarketDataBundle.model_validate(
    minutes.model_dump() | {"bars": pair, "raw_bars": pair}
)
old = list(replay(minutes, engine, start=after.session_date, end=after.session_date))
new = list(replay(simultaneous, engine, start=after.session_date, end=after.session_date))
assert len(old) == len(new) > 1 and old[-2].input_snapshot_id != old[-1].input_snapshot_id
assert (new[-2].as_of, new[-2].input_snapshot_id, new[-2].result_digest) == (
    new[-1].as_of, new[-1].input_snapshot_id, new[-1].result_digest
)
assert Counter(result.as_of for result in new)[shared] == 2
print("B05-02 equal-time 15m slots", before.end_at.isoformat(), after.end_at.isoformat(),
      "selected rows", len(new), "duplicate last decisions", 2, "same input and result id")
```

```text
B05-02 requested day 2025-01-30 raw nominal availability 2025-01-30T21:17:00+00:00 actual decision clock 2025-01-30T21:00:00+00:00 returned market day 2025-01-29
B05-02 equal-time 15m slots 2024-01-16T20:00:00+00:00 2024-01-16T20:15:00+00:00 selected rows 23 duplicate last decisions 2 same input and result id
```

## 核销、评估与研究衔接

本组完整脚本和输出见[复现记录](05-settlement-evaluation-reproduction.md)。

| ID | 级别、独立证据及边界 | 修复验收 |
| --- | --- | --- |
| B05-03 | **P2，已复现到核销。** [事件分叉](../../../src/elliottwaver/settlement.py#L503)只把实际收据与完整区间护栏用于带审计的短期事件，当前简报仍登记的 `TARGET_FIRST_20D_V1` 走 [旧窗口与 `first_touch`](../../../src/elliottwaver/evaluation/outcomes.py#L513)。同一带原始发行收据的合成 LIVE 简报，实收完整控制的短期事件正常保留同根歧义，旧版报失效。当低 98 实为组件合成而非可核影线，短期正确报 `INCOMPLETE_DATA`，旧版仍报 `INVALIDATED_FIRST`。另仅把原始侧接收延迟到核销时钟两分钟以后，短期仍右删失，旧版在接收之前就定案。两类事件约定和期限本就不同，问题不是结果字面不同，而是旧事件仍把未证实的价格当了已核销输入。 | 原始和分析两侧收据、OHLC 类型和适用周期必须与事件契约绑定。保留确切旧版的可重算结果，但在实际收据不足时不得把其结果认证为真实核销。覆盖迟收前、恰实收、同根歧义、仅收盘和双侧 OHLC 等对照。 |
| B05-04 | **P2，已复现到带类型的正式短期事件。** [日结算窗口](../../../src/elliottwaver/evaluation/outcomes.py#L298)按会话日期查当日栏，未验证两侧覆盖完整会话。只改后续栏结束为开盘后两小时，两侧真实收到的是这根短栏，正常 SQLite 核销仍按完整 20:00Z 冻结会话产生 `AMBIGUOUS_SAME_BAR`，还带 15:30Z 的真实栏结束时间和 ID。不是声称现有正常供应商会自然发出这种栏。关联 B03-03 的预案观察，但这是另一套正式事件契约。 | 来源日栏须有可复核的实际会话覆盖，不用单纯等于 RTH 的硬比较误拒合法美国原生全天日栏。对照正常、提前收盘、午休、零点标记、缩短两小时、无明细完整周，验证档案、重放和核销对缺段一致降级。 |
| B05-05 | **P2，已复现晚修订被完整旧快照再次设为最新。** [状态追加](../../../src/elliottwaver/settlement.py#L334)比较业务观测内容和审计窗口的末根位置，却没有来源版本顺序。以一个完整旧快照得 `1/UP`，稍晚且经修订的完整快照得 `2/DOWN`，重复后者是幂等。再选最早快照，出现 `3/UP` 并置为 latest，尽管旧快照时间为 21:00、修订版为 21:10。最初状态仍完好，问题是“最新”混入重新执行的历史版本。 | 明确区分最新证据和最后重算。旧版本可单独复核或明确回滚，不能因提交顺序无声覆盖已经登记的新证据。再测相同观察截止但不同来源版本、迟收异序、有无内容变更、相同版本重跑。不能只按墙钟替代真实来源次序。 |
| B05-06 | **P2，已复现评估合并不满足输入顺序不变。** [合并去重](../../../src/elliottwaver/evaluation/decisions.py#L1256)核对同一协议、源码身份后，以同一键直接覆盖。对同一冻结 AAPL 决策格实际运行两次，一次无模型，一次按历史批准记录选中合成模型，两份校验通过且决策 ID 相同。依次合并 `plain, calibrated` 与反序，前者保留模型，后者擦掉。并未改任何输入文件。 | 协议/工件身份绑定模型选择策略和真实收据范围。相同键且内容全同才幂等，不同必须报具体冲突或留命名分支。换序合并同一组输入时模型覆盖、特征和事件应一致；测试重复样本、有效不同分片和一个不一致事件。 |
| B05-07 | **P1，已复现结构化评估越过显式标签截止。** [旧事件分支](../../../src/elliottwaver/evaluation/decisions.py#L409)把日期上限交窗口，若是带时区的精确时刻则传 `None`。截止 2025-01-14 21:00Z 时，旧版 `CLOSE_BAND_5D_V1` 在日期上限下正确右删失，带同日精确上限则使用 1 月 17 日才可见的收盘价而输出 UP。真正到期的控制与错误结果相同。正常调用普通 `train` 后，日期上限的训练样本数为 0，错误的精确上限与真正到期的控制均为 1，确认污染进入训练分母。这个单样本未达到拟合或批准门槛，未确认运营 `score` 接受该行。 | 精确截止必须贯彻名义或实际的配对可用时间，不应默默丢弃。验证晚一毫秒不可用、等于可用、只提供日期用交易所当地日、跨日/DST/提前收盘、特征/训练/摘要/合并均同一成熟口径。 |
| B05-08 | **P3，已复现声明与实证分层不够明确。** [评估入口](../../../src/elliottwaver/evaluation/decisions.py#L708)禁止在非前向协议上给实际收据，却未禁止用声明为 `SEALED_FORWARD_HOLDOUT` 的协议完全省略收据。生成的清单原封保留该声明，无任何实际发行摘要，决策行正确是 `FROZEN_DATA_REPLAY`。后续 `score` 查真实匹配收据，不能将这份输出说成已通过运营评分。 | 明确区分协议期待和实际获得的证据等级。正式前向入口缺收据拒绝，纯冻结诊断应有独立选项和产物状态。误拿此类清单为实证、跨模式合并、早于 5 根或 5 场的未成熟情况都要自动拒绝。 |
| B05-09 | **P2，已复现 ETF 盘中证据验真接受不越线的栏。** [验真器](../../../src/elliottwaver/evaluation/index_research.py#L157)确认栏身份、时间、接收和转移摘要，却不核验价格满足冻结的触发方法。在包含原始日栏和 15m 受控数据的两个保留快照上，真实 CLOSE 触发的收盘为 102，阈值 100。把见证指向早一槽的真实原始栏，实际收盘及记录价格均为 99，重算摘要，冻结与实收时钟分支均接收；不存在的栏 ID 正确被拒。执行研究的 [盘中信号路径](../../../src/elliottwaver/evaluation/index_research.py#L562)随后以通过验真为前置条件。本次未伪造发行收据或验证自然 LIVE、成交或收益受影响。 | 从已保存的配对价格和冻结配置重新核验 TOUCH、CLOSE、RETEST 首次有效触发、先前序列、入场上限、停止和公布时钟。不得仅从状态字符串和可重算摘要推认成立。增加真实低价栏重新绑定、复用较晚时点、有效重测、同根歧义、晚收和跨源价基控制。 |
| B05-10 | **P2，已复现盲标端点复核把合成高低当作可核影线。** [脚本](../../../scripts/review_wave_cases.py#L122)声明端点几何模式，核对数值和日历，不核验高低来自真实四价，亦无未核标记。借正式入口保存及读取两个会话完备的合成快照，真实四价格式和组件合成极值格式各一份。六根栏的 OHLC 数值和端点不变，两个审查都给 `IMPULSE/PASS`。不指称该脚本证明了子浪，问题是端点这一层也缺真实影线。关联[手册第 4.9 节](../../USER_GUIDE.md#49-盲标导出与一致性评分)。 | 复核两侧区间来源、原始覆盖和适用时段。真实 OHLC 控制通过，组件合成、只有收盘、聚合未验证或缺盘均不得发出影线规则通过。可单列“按给定数字推演”，但须与可核端点区分。 |
| B05-11 | **P2，已复现旧 20 日指数评分丢失回放证据层级，运营风险由代码确认。** [专用评分](../../../scripts/prepare_index_target.py#L257)检查冻结日与日历窗口，但不检查收据、决定模式或评估证据等级。用锁定的真实冻结指数行情生成一格 `HISTORICAL_HOLDOUT` 评估，无发行收据。以基线参数构成受控单指数候选，旧评分纳入 6 行并写出模型，不标历史、前向、收据或禁止运营。当前样本不足，未获得批准，未尝试注册。静态上 [模型载入](../../../src/elliottwaver/forecast.py#L114)只对新事件或经典特征强制前向收据，旧版 V2 这个事件在其他门槛满足时没有同等拒绝条件。[前向手册](../../protocols/cn-index-target-forward.md#新留出)称达标输出可注册。不同于 B05-08 的声明问题，这是另一个仍可独立运行的评分入口。 | 正式评分显式区分新鲜样本与当时发行。旧版可重算但历史模型应写 `operational_allowed: false`，注册拒绝。同一窗口做仅冻结、无收据、补录收据、真正提前锁定且当时可读、确切原始标签实收等对照。若旧事件确有单独的适用历史许可，记录限制并阻止其冠以实证前向。 |
| B05-12 | **P3，已复现理论回放恢复缺口。** [续跑循环](../../../scripts/replay_frozen_wave_theory.py#L517)正确保留失败证据，但已经写入的超时格不在待跑下标范围内。对一个在开发集的真实登记格只注入一次 worker 超时，普通 CLI 首次退出 2；同参数 `--resume` 没调用 worker 仍退出 2；改时限续跑因 scope 改变而拒绝。没有虚报 PASS；缺的是同一研究分母上保留已成功格并明确重试原失败格的路径。搜索对照另有开新运行 ID 的明确约定，不算同一入口。 | 原失败及资源设置须不可改，重试用独立尝试 ID 且只跑指定失败格。维持相同输入、候选和网格，只有真正的新成功才可解除失败。调试重试和使用相同资源条件的性能统计分别显示。覆盖超时、OOM、主动暂停及保存前中断。 |
| B05-13 | **P2，已复现标注文件行顺序翻转一致性门禁。** [盲标评分](../../../scripts/label_wave_cases.py#L639)和[训练标签门禁](../../../src/elliottwaver/label_models.py#L271)把每个案例的第一条、第二条标签当作固定两个评分者，没有按标注者身份对齐。固定 53 案、两位固定标注者、106 条未改动的标签，仅倒置五个分歧案例内的标签顺序，原始同意率保持 42/53，κ 从 0.602048 降到 0.585053，两条入口都从 `PASS` 变为 `LOW_AGREEMENT`。训练期之外故意没有数据，未批准模型。 | 固定两位评分者用身份对齐，要求重排和分块导入不改变 κ、门禁、训练分母。若真实数据是每案换评分者，明确采用适配统计量或按预注册双人组合报告，不能用任意行序隐式分组。覆盖单人弃权、交换所有人、混合分组、重复标注身份。 |
| B05-14 | **P2，已复现三角形研究的八周窗口自动顺延，纳入本不应观察的第九周。** [周线标签取数](../../../scripts/experiment_cn_triangle_20261118.py#L240)取随后出现的八根，不对照交易周分母。[预协议](../2026-11-18-cn-triangle-experiment-protocol.md#第三步按历史时点评价)约定随后八个完整交易周，内缺周报 `INCOMPLETE_DATA`。锁定的科创 50 冻结日线以 2025-10-10 决策，正常截止 12-05。仅在内存副本去掉 10-24 周的两侧日栏并保留日历后，函数仍无错误并返回八根，利用了 12-12 周。本次只验窗口，不宣称历史 pilot 实际发生相同缺口或结论逆转。 | 在冻结的预期周历定位八格，期内缺周和样本尾未成熟分开，严格与容忍缺口均不得把期外价格当期内标签。覆盖节假日短周、内部缺周、最后一周未完、复权原始日线、同根歧义及正常八周，验旧工件能标注口径。 |

## 已审范围和证据边界

| 主审文件组 | 本轮实际检查 |
| --- | --- |
| `evaluation/{replay,decisions,events,outcomes}.py` 与 `settlement.py` | 发出端点、配对可用时钟、滚动周期、结束与删失、未证高低、候选事件、Parquet/清单、模型选择、合并冲突、SQLite 修订。B05-01 至 08 是独立反例，发行相关的反例只用合成收据走同样入口。 |
| `evaluation/{forward,index_execution,index_plans,index_research}.py` | 发行摘要与原快照、时钟和封存、可成交开盘、迟收报价、公司行动与现金账、同根歧义、退出策略和配对基线。除了 B05-09 的原栏和越线分离反例，执行回归使用账本/收据夹具，不证明自然 LIVE、券商成交或收益。 |
| `evaluation/{features,calibration}.py`、`label_models.py`、`scripts/{train_forecasts,train_label_models,prepare_index_target}.py` | 事件与引擎特征版本、训练与校准、时间块、可靠性、分母、样本切分、留出标签成熟、候选冻结和登记入口。B05-07 已用实际普通训练验证样本计数，B05-11 用旧评分验证输入接纳与出件。B05-13 独立复验了盲标识别中的 κ 和训练标签门禁。既往个案标签和相邻样本簇独立性未重评。 |
| `evaluation/{__init__,theory_catalog,theory_grid,theory_blind,theory_seal}.py`、`scripts/{freeze_wave_theory_grid,wave_theory_blind}.py` | 无包初始化动作。审规则目录、严格输入、同一网格指纹、覆盖分母、封存、隔离价格包、评分提交绑定。第二组 82 节点检查冻结模式及恢复边界。没有在这些测试中重跑实际封存的全部历史网格或创造人工盲标。 |
| `scripts/{capture_index_daily_pair,compare_candidate_recall,evaluate_briefs,merge_evaluations,profile_search_usability,review_wave_cases,settle_briefs,support_matrix}.py` | 逐一阅读消费路径、对照所需输入、口径、输出和限制。只在 B05-10 执行了旧端点复核脚本函数，其他脚本的内核证据和外壳静态阅读分列。本批不采新报价或实际 profiling。 |
| `scripts/{audit_index_target,label_wave_cases}.py` | 核对未定义事件审计的候选身份、失效条件分类、盲标价格与端点打包、标注读回、一致性分母及方向结算。既有目标审计测试用构造夹具，不代表已复跑全年实际指数的逐候选审计。 |
| `scripts/{_wave_theory_replay_worker,replay_frozen_wave_theory,_search_usability_worker,compare_search_usability}.py` | 栏前缀和候选/基线 wheel 身份、冻结/模拟模式分离、性能配对与失败分母、单开关、工件复验、续跑行摘要和超时记录。B05-12 验证理论脚本异常格的恢复边界；worker 的运行实时钟、搜索大格耗时和各轴实跑不在本轮回归证据内。 |
| `scripts/{compare_index_target,experiment_cn_triangle_20261118}.py` | 逐折成熟日期、固定与滚动校准、V2/V3 路径对齐、共同分母、参数身份、先选折后留出说明、三角形两组认证/打分、原始端点去重、未来窗口和配对重抽样、清单与中断。不重跑整段旧实验，只跑名义成熟控制和 B05-14 实际冻结源。 |

另记录两项静态报告风险，未执行完整旧研究，不计入 14 项独立复现。目标对照报告将七个指数和当时已结论的审计数字写死，改输入范围或换数据并不会同步更新正文；其中选中 B 时与退回 A 共用一段“均未超过 A”的回退解释。验收应从当前输入和选型记录生成正文，用 A/B/C/D 四种选择、缺区间和变更名单做对照。三角形 pilot 的源码与运行指纹虽有记录，但日线作为主结论时，50 个分歧阈值取日周混合分歧数；只在周线达到分歧数量不应自动通过日线主结论所需的覆盖门槛。应明确分母是否允许跨周期，输出分周期数，并做只有周线达阈值的反例。

## 后续衔接与未验证项

主审批次 05 共 38 个文件，25 个有定向证据，13 个静态已审。两组定向共 173 项通过，均受 2.25 GiB 任务 cgroup、零任务 Swap 和 300 秒时限保护，无内存上限、OOM 或超时事件。第 06 批全量和第 07 批十格实跑尚未开始。本批未执行自然 LIVE、原 ETF 券商成交、整段旧训练或大规模研究回放，不以合成场景、单格真实冻结输入、未批准模型或断点状态充抵。B05-07 应用统一冻结格的时钟与标签再测，B05-03/04/09/11 在最后一批核手册对应证据声明。
