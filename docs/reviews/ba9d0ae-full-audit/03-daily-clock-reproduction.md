# 第三批 · 日线时钟的三组独立复现

命令从仓库根目录运行。三个反例用合成报价和明确时钟，走真实预案生产或状态机入口。两份真实冻结快照只用于只读核对供应商的名义栏时钟，不当作曾经真实触发或实收的证明。脚本单次约 2.30 秒，峰值进程 RSS 190,432 KiB。

```bash
work=/tmp/elliottwaver-audit-ba9d0ae/b03
mkdir -p "$work"
awk '/^```python$/{copy=1;next} /^```$/{if(copy) exit} copy' \
    docs/reviews/ba9d0ae-full-audit/03-daily-clock-reproduction.md > "$work/daily-clock.py"
env PYTHONPATH=tests PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  MKL_NUM_THREADS=1 MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system \
  timeout -k 3s 40s /usr/bin/time -v prlimit --as=1610612736:1610612736 -- \
  .venv/bin/python "$work/daily-clock.py"
```

```python
import json
from datetime import timedelta
from pathlib import Path

from test_index_plans import origin, projected, subsequent

from elliottwaver.config import IndexGuidanceConfig
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.index_plans import settle_index_track
from elliottwaver.index_guidance import build_index_guidance, observe_plan
from elliottwaver.schemas.market import Bar, MarketDataBundle

run = origin.__wrapped__()
issued = projected(run)
track = issued.index_guidance.tracks[0]
plan = track.plan


def replace_tail(source, tail, *, analysis=None, as_of=None):
    return MarketDataBundle.model_validate(
        source.model_copy(update={
            "bars": (*source.bars[:-len(tail)], *(analysis or tail)),
            "raw_bars": (*source.raw_bars[:-len(tail)], *tail),
            "as_of": as_of or max(b.usable_at for b in tail),
        }).model_dump(mode="python")
    )


now = subsequent(run, plan, [(97, 99, 98), (97, 103, 101)])
regular, _ = observe_plan(plan, now)
assert regular.state == "TRIGGERED" and regular.activation_at == plan.activation_deadline
calendar = load_calendar(run.prepared.instrument, plan.periods[0].end_session,
                         plan.periods[1].end_session)
native_rows = []
for bar in now.bars[-2:]:
    opened, ended, usable = bar_window(calendar.session(bar.session_date), "US", 20)
    native_rows.append(Bar.model_validate(bar.model_dump() | {
        "start_at": opened, "end_at": ended, "available_at": usable, "observed_at": usable,
    }))
native = replace_tail(now, native_rows)
not_yet = replace_tail(now, [now.bars[-1]], as_of=plan.activation_deadline)
for mode in ("FROZEN_DATA_REPLAY", "LIVE"):
    scoped = plan.model_copy(update={"mode": mode})
    result, events = observe_plan(scoped, native)
    assert (result.state, result.reason) == ("EXPIRED", "ACTIVATION_DEADLINE")
    assert result.activation_at is None and events[-1].observable_at == native_rows[-1].usable_at
    record = settle_index_track(track.model_copy(update={"plan": scoped, "transitions": ()}), native)
    assert record["observation"]["state"] == "EXPIRED"
    print("B03-02", mode, "session close", plan.activation_deadline.isoformat(),
          "nominal/immediate receipt", native_rows[-1].usable_at.isoformat(), result.state,
          "control with market-close availability", regular.state)

frozen = json.loads(Path("docs/reviews/ba9d0ae-full-audit/frozen-inputs.json").read_text())
for cell in ("cn-trend", "us-sideways"):
    spec = next(c["source"] for c in frozen["cells"] if c["id"] == cell)
    source = SnapshotStore(Path(spec["root"])).load(spec["snapshot_id"])
    benchmark = load_calendar(source.instrument, source.bars[-40].session_date,
                              source.bars[-1].session_date)
    lags = []
    for bar, raw in zip(source.bars[-40:], source.raw_bars[-40:], strict=True):
        session = benchmark.session(bar.session_date)
        lag = max(bar.usable_at, raw.usable_at) - session.close_at
        lags.append(round(lag.total_seconds() / 60))
    assert min(lags) > 0
    print("B03-02 source clock only", cell, spec["feed"], "over-close count", len(lags),
          "lag minutes range", min(lags), max(lags))

# Same final look-ahead cutoff, but replace the full first session with a bar
# that ends two hours after it opens. Its apparent 101 close precedes the true close.
single = subsequent(run, plan, [(97, 103, 101)])
full = single.bars[-1]
early = full.start_at + timedelta(hours=2)
partial = Bar.model_validate(full.model_dump() | {"end_at": early, "observed_at": early})
by_close = replace_tail(single, [partial], as_of=full.end_at)
before = replace_tail(single, [partial], as_of=early)
assert observe_plan(plan, before)[0].activation_at is None
observation, events = observe_plan(plan, by_close)
assert observation.state == "TRIGGERED" and observation.activation_at == early
assert events[-1].effective_at == events[-1].observable_at == early
record = settle_index_track(track, by_close)
assert record["observation"]["activation_bar_id"] == partial.bar_id
print("B03-03 valid daily bundle with short 2h bar", early.isoformat(),
      "checked before close", observe_plan(plan, before)[0].state,
      "checked at close", observation.state, observation.activation_at.isoformat(),
      "full session end", full.end_at.isoformat())

# For a non-ambiguous LIVE test, make every earlier synthetic bar arrive on
# its nominal clock. Delay only raw receipt of the first market bar after
# confirmation, but not beyond the effective issuance cutoff.
scenario = next(s for s in run.qualified if s.scenario_id == plan.scenario_id)
confirmation = plan.confirmation.confirmed_at
next_i = next(i for i, b in enumerate(run.prepared.bars)
              if b.usable_at > confirmation and b.end_at > confirmation)
bars = tuple(b.model_copy(update={"observed_at": b.usable_at}) for b in run.prepared.bars)
cutoff = run.prepared.as_of + timedelta(minutes=10)
receipt = bars[next_i].usable_at + timedelta(minutes=5)
assert receipt <= cutoff
raw = list(bars)
raw[next_i] = raw[next_i].model_copy(update={"observed_at": receipt})
for series in (bars, tuple(raw)):
    bundle = MarketDataBundle.model_validate(
        run.prepared.model_copy(update={"bars": bars, "raw_bars": series}).model_dump(mode="python")
    )
    live_brief = issued.model_copy(update={"mode": "LIVE", "evidence_as_of": cutoff})
    guidance = build_index_guidance(
        live_brief, bundle, (scenario,), [2.0] * len(bars), IndexGuidanceConfig()
    )
    proposal = guidance.tracks[0].observation.next_index_price
    assert guidance.tracks[0].plan and proposal and proposal.bar_id == raw[next_i].bar_id
    assert proposal.available_at == bars[next_i].usable_at
    print("B03-04", "delayed" if series == tuple(raw) else "control",
          "recorded", proposal.available_at.isoformat(),
          "required receipt", series[next_i].observed_at.isoformat(),
          "recorded latency s", proposal.confirmation_to_price_seconds)
```

```text
B03-02 FROZEN_DATA_REPLAY session close 2025-02-03T21:00:00+00:00 nominal/immediate receipt 2025-02-04T05:20:00+00:00 EXPIRED control with market-close availability TRIGGERED
B03-02 LIVE session close 2025-02-03T21:00:00+00:00 nominal/immediate receipt 2025-02-04T05:20:00+00:00 EXPIRED control with market-close availability TRIGGERED
B03-02 source clock only cn-trend sina-index over-close count 40 lag minutes range 20 20
B03-02 source clock only us-sideways yahoo-index over-close count 40 lag minutes range 500 500
B03-03 valid daily bundle with short 2h bar 2025-01-31T16:30:00+00:00 checked before close WAITING checked at close TRIGGERED 2025-01-31T16:30:00+00:00 full session end 2025-01-31T21:00:00+00:00
B03-04 control recorded 2025-01-23T21:00:00+00:00 required receipt 2025-01-23T21:00:00+00:00 recorded latency s 86400.0
B03-04 delayed recorded 2025-01-23T21:00:00+00:00 required receipt 2025-01-23T21:05:00+00:00 recorded latency s 86400.0
```
