# 第三批 · 盘中证据、参照时钟和预测模型输入复现

命令从仓库根目录运行。使用合成数据和隔离的临时注册表，不写原有快照、业务历史或任何模型登记。对照代码自身断言实际输出。第一段约 2.77 秒，峰值进程 RSS 166,676 KiB。第二段约 1.35 秒，149,596 KiB。

```bash
work=/tmp/elliottwaver-audit-ba9d0ae/b03
doc=docs/reviews/ba9d0ae-full-audit/03-context-reproduction.md
mkdir -p "$work"
# probe 选 1 或 2
probe=1
awk -v n="$probe" '/^```python$/{count++; copy=(count==n);next} /^```$/{if(copy) exit} copy' \
    "$doc" > "$work/context-or-model.py"
env PYTHONPATH=tests PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  MKL_NUM_THREADS=1 MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system \
  timeout -k 3s 35s /usr/bin/time -v prlimit --as=1610612736:1610612736 -- \
  .venv/bin/python "$work/context-or-model.py"
```

## 1 · 盘中和参照时钟

```python
from datetime import timedelta

from test_index_context import child_bundle, daily, trigger_fixture

from elliottwaver.config import IndexGuidanceConfig
from elliottwaver.data.demo import demo_bundle
from elliottwaver.index_context import build_market_context
from elliottwaver.index_intraday import build_intraday_tracking
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle
from elliottwaver.service import prepare_bundle

run = daily.__wrapped__()
child, brief, origins = trigger_fixture(run)
child = child_bundle(run, child.bars[:6])
brief = brief.model_copy(update={"as_of": child.as_of})
real = child.bars[-1]
not_crossed = Bar.model_validate(real.model_dump() | {
    "open": 99, "high": 99.5, "low": 98, "close": 99,
})
scoped = AnalysisRequest(symbol="SPX", timeframe="15m", as_of=child.as_of,
                         mode="FROZEN_DATA_REPLAY")
for variant, series in [
    ("mismatched", (*child.raw_bars[:-1], not_crossed)),
    ("matching", child.raw_bars),
    ("no_cross_control", (*child.raw_bars[:-1], not_crossed)),
]:
    source = MarketDataBundle.model_validate(child.model_dump() | {
        "raw_bars": series,
        "bars": series if variant == "no_cross_control" else child.bars,
    })
    prepared = prepare_bundle(scoped, source)
    result = build_intraday_tracking(brief, prepared, run.brief, origins, IndexGuidanceConfig())
    selected = result.tracks[0].variants[1]
    wanted = "WAITING" if variant == "no_cross_control" else "TRIGGERED"
    assert selected.status == wanted
    if variant == "mismatched":
        assert selected.raw_bar_id == not_crossed.bar_id
        assert selected.price == 102 and not_crossed.high < result.tracks[0].threshold
    print("B03-05", variant, "analysis close", prepared.bars[-1].close,
          "raw OHLC high", prepared.raw_bars[-1].high, "CLOSE", selected.status, selected.price)

main = run.prepared
ref = demo_bundle("NDX")
now = main.as_of
cutoff = now + timedelta(minutes=2)
late = cutoff + timedelta(minutes=3)
common = tuple(b.model_copy(update={"observed_at": b.usable_at}) for b in main.bars)
live = run.brief.model_copy(update={"mode": "LIVE", "as_of": now, "evidence_as_of": cutoff})
for label, at in (("on_time", now), ("late_raw", late)):
    raw = (*common[:-1], common[-1].model_copy(update={"observed_at": at}))
    reference = MarketDataBundle.model_validate(ref.model_dump() | {
        "bars": common, "raw_bars": raw, "as_of": now, "sessions": main.sessions,
        "provenance": ref.provenance.model_copy(update={"basis_date": common[-1].session_date}),
    })
    context = build_market_context(live, main, IndexGuidanceConfig(),
                                   reference=reference, reference_symbol="NDX")
    assert context.reference.status == "AVAILABLE" and context.reference.spread_pp == 0
    print("B03-06", label, "evidence cutoff", cutoff.isoformat(), "raw receipt", at.isoformat(),
          "reference", context.reference.status, context.reference.latest_usable_at.isoformat())
```

```text
B03-05 mismatched analysis close 102.0 raw OHLC high 99.5 CLOSE TRIGGERED 102.0
B03-05 matching analysis close 102.0 raw OHLC high 103.0 CLOSE TRIGGERED 102.0
B03-05 no_cross_control analysis close 99.0 raw OHLC high 99.5 CLOSE WAITING None
B03-06 on_time evidence cutoff 2024-09-18T20:02:00+00:00 raw receipt 2024-09-18T20:00:00+00:00 reference AVAILABLE 2024-09-18T20:00:00+00:00
B03-06 late_raw evidence cutoff 2024-09-18T20:02:00+00:00 raw receipt 2024-09-18T20:05:00+00:00 reference AVAILABLE 2024-09-18T20:00:00+00:00
```

## 2 · 注册表接受数值字符串，推断时崩溃

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from conftest import approved_model

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.forecast import ModelRegistry, load_model
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import digest

bundle = demo_bundle("AAPL")
request = AnalysisRequest(symbol="AAPL", as_of=bundle.as_of, mode="FROZEN_DATA_REPLAY")
with TemporaryDirectory() as temp:
    for serialized in (False, True):
        model = approved_model.__wrapped__()(name=str(serialized))
        if serialized:
            model["models"]["CLOSE_BAND_5D_V1"]["mean"] = [
                str(x) for x in model["models"]["CLOSE_BAND_5D_V1"]["mean"]
            ]
            model.pop("model_id")
            model["model_id"] = digest(model)
        path = Path(temp) / f"{serialized}.json"
        path.write_text(json.dumps(model))
        validated = load_model(path, operational=True)
        registry = ModelRegistry(Path(temp) / f"registry-{serialized}")
        registry.register(path, approved_at="2024-03-02T00:00:00+00:00")
        active = registry.load_at(request.as_of)
        assert active and active == validated
        try:
            brief = build_brief(request, bundle, Settings(), models=(active,),
                                include_weekly=False, check_windows=False).brief
        except (TypeError, ValueError) as error:
            assert serialized
            print("B03-07 numeric strings registered", active["model_id"][:12],
                  "brief error", type(error).__name__, str(error))
        else:
            assert not serialized and brief.forecast_status == "APPROVED"
            print("B03-07 numeric control", brief.status, brief.forecast_status,
                  brief.forecasts[0].probabilities)
```

```text
B03-07 numeric control OK APPROVED {'UP': 0.3333333333333333, 'RANGE': 0.3333333333333333, 'DOWN': 0.3333333333333333}
B03-07 numeric strings registered 0c4b41f563df brief error UFuncTypeError ufunc 'subtract' did not contain a loop with signature matching types (dtype('float64'), dtype('<U3')) -> None
```
