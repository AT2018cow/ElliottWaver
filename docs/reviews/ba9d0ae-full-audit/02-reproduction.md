# 第二批独立复现和运行断点

基线源码与测试均未修改。每段 Python 可以按代码块序号抽取到临时目录。合成测试不当作真实市场或 LIVE 前向认证。

```bash
work=/tmp/elliottwaver-audit-ba9d0ae/b02
mkdir -p "$work"
doc=docs/reviews/ba9d0ae-full-audit/02-reproduction.md
# probe 取 1–5，按下文顺序
probe=1
awk -v n="$probe" '/^```python$/{count++; copy=(count==n);next} /^```$/{if(copy) exit} copy' "$doc" > "$work/probe.py"
env PYTHONPATH=tests PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  ARROW_DEFAULT_MEMORY_POOL=system MALLOC_ARENA_MAX=2 \
  timeout -k 5s 90s prlimit --as=1610612736:1610612736 -- .venv/bin/python "$work/probe.py"
```

## B02-02、B02-03 · 锚点实收与日周背景

不依赖价格源，用已完成周的最后一根原始日栏做唯一迟收变化。随后用有充分周线的另一组演示数据检查相同日栏的日期与精确时间。

```python
from datetime import timedelta

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.resample import weekly_bars
from elliottwaver.engine.indicators import calculate
from elliottwaver.engine.span_selector import select_anchor_details
from elliottwaver.engine.zigzag import extract
from elliottwaver.errors import InputError
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.service import AnalysisService, prepare_bundle

source = demo_bundle("AAPL")
original = tuple(b.model_copy(update={"observed_at": b.usable_at}) for b in source.bars)
source = MarketDataBundle.model_validate(
    source.model_copy(update={"bars": original, "raw_bars": original})
)
settings = Settings(
    analysis={"engine_profile": "classical_v1", "macro_scale": 0.35, "min_anchor_bars": 6},
    search={"max_expansions": 300},
)
market = source.as_of
week = weekly_bars(original, source.sessions)
zz = extract(week, calculate(week).atr, 0.35, source.instrument.tick_size)
req = AnalysisRequest(symbol="AAPL", as_of=market, evidence_as_of=market)
baseline = select_anchor_details(prepare_bundle(req, source), req, settings.analysis)[0]
anchor = next(a for a in reversed(baseline) if a.origin.startswith("MACRO"))
pivot = next(
    p for p in zz.confirmed
    if anchor.confirmed_at == p.confirmed_at
    and week[p.index].start_at <= anchor.at < week[p.index].end_at
)
conf_bar = next(b for b in week if b.bar_id == pivot.confirmed_bar_id)
i = next(i for i, b in enumerate(original) if b.end_at == conf_bar.end_at)
original = original[:i + 1]
market = original[-1].usable_at
source = MarketDataBundle.model_validate(source.model_copy(update={
    "bars": original, "raw_bars": original, "as_of": market,
    "provenance": source.provenance.model_copy(update={
        "basis_date": original[-1].session_date, "requested_end": original[-1].session_date
    }),
}))
req = AnalysisRequest(symbol="AAPL", as_of=market, evidence_as_of=market)
assert anchor in select_anchor_details(prepare_bundle(req, source), req, settings.analysis)[0]
late = market + timedelta(minutes=8)
delayed = (*original[:i], original[i].model_copy(update={"observed_at": late}), *original[i + 1:])
delayed_source = MarketDataBundle.model_validate(source.model_copy(update={"raw_bars": delayed}))
early = prepare_bundle(req, delayed_source)
assert original[i].start_at not in {b.start_at for b in early.raw_bars}
assert not any(
    a.at == anchor.at and a.confirmed_at == anchor.confirmed_at
    for a in select_anchor_details(early, req, settings.analysis)[0]
)
later_req = req.model_copy(update={"evidence_as_of": late})
later = AnalysisService(settings).analyze_with_context(
    later_req, prepare_bundle(later_req, delayed_source)
)
confirmed = next(a for a in later.anchors if a.at == anchor.at and a.origin == anchor.origin)
assert confirmed.confirmed_at == conf_bar.usable_at < late
print(
    "B02-02", confirmed.origin, "anchor", confirmed.at.isoformat(),
    "confirmed_at", confirmed.confirmed_at.isoformat(),
    "required original bar receipt", late.isoformat(),
)

long_week = demo_bundle("AAPL", timeframe="1w")
long_days = long_week.daily_context
source = MarketDataBundle(
    instrument=long_week.instrument, as_of=long_days[-1].usable_at, bars=long_days,
    raw_bars=long_days, sessions=long_week.sessions,
    provenance=long_week.provenance.model_copy(update={"basis_date": long_days[-1].session_date}),
)
anchor_bar = next(b for b in long_days[-60:] if b.start_at not in {w.start_at for w in long_week.bars})
req_none = AnalysisRequest(symbol="AAPL", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
req_date = req_none.model_copy(update={"anchor": anchor_bar.session_date})
req_time = req_none.model_copy(update={"anchor_at": anchor_bar.start_at})
for name, selected in (("date", req_date), ("timestamp", req_time)):
    main = build_brief(selected, source, settings, include_weekly=False, check_windows=False)
    print("B02-03", name, "with weekly disabled daily ok", main.result.status)
    try:
        combined = build_brief(selected, source, settings, include_weekly=True, check_windows=False)
    except InputError as exc:
        assert name == "timestamp" and "available bar start" in str(exc)
        print("B02-03 timestamp with weekly enabled:", type(exc).__name__, str(exc))
    else:
        assert name == "date" and combined.brief.weekly is not None
        print("B02-03 date with weekly enabled: daily and weekly generated")
```

实际输出

```text
B02-02 MACRO_LOW anchor 2024-12-16T14:30:00+00:00 confirmed_at 2024-12-27T21:00:00+00:00 required original bar receipt 2024-12-27T21:08:00+00:00
B02-03 date with weekly disabled daily ok UNCLEAR
B02-03 date with weekly enabled: daily and weekly generated
B02-03 timestamp with weekly disabled daily ok UNCLEAR
B02-03 timestamp with weekly enabled: InputError Explicit anchor timestamp must identify an available bar start
```

## B02-04、B02-05 · 缺证确认

第一个对照只改变请求层数。第二个模拟生产端状态摘要标错，从内存 JSON 执行真实模型读回，不修改快照、发行文件或摘要签名。

```python
import json

from test_engine import _triangle_child_fixture
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.hierarchical import has_verified_structure
from elliottwaver.engine.subwaves import certify_subwaves
from elliottwaver.engine.zigzag import ZigZagResult
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import WaveStructure
from elliottwaver.service import AnalysisService

bars, parent, inner, _ = _triangle_child_fixture("five_zigzags")
first = certify_subwaves(parent, [ZigZagResult(inner, None)], [2.4], 1, bars)
second = certify_subwaves(parent, [ZigZagResult(inner, None)], [2.4], 2, bars)
assert {e.pattern for e in first.evidence} == {"ZIGZAG_ABC"}
assert (first.fit, second.fit, first.status, second.status) == (1., 1., "VERIFIED", "VERIFIED")
assert all(row.depth == 2 and "深度2" not in row.reason for row in second.evidence)
print("B02-04 single finer scale 2.4, requests 1 and 2:",
      [(report.status, report.depth, report.fit, sorted({x.depth for x in report.evidence}))
       for report in (first, second)])

source = demo_bundle("AAPL")
settings = Settings(analysis={"engine_profile": "classical_v1", "top_k": 20},
                    search={"max_expansions": 2000})
result = AnalysisService(settings).analyze_bundle(
    AnalysisRequest(symbol="AAPL", as_of=source.as_of, mode="FROZEN_DATA_REPLAY"), source)
candidate = next(
    row for row in result.scenarios
    if row.pattern_type == "IMPULSE" and row.stage == "COMPLETE"
    and row.structure.status == "PENDING" and len(row.structure.nodes) == 1
)
tree = candidate.structure
assert not has_verified_structure(tree, 2, classical=True)
# Simulate a faulty producer assigning the wrong summarizing status. Nothing
# about the raw structure/evidence is replaced or added.
payload = tree.model_dump(mode="json")
for entry in (payload, payload["nodes"][0]):
    entry.update(status="VERIFIED", requested_depth=2, verified_depth=2)
restored = WaveStructure.model_validate_json(json.dumps(payload))
assert has_verified_structure(restored, 2, classical=True)
assert len(restored.nodes) == 1
assert all(leg.status == "PENDING" and not leg.child_node_id
           for leg in restored.nodes[0].child_links)
print("B02-05 improperly summarized proof accepts requested/verified depth:",
      restored.requested_depth, restored.verified_depth,
      "nodes", len(restored.nodes), "pending children", len(restored.nodes[0].child_links))
```

实际输出

```text
B02-04 single finer scale 2.4, requests 1 and 2: [('VERIFIED', 1, 1.0, [1]), ('VERIFIED', 2, 1.0, [2])]
B02-05 improperly summarized proof accepts requested/verified depth: 2 2 nodes 1 pending children 5
```

## B02-06 · 集合竞价的合法稀疏栏

真实交易日历与本项目登记的 Sina 稀疏规则，价格为合成固定值。检查价格聚合器与关联完整性闸对同一组输入的不同结论。

```python
from datetime import date
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import background_bundle, intraday_windows, SINA_AUCTION_PROFILE
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.router import route_symbol
from elliottwaver.engine.intraday_link import _intraday_rows
from elliottwaver.engine.period_evidence import period_price_proof
from elliottwaver.schemas.market import Bar, MarketDataBundle, Provenance

inst = route_symbol("600519.SH")
day = date(2024, 6, 3)
cal = load_calendar(inst, day, day)
session = cal.session(day)
bars = tuple(
    Bar(start_at=a, end_at=b, session_date=day, observed_at=b,
        open=100., high=101., low=99., close=100., volume=1.)
    for a,b in intraday_windows(session, 1, auction_sparse=True)
)
meta = Provenance(
    provider="sina", feed="sina", adjustment="none", price_coordinate_id="fixture",
    basis_date=day, session_profile=SINA_AUCTION_PROFILE, calendar_version=cal.version,
    fetched_at=session.close_at, requested_start=day, requested_end=day
)
child = MarketDataBundle(
    instrument=inst, as_of=session.close_at, timeframe="1m",
    bars=bars, raw_bars=bars, sessions=(day,), provenance=meta,
    expected_bar_starts=tuple(b.start_at for b in bars)
)
parent = background_bundle(child, "5m", as_of=child.as_of)
assert len(child.bars) == 238 and len(parent.bars) == 48
assert not missing_intervals(child) and not missing_intervals(parent)
row = _intraday_rows(parent, child)
assert row(len(parent.bars) - 2) and not row(len(parent.bars) - 1)
idx = len(parent.bars) - 1
parent_tail = parent.bars[idx]
correct_group = tuple(
    i for i, b in enumerate(bars) if parent_tail.start_at <= b.start_at < parent_tail.end_at
)
slots = [bars[i].start_at.astimezone(ZoneInfo(inst.timezone)).strftime("%H:%M")
         for i in correct_group]
assert slots == ["14:55", "14:56", "14:59"] and parent_tail.volume == 3
good = period_price_proof(parent, child, idx, correct_group, aligned=child.bars,
                          scale=1., as_of=child.as_of, live=True)
bad = period_price_proof(parent, child, idx, row(idx), aligned=child.bars,
                         scale=1., as_of=child.as_of, live=True)
assert good == (None, session.close_at) and bad == ("INCOMPLETE_DATA", None)
print("B02-06 complete Sina sparse slots", slots, "child/parent", len(child.bars),len(parent.bars),
      "previous proof rows",len(row(idx-1)), "auction proof rows",len(row(idx)), bad)
```

实际输出

```text
B02-06 complete Sina sparse slots ['14:55', '14:56', '14:59'] child/parent 238 48 previous proof rows 5 auction proof rows 0 ('INCOMPLETE_DATA', None)
```

## 普通推动浪独立穷举

相同小域上，直接枚举时间递增的六元组合，用 Fraction 按每浪实际起价手算。预期不调用生产硬规则。上/下向、三档跨度、精确/非精确起点，共 720 格。输出的 24 条是格内路径总和，不是 24 组独立市场证据。

```python
"""Finite-domain reference, no production rule, pruning or score calls."""
from fractions import Fraction as F
from itertools import combinations, pairwise
from random import Random

from conftest import make_bar
from elliottwaver.config import SearchConfig
from elliottwaver.engine.matcher import search
from elliottwaver.engine.zigzag import extract

rng = Random(761903)
target_cases = (
    (180, 100, 160, 150, 220, 171, 270, 165),
    (190, 100, 140, 130, 162, 148, 182, 145),
    (190, 100, 140, 125, 150, 145, 173.99, 137),
    (190, 100, 140, 125, 150, 145, 174.00, 137),
    (190, 100, 140, 125, 150, 145, 174.01, 137),
)
random_tapes = []
for _ in range(55):
    count = rng.choice((9, 10, 11, 12, 13))
    random_tapes.append(tuple(
        rng.randint(145, 195) if i % 2 == 0 else rng.randint(90, 141)
        for i in range(count)
    ))

def ordinary(physical, indices):
    direction = 1 if indices[0] % 2 else -1
    p = tuple(physical[i] for i in indices)
    q = tuple(direction * price for price in p)
    if not all((b - a) * (-1) ** leg > 0 for leg, (a,b) in enumerate(pairwise(q))):
        return False
    bounds = tuple(
        min(direction * value for value in physical[indices[i - 1] + 1:indices[i] + 1])
        for i in (2, 4)
    )
    if not (q[3] > q[1] and q[5] > q[3] and bounds[0] > q[0] and bounds[1] > q[1]):
        return False
    rates = tuple((q[i] - q[i-1])/p[i-1] for i in (1, 3, 5))
    return rates[1] >= min(rates[0], rates[2])

def test_tape(tape, mirror, bridge, exact, beam):
    # Build the graph by combining fixed chronological choices. Strict alternation
    # at >= 1 quote-unit forces each prior pivot to confirm on the next row.
    physical = tuple(400 - F(str(p)) if mirror else F(str(p)) for p in tape)
    bars = tuple(make_bar(i, float(p)) for i, p in enumerate(physical))
    cutoff = bars[-1].usable_at
    z = extract(bars, (1.0,) * len(bars), 1)
    confirmed = range(1, len(tape) - 1)  # anchor excludes the seeds
    assert tuple(z.confirmed[i].index for i in confirmed) == tuple(confirmed)
    assert z.tip.index == len(tape) - 1 and z.confirmed[0].state == "SEED"
    # Under the chosen single-scale input the orthodox pool can use any
    # directional edge spanning <= bridge distinct pivot positions.
    # A terminal knot also must be in the last bridge positions and oppose tip.
    # The backbone's terminal knot already satisfies this orthodox restriction.
    expected = {
        ix for ix in combinations(confirmed, 6)
        if (
            (not exact or ix[0] == 1)
            and all((b-a) % 2 and b-a <= bridge for a,b in pairwise(ix))
            and len(tape) - 1 - ix[-1] in range(1, bridge + 1, 2)
            and ordinary(physical if not mirror else tuple(400-p for p in physical), ix)
        )
    } if not mirror else {
        ix for ix in combinations(confirmed, 6)
        if (
            (not exact or ix[0] == 1)
            and all((b-a) % 2 and b-a <= bridge for a,b in pairwise(ix))
            and len(tape) - 1 - ix[-1] in range(1, bridge + 1, 2)
            and ordinary_mirror(physical, ix)
        )
    }
    rows, work = search(
        bars, (z,), (bars[1].start_at,),
        SearchConfig(max_expansions=12000, beam_width=beam, max_bridge_intervals=bridge),
        exact_anchor=exact, advanced=True, classical_as_of=cutoff,
    )
    actual = {
        tuple(p.index for p in row.points) for row in rows
        if row.template.name == "IMPULSE" and row.stage == "COMPLETE" and row.variant is None
    }
    assert not work.truncated
    assert actual == expected, (tape, mirror, bridge, exact, beam, expected, actual)
    return len(actual)

def ordinary_mirror(physical, indices):
    # Use a sign-reflected ruler, but retain the quoted positive denominators.
    p = tuple(physical[i] for i in indices)
    s = -1 if indices[0] % 2 else 1
    q = tuple(s * price for price in p)
    return (
        all((b-a)*(-1)**j > 0 for j,(a,b) in enumerate(pairwise(q)))
        and q[3] > q[1] and q[5] > q[3]
        and min(s*x for x in physical[indices[1]+1:indices[2]+1]) > q[0]
        and min(s*x for x in physical[indices[3]+1:indices[4]+1]) > q[1]
        and (q[3]-q[2])/p[2] >= min((q[1]-q[0])/p[0], (q[5]-q[4])/p[4])
    )

cases = [test_tape(target, False, 5, True, 1) for target in target_cases]
assert cases == [0,1,1,1,0], cases
print("Independent point/percentage disagreement, cap below/equal/above:", cases)
checks = [
    test_tape(tape, mirror, bridge, exact, (1 if exact else 128))
    for tape in (*target_cases, *random_tapes)
    for mirror in (False, True)
    for bridge in (3, 5, 7)
    for exact in (False, True)
]
print("Exhaustive domain comparisons:", len(checks), "admitted ordinary impulse paths:", sum(checks))
```

实际输出

```text
Independent point/percentage disagreement, cap below/equal/above: [0, 1, 1, 1, 0]
Exhaustive domain comparisons: 720 admitted ordinary impulse paths: 24
```

## B02-07 · 缺失 W4 栏时的影线重叠

实际 ZigZag 与不受搜索上限截断的根候选给出同一组六点。通过只在对照中补入内容相容的缺栏，可独立算出另一个影线重叠结果。这个反例不把硬规则待证误当成通过。

```python
from conftest import make_bar
from elliottwaver.config import SearchConfig
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.quality import missing_intervals, proof_gap_times
from elliottwaver.engine.classical_guidance import build_classical_guidance
from elliottwaver.engine.matcher import search
from elliottwaver.engine.zigzag import extract
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.wave import ScoreBreakdown, WaveLabel, WaveScenario

tape = [110, 100, 150, 128, 135, 140, 146, 157, 166, 161, 154, 151, 151.5, 171, 155]
full = tuple(make_bar(i, x, low=149 if i == 10 else None) for i,x in enumerate(tape))
rows = full[:10] + full[11:]
base = demo_bundle("AAPL")
bundle = MarketDataBundle(
    instrument=base.instrument, bars=rows, raw_bars=rows, as_of=rows[-1].usable_at,
    sessions=tuple(bar.session_date for bar in full),
    provenance=base.provenance.model_copy(update={"basis_date":rows[-1].session_date}),
)
assert missing_intervals(bundle) == (full[10].session_date,)
zig = extract(rows, (1.0,) * len(rows), 1)
candidates, work = search(
    rows, (zig,), (rows[1].start_at,), SearchConfig(max_expansions=10_000, beam_width=2),
    exact_anchor=True, advanced=True, classical_as_of=bundle.as_of,
    evidence_bars=rows, gaps=proof_gap_times(bundle),
)
candidate = next(
    c for c in candidates if c.stage=="COMPLETE" and c.template.name=="DIAGONAL"
    and tuple(p.price for p in c.points)==(100,150,128,166,151,171)
)
assert not work.truncated
rules = {rule.rule_id:rule.status for rule in candidate.rules}
assert (rules["SEGMENT_EXTREMA_4"],rules["W4_NO_FULL_RETRACE"])==("PENDING","PENDING")
scenario = WaveScenario(
    scenario_id=candidate.key, name="synthetic", pattern_type=candidate.template.name,
    pattern_direction="UP", stage=candidate.stage, next_leg_bias="UNKNOWN",
    completed_waves=tuple(WaveLabel(label=label,pivot=p)
                          for label,p in zip(candidate.template.labels,candidate.points)),
    developing_tip=candidate.tip, rules=candidate.rules,
    score=ScoreBreakdown(quality_score=0,fit_score=0,coverage=0,evidence=()),
)
g = build_classical_guidance(scenario,bundle,as_of=bundle.as_of)
values = [(r.method,r.status,r.value) for r in g.observations if r.clause=="G02"]
assert ("diagonal_overlap_wick","OBSERVED",1.) in values
assert (min(b.low for b in full[9:12])-150)==-1
print("B02-07 parent W4 gap", missing_intervals(bundle), "hard rules",
      {key:rules[key] for key in ("SEGMENT_EXTREMA_4","W4_NO_FULL_RETRACE")},
      "G02",values,"one compatible full-path wick would be",min(b.low for b in full[9:12])-150)
```

```text
B02-07 parent W4 gap (datetime.date(2024, 1, 11),) hard rules {'SEGMENT_EXTREMA_4': 'PENDING', 'W4_NO_FULL_RETRACE': 'PENDING'} G02 [('diagonal_overlap_endpoint', 'OBSERVED', 1.0), ('diagonal_overlap_wick', 'OBSERVED', 1.0)] one compatible full-path wick would be -1.0
```

## 基线回归断点

按根搜索、递归证明、跨周期三组串行运行。每组的输出单独保存，不把已完成组重复计数。这些已结束的第二批定向回归用独立的 1.5 GiB 进程**虚拟地址空间**上限、单线程与外部时限。它不是实际内存限制。后续全量测试和重型回放按[新的资源基线](README.md#本机重任务资源基线)执行。

```bash
work=/tmp/elliottwaver-audit-ba9d0ae/b02
mkdir -p "$work"
run_suite() {
  local part="$1" deadline="$2"
  shift 2
  env PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    ARROW_DEFAULT_MEMORY_POOL=system MALLOC_ARENA_MAX=2 \
    MPLCONFIGDIR=/tmp/elliottwaver-audit-ba9d0ae/mpl \
    timeout -k 5s "$deadline" /usr/bin/time -v prlimit --as=1610612736:1610612736 -- \
    .venv/bin/python -m pytest -q -p no:cacheprovider -m 'not network' \
    --basetemp="$work/$part-tmp" "$@" > "$work/$part-regression.log" 2>&1
}
run_suite root 150s tests/test_{exhaustive_search,root_rule_deferral,root_frontier,root_retention,search_facts,proof_frontier}.py
run_suite proof 180s tests/test_{compound_capacity,interval_memo,classical_proof_assembly,classical_root_interval_parity,classical_review_regressions,classical_intrabar_ambiguity,classical_live_evidence,scoring_draft}.py
run_suite links 150s tests/test_{hierarchical_engine,intraday_proof_memo,classical_degree,classical_nested_triangles,period_triangle_subdivision,period_triangle_roles}.py
```


根搜索 86 项通过，5.60 秒，峰值 RSS 164,732 KiB。递归证明 103 项通过，139.23 秒，峰值 RSS 352,964 KiB。上面的跨周期普通入口在 150 秒以退出码 124 中断，标准输出的圆点不作为通过回执。随后用下方入口重跑，185 秒时退出码 124，已经写盘 90 个通过节点。第二次只选剩余 3 个参数化节点，41.78 秒通过，进程峰值 RSS 431,364 KiB，退出码 0。两次的节点回执与收集顺序完全一致，共 93 个无重复通过。两组正常退出与节点回执合计 282 个定向用例，未替代全量测试。

[跨周期节点回执](02-links-receipt.json)保留套件及事件 SHA-256、源码/测试输入指纹、每次退出与确切通过节点。续跑代码复用基线仓库的节点阶段记账，第二次不会重跑已完成节点。以下两个有相同输出目录的命令只能串行。本段记录已完成的历史尝试，后续重步骤按审查总表限定实际内存。

```python
import fcntl
from pathlib import Path
from sys import argv

import pytest
from elliottwaver.util import atomic_write, canonical_json
from scripts.verify_search_usability_offline import _Ledger, _identity, _outcomes

root = Path(argv[1])
root.mkdir(parents=True, exist_ok=True)
tests = ("hierarchical_engine", "intraday_proof_memo", "classical_degree",
         "classical_nested_triangles", "period_triangle_subdivision", "period_triangle_roles")
base = _identity()
with (root / "suite.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    attempt = root / f"attempt-{len(tuple(root.glob('attempt-*'))) + 1:04d}"
    attempt.mkdir()
    plugin = _Ledger(root, attempt, base, int(argv[2]), False)
    result = pytest.main(
        ["-q", "-p", "no:cacheprovider", "-m", "not network", "--basetemp",
         str(attempt / "temp"), *(f"tests/test_{file}.py" for file in tests)],
        plugins=[plugin],
    )
    assert base == _identity() and plugin.known is not None
    outcomes = _outcomes(root, plugin.known)
    passed = sum(value == "PASSED" for value in outcomes.values())
    total = len(plugin.known["nodes"])
    summary = dict(total=total, passed=passed, complete=passed==total, result=int(result))
    atomic_write(attempt / "summary.json", canonical_json(summary))
    print(summary)
    raise SystemExit(int(result))
```

```bash
work=/tmp/elliottwaver-audit-ba9d0ae/b02
doc=docs/reviews/ba9d0ae-full-audit/02-reproduction.md
mkdir -p "$work"
awk '/^```python$/{count++; copy=(count==6);next} /^```$/{if(copy) exit} copy' "$doc" > "$work/links-ledger.py"
run_links() {
  env PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 ARROW_DEFAULT_MEMORY_POOL=system MALLOC_ARENA_MAX=2 \
    MPLCONFIGDIR=/tmp/elliottwaver-audit-ba9d0ae/mpl \
    timeout -k 5s "$1" /usr/bin/time -v prlimit --as=1610612736:1610612736 -- \
    .venv/bin/python "$work/links-ledger.py" "$work/links" 93 > "$work/$2" 2>&1
}
run_links 185s links-ledger.log
run_links 340s links-ledger-2.log
```
