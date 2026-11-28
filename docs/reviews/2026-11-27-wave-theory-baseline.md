# v0.8.0 经典波浪规则开发基线

2026-11-27 在发布标签 `v0.8.0` 上复核。首轮全量为 **744 passed**。第二轮以第 12 版明确条件后，重新执行引擎、亚型、穷举、决策变更和指数预案七个文件，**206 passed**。B9–B15 来自第二轮，分别核对端点规则、父级匹配和拐点提取。下列检查为下一版建立反例、对照和真实历史基线。[开发方案](../ELLIOTT_WAVE_THEORY_COMPLETION_PLAN.md) · [覆盖台账](../protocols/elliott-wave-theory-coverage.md) · [下一版精确预期](../protocols/elliott-wave-engine-contract.md)

## 定向检查

使用从左至右等间隔的合成 K 线，最小报价单位为 0.01。除 B8 单列的下影线外，每根 OHLC 同价。B1–B5 固定已确认拐点以隔离模板与区间搜索，这些样例只核对所测层。下一版的形态认证还须通过真实提取和完整子浪证明。B6 直接调用服务使用的投射函数。B7 对照文档、配置与代码。B8 单独检查父腿剪枝与真实影线失效。

| ID | 输入 | 实际结果 | 对下一版的意义 |
| --- | --- | --- | --- |
| B1 | 楔形端点 `100,130,112,154,119,171` | 增强分派得到 `EXPANDING_DIAGONAL`，唯一失败项却是 `DIAGONAL_SHAPE`。同横坐标轨宽从 30 扩到 55.5。 | 几何识别与规则裁决会互相抵消。增加扩散正例和短浪 3、交叉轨道反例。 |
| B2 | 收缩楔形 `100,150,128,166,145`，末点分别为 `165.99` 和 `166.01` | 两例均被命名为收缩楔形。差一档未越浪 3 的仅失败于 `W5_PROGRESS`，越过一档的通过全部端点规则。 | 楔形角色、几何和罕见截短须可共存。真实子结构另行验证。 |
| B3 | WXY 端点 `100,130,124,145` | X 回撤 6，阈值为 15。双锯齿仅失败于 `X_RETRACE`。相同端点进入双重三浪分支没有端点失败。 | 20% 与 50% 的区别是已复现的程序行为。需校订这个数值的出处，同时验证 W、X、Y 的实际内部组成。 |
| B4 | 平台 `100,140,98,127` 与 `100,140,96,127` | 前者 B 越出起点相当于 A 长的 5%，未获亚型，C 为 127，低于 130 的 `C_NEAR_A` 门槛。后者超出 10%，获 `RUNNING_FLAT`，通过端点检查。 | 两例具有相同的 B/C 相对位置，项目阈值足以决定去留。判定合法性与显著程度需要各自的证据。 |
| B5 | 普通推动 `100,125,113,152,135,149`，同一组已确认点、同一截止 | 增强顶层枚举 `TRUNCATED_FIFTH` 并通过端点规则。限定模板为普通推动的 `match_interval` 却返回 `REJECTED / ALL_ALLOWED_STRUCTURES_FAILED`，失败项为 `W5_PROGRESS`。 | 顶层与子区间使用不同的亚型枚举。统一解释后，再以内部五浪作真实正反例。 |
| B6 | 收敛三角形 `100,130,110,126,114,120`，完整态、ATR 为 1 | 端点规则无失败。`project_with_gates` 返回 5 个 `fibonacci_retracement` 价格区，唯一条件为 120 的 `STAGE_EXIT`。没有传入父趋势。 | 应能按父级与突破证据形成三角形专属预案，也应能表达方向未定。该例确认了通用分支的实际效果。 |
| B7 | 对照默认配置、增强夹具、手册“多浪级增强模式”和“分析结果”章节 | 默认 `classic_v4`、子浪深度 0，增强样例为 `hierarchical_v1`、深度 1。手册一处说明已支持顺势平台、截短等亚型，另一处将其并列为未覆盖。 | 范围必须按版本、入口和证明深度核对。下一版统一规则后更新手册、状态页和默认示例。 |
| B8 | 父推动端点 `100,120,110,150,137,163`。浪 4 内部为 `150,140,152,137`，另用 B=150 作对照。 | B=152 的子平台按端点获 `EXPANDED_FLAT` 且无失败。父级仅失败于 `SEGMENT_EXTREMA_4`，搜索提前拒绝该边。B=150 时子平台与父端点均通过。再给内栏加入 119 的下影线，父级另报 `W4_NO_OVERLAP`。 | 允许有证据的内部 B 越过父腿起点，同时保留浪 4 不进入浪 1 的独立影线约束。 |
| B9 | 收缩楔形 `100,150,113,162,151,166` 与 `100,144,110,157,133,162` | 第一例唯一失败为 `W4_OVERLAP`。第二例轨宽收缩、端点规则均通过，但因第 3 浪长度 47 大于第 1 浪的 44，没有返回收缩标签。 | 两项在第 12 版属于常见特征，分别测标签与合法性。 |
| B10 | 锯齿 `100,120,108,119/120` 与 `100,120,100/99.99,121` | 前两例都因 `C_PROGRESS` 被拒。后两例都因 `W2_OR_B_ORIGIN` 被拒。 | C 的推进强指引与例外用完整 5-3-5 验收。把 B 的恰触和真越界按精确规则区分。 |
| B11 | 平台 `100,140,104/104.01,140`，`100,140,98/97.99,141`，以及 `100,140,99.99,140` | 90% 端点通过，略低于 90% 失败。B 恰 105% 与过 105% 都叫扩散。最后一例 C=A、B 稍过 A 起点，未获顺势标签。 | 保留已有 90% 边界，补上严格 105% 和顺势的 100%、C 终点比较。 |
| B12 | 扩散的 B/C/D 各自比较 150% 与越界。另测收敛的 `100,130,110,126,114,E`，E 为 124、126、126.01。 | 扩散样例的三个越界均被接纳。收敛 E=124 通过，后两例同报 `TRIANGLE_SHAPE`。 | 分设扩散比例边界。收敛的 E 可到达 C，超过 C 失效，并与穿越 A–C 线分开。 |
| B13 | 确认点位于 50–70 的一个楔形，两组 ABC 各给它 A、C 角色。用另一跨度 45 栏的 ABC 使父子均落在 Minor。 | 单独给某个 ABC 时，两个角色都可得 `VERIFIED / EXACT_LEG`。同时给 A、C 时只返回一条（下列命令保留 A）。父子都在 Minor 时父关联变 `UNKNOWN`。 | 多个实际可行的父级都应进入结构验证。相对级别不应被跨度分桶拒绝。 |
| B14 | `100,120,110,150,140,152,137,163,142`，分别以 7、11 为 ZigZag 阈值 | 阈值为 7 时确认 150、152。阈值为 11 时只保留 152。 | 支持正统点需补候选发现再改父腿剪枝。不能要求正统点和子结构出自单个粗尺度。 |
| B15 | 现有 `test_triangle_e_leg_accepts_flat_and_marks_nested_triangle_provisional` | 该用例在第二轮通过，并显式断言 E 内的平台父位是 `VERIFIED`、E 内三角形父位为 `PROVISIONAL`。增强层级的收敛分派亦把 `FLAT` 列为复杂腿。 | 这是现行项目口径的回归。按第 12 版修改为多重锯齿或有证的内嵌三角形，并保留第 12 版的复杂腿数量约束。 |

代码位置见[亚型和硬规则](../../src/elliottwaver/engine/rules.py)、[顶层匹配](../../src/elliottwaver/engine/matcher.py)、[区间认证](../../src/elliottwaver/engine/hierarchical.py)、[目标分派](../../src/elliottwaver/engine/projector.py)、[默认配置](../../src/elliottwaver/config.py)、[增强配置](../../config.advanced.example.yaml)、[用户手册](../USER_GUIDE.md)和[实现状态](../IMPLEMENTATION_STATUS.md)。

在仓库根目录可复现 B1–B6 和 B8。测试夹具提供 K 线、时间与拐点，预期值见上表。

```bash
PYTHONPATH=tests .venv/bin/python - <<'PY'
from conftest import make_pivots
from elliottwaver.engine.hierarchical import match_interval
from elliottwaver.engine.matcher import Candidate, SearchBudget, _valid_edge, _variants
from elliottwaver.engine.projector import project_with_gates
from elliottwaver.engine.rules import check_pattern, classify_variant
from elliottwaver.engine.templates import DIAGONAL, FLAT, IMPULSE, TRIANGLE, WXY
from elliottwaver.engine.zigzag import ZigZagResult

cases = [
    (DIAGONAL, [100, 130, 112, 154, 119, 171]),
    (DIAGONAL, [100, 150, 128, 166, 145, 165.99]),
    (DIAGONAL, [100, 150, 128, 166, 145, 166.01]),
    (WXY, [100, 130, 124, 145]),
    (FLAT, [100, 140, 98, 127]),
    (FLAT, [100, 140, 96, 127]),
    (IMPULSE, [100, 125, 113, 152, 135, 149]),
    (TRIANGLE, [100, 130, 110, 126, 114, 120]),
]
for template, prices in cases:
    bars, points = make_pivots(prices)
    cutoff = bars[-1].end_at
    for variant in _variants(template, points, bars, 1, "COMPLETE", 0.01, True):
        rules = check_pattern(template.name, points, bars, 1, developing=False, variant=variant)
        failures = [(r.rule_id, r.observed, r.boundary) for r in rules if r.status == "FAIL"]
        print(template.name, prices, variant, failures)
        if template == IMPULSE:
            result = match_interval(
                points[0], points[-1], ("IMPULSE",), bars, [ZigZagResult(points, None)],
                as_of=cutoff, depth=1, budget=SearchBudget(200),
            )
            print(result.status, result.reason_code, result.failed_rule_ids)
        if template == TRIANGLE:
            candidate = Candidate(template, points, points[-1], 1, "COMPLETE", rules, (1.4,))
            result = project_with_gates(candidate, bars, 1.0, "fixture", cutoff, 0.01)
            print([z.methods for z in result.zones], [(q.role, q.condition.price) for q in result.conditions])

for b_peak in (150, 152):
    bars, points = make_pivots([100, 120, 110, 150, 140, b_peak, 137, 163])
    child = points[3:7]
    parent = tuple(points[i] for i in (0, 1, 2, 3, 6, 7))
    variant = classify_variant("FLAT", child, bars, -1, 0.01)
    flat = check_pattern("FLAT", child, bars, -1, developing=False, variant=variant)
    impulse = check_pattern("IMPULSE", parent, bars, 1, developing=False)
    edge = _valid_edge(points[3], points[6], bars, {}, SearchBudget(200), True)
    print(b_peak, variant, edge, [r.rule_id for r in (*flat, *impulse) if r.status == "FAIL"])
    if b_peak == 152:
        bars[4] = bars[4].model_copy(update={"low": 119})
        impulse = check_pattern("IMPULSE", parent, bars, 1, developing=False)
        print([r.rule_id for r in impulse if r.status == "FAIL"])
PY
```

在仓库根目录可复现 B9–B15。B13 单测父位分派，B14 单测拐点提取。二者都需在开发阶段另加真实搜索和报告的完整用例。

```bash
PYTHONPATH=tests .venv/bin/python - <<'PY'
from conftest import make_bar, make_pivots
from elliottwaver.engine.matcher import Candidate
from elliottwaver.engine.parents import attach_parent_context
from elliottwaver.engine.rules import check_pattern, classify_variant
from elliottwaver.engine.templates import DIAGONAL, ZIGZAG
from elliottwaver.engine.zigzag import extract

fixtures = {
    "DIAGONAL": ([100, 150, 113, 162, 151, 166], [100, 144, 110, 157, 133, 162]),
    "ZIGZAG_ABC": (
        [100, 120, 108, 119], [100, 120, 108, 120],
        [100, 120, 100, 121], [100, 120, 99.99, 121],
    ),
    "FLAT": (
        [100, 140, 104, 140], [100, 140, 104.01, 140],
        [100, 140, 98, 141], [100, 140, 97.99, 141], [100, 140, 99.99, 140],
    ),
    "TRIANGLE": (
        [100, 120, 88, 128, 84, 132], [100, 120, 90, 128, 84, 132],
        [100, 120, 96, 132, 91, 138], [100, 120, 96, 132.01, 91, 138],
        [100, 120, 96, 126, 81, 133], [100, 120, 96, 126, 80.99, 133],
        [100, 130, 110, 126, 114, 124], [100, 130, 110, 126, 114, 126],
        [100, 130, 110, 126, 114, 126.01],
    ),
}
for pattern, cases in fixtures.items():
    for prices in cases:
        bars, points = make_pivots(prices)
        variant = classify_variant(pattern, points, bars, 1, 0.01)
        rules = check_pattern(pattern, points, bars, 1, developing=False, variant=variant)
        print(pattern, prices, variant, [r.rule_id for r in rules if r.status == "FAIL"])

def candidate(template, indices, prices):
    _, pivots = make_pivots(prices)
    points = []
    for pivot, index in zip(pivots, indices, strict=True):
        bar = make_bar(index, pivot.price)
        points.append(pivot.model_copy(update={
            "index": index, "extreme_bar_id": bar.bar_id,
            "extreme_at": bar.start_at, "confirmed_at": bar.end_at,
        }))
    return Candidate(template, tuple(points), points[-1], 1, "COMPLETE", (), (1.4,))

child = candidate(DIAGONAL, [50, 54, 58, 62, 66, 70], [100, 120, 110, 126, 118, 130])
parent_a = candidate(ZIGZAG, [50, 70, 94, 130], [100, 130, 113, 160])
parent_c = candidate(ZIGZAG, [0, 30, 50, 70], [65, 108, 100, 130])
short = candidate(ZIGZAG, [50, 70, 82, 95], [100, 130, 113, 160])
for group in ([parent_a], [parent_c], [parent_a, parent_c], [short]):
    link = attach_parent_context([child, *group], "1d")[child.key]
    print(link.status, link.relation, link.wave_label, link.parent_degree)

bars, _ = make_pivots([100, 120, 110, 150, 140, 152, 137, 163, 142])
for threshold in (7, 11):
    pivots = extract(bars, [threshold] * len(bars), 1.0)
    print(threshold, [(point.index, point.price) for point in pivots.confirmed])
PY
.venv/bin/python -m pytest -q tests/test_engine.py \
    -k test_triangle_e_leg_accepts_flat_and_marks_nested_triangle_provisional
```

## 真实指数快照与正式入口

分别在空的临时工作目录运行，复制单份源快照到临时 `.cache/elliottwaver/snapshots/`，使用实际安装的 CLI。默认配置与 `config.advanced.example.yaml` 各运行一次。下表列出快照中原始保存的栏数和简报的状态/卡片数，未开启 `--allow-gaps`。日线快照包含可用于周线汇总的历史。

| 指数、来源、周期 | 源快照 ID | 栏数 | 默认 | 增强 |
| --- | --- | ---: | --- | --- |
| 科创 50，Sina 日线 | `386e1f23af90a90e5d4dfddfc8b496d33f5fe32f876a8d1b495d2775d04d0242` | 1,213 | OK / 3 | OK / 3 |
| 科创 50，Tencent 15 分钟 | `7b13c70e66bc4d703fa164ae525e366c3f02cb9fcc9a4f6eac8da425fe7209e1` | 2,000 | OK / 1 | OK / 3 |
| SPX，Yahoo 日线背景转存 | `eb78a2caba3a47f9db7a3881ad72be1ca765adc0c06f101c01148b2580a1a9e7` | 500 | UNCLEAR / 3 | OK / 3 |
| SPX，Yahoo 15 分钟 | `c60241486915f386c6095f0ccc475f27fa2fcecd11c50e844c9bfe2e522c6aee` | 1,554 | INSUFFICIENT_DATA / 0 | INSUFFICIENT_DATA / 0 |

这四项都标作 `FROZEN_DATA_REPLAY`。SPX 分钟严格模式两次均记录 `UNKNOWN_SESSION_GAPS`，CLI 退出码为 3。额外对同一 SPX 分钟源快照显式启用 `--allow-gaps` 时，默认和增强均为 `OK`，分别给 2 和 3 张卡，两者都保留 `ALLOWED_GAPS`。科创 50 日线两次的周线部分均为 `OK`。卡片数是实际入口表现，哪一张历史图应如何数浪仍需要独立标注。

本机科创 50 两份源快照在 `.cache/elliottwaver`，SPX 分钟在 `.cache/yahoo-test`，SPX 派生日线在 `reports/index-execution-validation/2026-11-25-spx-spy-v1/cache`。核对使用源快照 ID。简报可能按分析时点派生独立的 `input_snapshot_id`。[SPX 来源及转存说明](2026-11-25-single-index-trading-batch-d.md) · [产物目录说明](../../reports/README.md)

以下示例复现第一行，替换源目录、ID、指数和周期即可复现其余行。在隔离目录内添加 `--config "$repo/config.advanced.example.yaml"` 可复现增强列。

```bash
repo=$PWD
case_dir=$(mktemp -d)
source_id=386e1f23af90a90e5d4dfddfc8b496d33f5fe32f876a8d1b495d2775d04d0242
mkdir -p "$case_dir/.cache/elliottwaver/snapshots"
cp -R "$repo/.cache/elliottwaver/snapshots/$source_id" "$case_dir/.cache/elliottwaver/snapshots/"
(
    cd "$case_dir" || exit 1
    "$repo/.venv/bin/elliottwaver" brief 000688.SH --offline --snapshot "$source_id" \
        --timeframe 1d --format json --json
)
```

既有引擎验收覆盖候选召回、浪 3 百分比、波段影线、部分子浪深度、换窗及日周关系。此次发现的差异可与这些已验证能力同时存在。新版本应复用既有测试，并为新主张提供独立预期、正式入口和因果时序证据。[既有规则复验](2026-11-20-elliott-rule-conformance.md) · [多浪级修复复验](2026-11-21-wave-engine-followup-repair.md)
