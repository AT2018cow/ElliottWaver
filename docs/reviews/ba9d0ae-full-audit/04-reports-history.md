# 04 · CLI、报告渲染、发行回执与历史库

已完成 19 个主审文件的审查，区分正常命令会生成的结果、归档防御缺口和兼容对照。

## B04-01 · 正常冻结重算可覆盖同标的的最新分析指针（P2，已复现）

[分析发行指针](../../../src/elliottwaver/visualization/report_formatter.py#L326)只按周期、截短配置摘要和 feed 命名，再以交易日期比较是否更新。不同模式写入不同的不可变归档，但共用这个指针。以同一 AAPL 合成 tape 通过公开分析和归档入口顺序写入 21:02Z LIVE、21:01Z LIVE、21:00Z 冻结回放，不改任一归档管理数据。指针依次回退到较早 LIVE，最后指向冻结结果。仓库查到手册公开记录了这个路径指针，未找到程序另有消费者，也未证明浏览器最新实时列表会因指针单独改变，或有下游在真实环境误用。

**修复验收。** 已有文件使用中的兼容语义需明确。对用于实时的入口按模式或明确分桶，比较完整会话和可见时刻，验证原目标身份后在同一锁下原子更新。验证同日从晚到早补跑、同日不同盘中栏、重新分析相同时点、后到历史归档、写入并发和旧版指针读回。已归档结果不要重写。

## B04-02 · 分析目录可把仍是冻结的归档列为「最新实时报告」（P2，已复现目录防御缺口）

[目录读取](../../../src/elliottwaver/visualization/report_index.py#L87)从 manifest 的可选 `catalog` 取市场模式、来源、日期等；`analysis` 分支只查被链接文件的 SHA-256，[没有核对分析 JSON 中的业务身份](../../../src/elliottwaver/visualization/report_index.py#L140)。把正常 API 冻结分析复制进隔离目录，只将目录元数据的 `catalog.mode` 改成 `LIVE`。原始 `analysis.json` 与 `report.md` 均保持 `FROZEN_DATA_REPLAY`，两个文件的摘要也不改，浏览器入口仍会把归档列进「最新实时报告」。未篡改既有归档，不声明程序在正常发行时自己写错分类。此项是浏览器分类的输入校验缺口，与 B04-01 独立。

**修复验收。** 以经版本、文件集、业务摘要和报告模式核对的主体作为分析目录分类依据，并核对标的、时间和 feed。变更模式或目录标的、未知 manifest 版本、只改非入口文件的归档不应被推荐。保持正常 LIVE、冻结、合成演示三分，旧版主体可经既定兼容规则读回。

### 复现

合成价格用于选择真实的程序分支，`sip` 只是夹具的非演示 feed 标签。单次执行 0.79 s，进程峰值 RSS 66,292 KiB。以下 Python 存到临时目录，以仓库根目录为当前目录运行。

```bash
env PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system \
  timeout -k 3s 35s /usr/bin/time -v prlimit --as=1610612736:1610612736 -- \
  .venv/bin/python /tmp/elliottwaver-audit-ba9d0ae/b04/archive-catalog.py
```

```python
import json
from datetime import timedelta
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.util import canonical_json
from elliottwaver.visualization.report_formatter import publish_report
from elliottwaver.visualization.report_index import write_report_index

# Numeric input remains synthetic. Use a non-demo feed label only to reach
# the catalogue branch used for requested LIVE/FROZEN analysis modes.
base = demo_bundle("AAPL")
source = base.model_copy(update={
    "provenance": base.provenance.model_copy(update={"feed": "sip"}),
    "as_of": base.as_of + timedelta(minutes=2),
})
service = AnalysisService(Settings())


def publish(root, mode, minute):
    request = AnalysisRequest(symbol="AAPL", mode=mode,
                              as_of=base.as_of + timedelta(minutes=minute))
    prepared = prepare_bundle(request, source)
    result = service.analyze_bundle(request, prepared)
    assert result.status in {"OK", "UNCLEAR", "SEARCH_LIMITED"}
    return publish_report(result, prepared, root, formats=("md",))


def identity(directory):
    raw = json.loads((directory / "analysis.json").read_text())
    return raw["mode"], raw["as_of"]


with TemporaryDirectory() as temporary:
    root = Path(temporary)
    recent = publish(root, "LIVE", 2)
    pointer = next(recent.parent.glob("latest_*.json"))

    def target():
        return pointer.parent / json.loads(pointer.read_text())["path"]

    assert target() == recent
    older = publish(root, "LIVE", 1)
    assert recent != older == target()
    assert identity(older)[1] < identity(recent)[1]
    print("B04-01 same-date later LIVE", identity(recent),
          "then earlier LIVE pointer", identity(target()))
    frozen = publish(root, "FROZEN_DATA_REPLAY", 0)
    assert target() == frozen and pointer.exists()
    print("B04-01 same-mode-independent pointer", pointer.name, "now", identity(target()))

    shelf = root / "catalog-only" / "AAPL"
    isolated = shelf / "archive" / "analysis" / frozen.name
    copytree(frozen, isolated)
    page = write_report_index(shelf).read_text()
    assert "回放和演示" in page and "最新实时报告" not in page
    path = isolated / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["catalog"]["mode"] = "LIVE"
    path.write_text(canonical_json(manifest))
    assert identity(isolated)[0] == "FROZEN_DATA_REPLAY"
    assert "`FROZEN_DATA_REPLAY`" in (isolated / "report.md").read_text()
    page = write_report_index(shelf).read_text()
    assert "最新实时报告" in page and frozen.name in page and "回放和演示" not in page
    print("B04-02 edited catalogue metadata only, browser", "最新实时报告",
          "canonical and report mode", identity(isolated)[0])
```

```text
B04-01 same-date later LIVE ('LIVE', '2025-01-30T21:02:00Z') then earlier LIVE pointer ('LIVE', '2025-01-30T21:01:00Z')
B04-01 same-mode-independent pointer latest_1d_9c752132a779_sip.json now ('FROZEN_DATA_REPLAY', '2025-01-30T21:00:00Z')
B04-02 edited catalogue metadata only, browser 最新实时报告 canonical and report mode FROZEN_DATA_REPLAY
```

## B04-03 · 旧版兼容可让缺收据的新版 LIVE 复制件提前进入历史（P2，已复现防御缺口）

[归档读回](../../../src/elliottwaver/visualization/brief_formatter.py#L900)是否需要核发行收据取决于顶层 manifest 版本。独立临时目录生成现行 1.3 manifest 的普通 AAPL LIVE 简报，文件实际受控可读时刻是 21:03。先只删复制件的收据，读回按预期拒绝；再只改 manifest 版本为 1.1，不改摘要和业务工件，原摘要 ID 即可读回，`read_issuance` 返回无回执。经 [`HistoryStore.register`](../../../src/elliottwaver/history.py#L289) 的常规无 request key 入口，该复制件用生成时刻 21:00 记入历史，21:01 的可见查询和前序选择都接受。完整控制归档在这个截止不可见。这不是算出或伪造受签发收据，也未证明常规全流程自己丢收据。校验要求实际收据的前向验收仍可能正确拒绝。

**修复验收。** 保留可读的旧报告，同时把历史可比较和实际发行资格分开。没有收据的旧 LIVE 只可声明生成或档案时间，不能用生成时间穿过“已发行可见”的界线。新版要求收据的主体必须能绑定最小 manifest 契约，未知和降级的复制件不能入可见序列。边界用可读时刻前、恰等于、后以及确切旧版无发行收据的只读对照验收。

## B04-04 · 同一简报归档可同时读出冻结和 LIVE 两种模式（P2，已复现防御缺口）

[`checked_analysis`](../../../src/elliottwaver/visualization/brief_formatter.py#L942)将模式排除在分析业务摘要之外，又未比对归档元组的模式。对一份正常冻结归档复制件，只把 `daily.json` 模式改成 LIVE，再重算该文件在 manifest 的校验和。简报的业务摘要和分析的业务摘要都保持原样，按原 `expected_digest` 读回通过，返回 `(FROZEN_DATA_REPLAY, LIVE)`。正常写入归档并未复现自相矛盾。消费端若只信分析子件，将无法独立知道归档真实模式。

**修复验收。** 可以保留跨模式共享的几何摘要，但在读写的归档边界须同时绑定主、背景分析对象与简报模式，拒绝两个方向的模式错配。验 LIVE、冻结、将旧日线与周/小时背景正常读回，以及字段和摘要各自正确但业务组合不正确的复制件。

## B04-05 · 历史比较把未核影线当作硬失效（P2，已复现到比较标签）

[日周条件比较](../../../src/elliottwaver/brief.py#L1754)读取最高/最低而没有原始和分析 OHLC 来源校验，对照同文件中的盘中比较已有区分。用实际发行逻辑产生阈值 100 的 SPX 合成冻结简报，后续栏收于 120、低 98。抽换后续栏的范围认证，从 `OHLC` 换成 `COMPONENT_EXTREMA`，不改变报价。真实历史比较的两组都给 `TRIGGERED/HARD_INVALIDATED`，将合成区间低价当原指数影线。结算路径是否同错没有在本反例验证，不能靠历史标签代替正式结算。

**修复验收。** 对最高/最低条件复用会话覆盖和两侧原始 OHLC 按口径核对，单独允许合格收盘。已知未核区间只能给待证或缺证后的观察，不得升级成硬失效。加入两侧异步到齐、盘中/日线/完整周、收盘等于或跨越、临近会话缺口的对照。

## B04-06 · 日线历史比较回溯触发了发行之前结束的行情（P2，已复现到 LIVE 历史路径）

[日线历史条件](../../../src/elliottwaver/brief.py#L1749)从上次市场快照截止和条件创立时刻开始计算，不读上次实际发行界线，和盘中、并列数法跟踪的时间闸不同。测试使用合成市场钟，LIVE 归档和收据都由公开入口写出并通过历史登记。6 月 13 日 20:00Z 的价格栏已结束，原简报在 20:04Z 才发行，其正式首个观察会话为 6 月 14 日。次日历史找到正确的前序简报，却把 6 月 13 日的低点 98 写成触发发行条件、归因为 `HARD_INVALIDATED`。未证明正式前向结算同样使用了这根栏。

**修复验收。** 界定这是当时已发生的回顾变化还是前序报告发行后的正式观察。前者可在另一时钟栏作为说明，后者不得用发行前的栏，须按已核实收据或冻结发行时点和完整会话判定。覆盖晚发行、发行恰在开盘、影线只在部分时段可见、收盘独立、没有可核旧收据和后续缺口。保持晚到结果不补写原报告。

上述问题的完整[复现和输出](04-causality-reproduction.md)。

## B04-07 · 数据下载的历史结束日与输出模式标识不一致（P3，已复现）

[`data fetch`](../../../src/elliottwaver/cli/main.py#L1371) 只在传了 `--as-of` 时设冻结模式，单独的 `--end` 被作为历史日期传给行情路由，输出回执却写 `LIVE`。同一合成输入的最终会话固定为 2025-01-24。实际 Typer 入口只传 `--end` 是 LIVE，同时传 `--as-of` 是 FROZEN_DATA_REPLAY。没有行情请求、发布或修改业务历史。本项是下载回执与分析命令的区分问题，不等于冻结简报归档本身被标错。也不能把取数动作在当下发生，解释成旧决策当时的实收。

**修复验收。** 若 `mode` 描述数据范围，与分析命令统一判定历史边界。若用来描述“在线下载”，以不同字段区别实际抓取和历史样本性质。单测实时无界、只传结束、只传 as-of 和两者兼有。既有离线分析必须继续用冻结模式。

## 主审文件与未验证项

- **入口和运行路由。** 根 `__init__.py`、`__main__.py` 以及 `cli/{__init__,main,daily,index_context}.py`。看了单代码时段/引擎默认、实时与快照模式、可选参照、父预案历史接线、批量重试和错误隔离、退出码、帮助与回放/结算 CLI 调用。后台用户账户或真实当前行情供应商未调用。
- **简报、证据和历史。** `brief.py`、`brief_grouping.py`、`brief_reading.py`、`budget_reading.py`、`history.py`、`schemas/brief.py`。核对可见日历、原始观察引用、首屏折叠另保数法、旧窗口和数据修订、较早收据和配置变化、SQLite 登记/去重/读取与提示的观察语义。SQLite/文件系统跨资源崩溃的所有时序、所有真实旧版数据库迁移未穷举。后续第 05 批才独立核销与前向记账。
- **格式和发布。** `visualization/{__init__,brief_formatter,brief_text,chart_builder,report_formatter,report_index}.py`。核对条件价格精度、主备和跨周期证据措辞、Markdown/HTML/Plotly/SVG 的一致性、文件列表和内容、收据待完成标识、稳定目录和路径指针。已查两份实际 LIVE 旧档，一份旧引擎、一份经典引擎，均以原有业务摘要与发行收据散列完整读回。图表正向对照正确分离完成端点和后续暂定端点。不声明所有无发行收据的古老版本均已覆盖。
- **回归证据。** 八个定向文件 [119 项全部通过](04-regression.md)，[逐节点与实际内存回执](04-regression-receipt.json)不代替全量。另有 7 项独立反例，完整命令见本页与[归档和因果复现](04-causality-reproduction.md)。19 个文件中 15 个有已登记的定向执行证据，4 个是静态核对。
