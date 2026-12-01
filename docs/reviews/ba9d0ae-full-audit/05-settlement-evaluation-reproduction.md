# 第五批 · 核销、合并与验证截止的独立复现

用合成报价、当前源码入口和独立临时目录。第一段复用基线的 SPX 合成夹具和模拟收据时钟，未当作实际实收。九段分别约 4.27、2.70、1.74、2.20、0.98、1.62、0.73、0.57、0.98 秒，峰值进程 RSS 185,088、180,588、163,600、178,968、151,972、171,936、103,548、94,968、156,848 KiB。

```bash
work=/tmp/elliottwaver-audit-ba9d0ae/b05
doc=docs/reviews/ba9d0ae-full-audit/05-settlement-evaluation-reproduction.md
mkdir -p "$work"
probe=1
awk -v n="$probe" '/^```python$/{count++; copy=(count==n);next} /^```$/{if(copy) exit} copy' \
  "$doc" > "$work/settlement-evaluation-probe.py"
env PYTHONPATH=.:tests:scripts PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  MKL_NUM_THREADS=1 MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system \
  timeout -k 3s 35s /usr/bin/time -v prlimit --as=1610612736:1610612736 -- \
  .venv/bin/python "$work/settlement-evaluation-probe.py"
```

## 核销成交区间与两侧接收

```python
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_outlook_condition_audit import issued_path

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle
from elliottwaver.settlement import SettlementStore
from elliottwaver.visualization.brief_formatter import publish_brief

source_for, rows, initial, options, split = issued_path.__wrapped__()
old = source_for(rows[:split])
actual = rows[split]
now = old.as_of


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return now.astimezone(tz)


request = AnalysisRequest(symbol="SPX", as_of=old.as_of, evidence_as_of=old.as_of, mode="LIVE")
with patch("elliottwaver.brief.datetime", Clock):
    live = build_brief(
        request, old, Settings(**options), include_weekly=False, check_windows=False,
    )

expected = live.brief.outlook.periods[0]
assert expected.end_at == actual.end_at
price = Bar.model_validate(actual.model_dump() | {"open": 120, "close": 120, "high": 121,
                                                   "low": 98})
scope = live.brief.outlook.cases[0].scenario_id
typed_id, legacy_id = "OUTLOOK_TARGET_FIRST_5D_V1", "TARGET_FIRST_20D_V1"

with TemporaryDirectory() as name:
    root = Path(name)
    path = publish_brief(live, root, formats=(), clock=lambda: now)

    def evaluate(tag, new_source, delivered_at):
        global now
        now = delivered_at
        database = SettlementStore(root / tag)
        database.register_brief(live.brief, path)
        with patch("elliottwaver.settlement.datetime", Clock):
            recorded = database.settle_brief(live.brief, path, new_source)
        return {row["event_id"]: row["latest"] for row in recorded if row["scope"] == scope}

    good = source_for((*rows[:split], price))
    control = evaluate("full", good, expected.end_at)
    assert control[typed_id]["outcome"] == "AMBIGUOUS_SAME_BAR"
    assert control[legacy_id]["outcome"] == "INVALIDATED_FIRST"

    without_wick = Bar.model_validate(price.model_dump() | {"range_source": "COMPONENT_EXTREMA"})
    missing = source_for((*rows[:split], without_wick))
    wrong_range = evaluate("bad-wick", missing, expected.end_at)

    late = expected.end_at + timedelta(minutes=3)
    delayed = MarketDataBundle.model_validate(
        good.model_dump() | {
            "raw_bars": (*good.raw_bars[:-1], price.model_copy(update={"observed_at": late})),
        }
    )
    wrong_clock = evaluate("pending-receipt", delayed, expected.end_at + timedelta(minutes=1))
    matured = evaluate("real-receipt", delayed, late)
    assert wrong_range[typed_id]["outcome"] == "INCOMPLETE_DATA"
    assert wrong_clock[typed_id]["outcome"] == "RIGHT_CENSORED"
    assert wrong_range[legacy_id]["outcome"] == wrong_clock[legacy_id]["outcome"] == "INVALIDATED_FIRST"
    assert matured[typed_id]["outcome"] == "AMBIGUOUS_SAME_BAR"
    for tag, result in (("verified", control), ("imputed wick", wrong_range),
                        ("before raw receipt", wrong_clock), ("actual receipt", matured)):
        print("B05-03", tag, "typed", result[typed_id]["outcome"],
              "legacy alias", result[legacy_id]["outcome"])

    early = actual.start_at + timedelta(hours=2)
    short = Bar.model_validate(price.model_dump() | {
        "end_at": early, "observed_at": early, "available_at": early,
    })
    invalid = source_for((*rows[:split], short))
    aggregate = evaluate("short", invalid, expected.end_at)
    assert aggregate[typed_id]["outcome"] == "AMBIGUOUS_SAME_BAR"
    assert aggregate[typed_id]["bar_id"] == short.bar_id
    print("B05-04 typed AMBIGUOUS_SAME_BAR from 2h source bar", short.bar_id,
          "ends", early.isoformat(), "frozen period ends", expected.end_at.isoformat(),
          "reported trigger end", aggregate[typed_id]["trigger_end_at"])
```

```text
B05-03 verified typed AMBIGUOUS_SAME_BAR legacy alias INVALIDATED_FIRST
B05-03 imputed wick typed INCOMPLETE_DATA legacy alias INVALIDATED_FIRST
B05-03 before raw receipt typed RIGHT_CENSORED legacy alias INVALIDATED_FIRST
B05-03 actual receipt typed AMBIGUOUS_SAME_BAR legacy alias INVALIDATED_FIRST
B05-04 typed AMBIGUOUS_SAME_BAR from 2h source bar 03efbeae0342c5f25a66c565 ends 2024-06-13T15:30:00+00:00 frozen period ends 2024-06-13T20:00:00+00:00 reported trigger end 2024-06-13T15:30:00+00:00
```

## 完整旧快照重跑与两个合规评估的冲突

```python
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from conftest import approved_model
from test_settlement import _run_and_publish

from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.decisions import evaluate_protocol, merge_evaluations
from elliottwaver.forecast import ModelRegistry
from elliottwaver.schemas.market import Bar, MarketDataBundle
from elliottwaver.settlement import SettlementStore

with TemporaryDirectory() as name:
    root = Path(name)
    bundle, run, path, _ = _run_and_publish(root)
    store = SettlementStore(root / "settle")
    store.register_brief(run.brief, path)

    def settle(source):
        result = store.settle_brief(run.brief, path, source)
        return next(x for x in result if x["event_id"] == "CLOSE_BAND_5D_V1")

    old = settle(bundle)
    session = run.brief.outcome_dates[4]
    idx = next(i for i, bar in enumerate(bundle.bars) if bar.session_date == session)
    b = bundle.bars[idx]
    x = b.close * (2.0 if old["latest"]["outcome"] == "DOWN" else 0.5)
    correction = Bar.model_validate(
        b.model_dump() | {"close": x, "low": min(x, b.low), "high": max(x, b.high)}
    )
    source = MarketDataBundle.model_validate(
        bundle.model_dump() | {
            "bars": (*bundle.bars[:idx], correction, *bundle.bars[idx+1:]),
            "raw_bars": (*bundle.raw_bars[:idx], correction, *bundle.raw_bars[idx+1:]),
            "as_of": bundle.as_of + timedelta(minutes=10),
            "provenance": bundle.provenance.model_copy(update={
                "fetched_at": bundle.provenance.fetched_at + timedelta(minutes=10),
            }),
        }
    )
    new = settle(source)
    repeated = settle(source)
    reverted = settle(bundle)
    assert old["latest_revision"] == 1
    assert new["latest_revision"] == repeated["latest_revision"] == 2
    assert new["latest"]["outcome"] != old["latest"]["outcome"]
    assert reverted["latest_revision"] == 3
    assert reverted["initial"] == old["initial"]
    assert reverted["latest"]["outcome"] == old["latest"]["outcome"]
    assert reverted["latest"]["settlement_snapshot_id"] == bundle.snapshot_id
    print("B05-05 repeated older full input", bundle.as_of.isoformat(), "after corrected",
          source.as_of.isoformat(), "latest revisions",
          [(r["latest_revision"], r["latest"]["outcome"]) for r in (old, new, repeated, reverted)])

    bundle = demo_bundle("AAPL")
    cache = root / "cache"
    snapshot = SnapshotStore(cache).save(bundle)
    day = bundle.bars[-10].session_date.isoformat()
    protocol = {
        "protocol_version": "1",
        "protocol_id": "one-cell-merge-audit",
        "cache_root": str(cache),
        "samples": [{"symbol": "AAPL", "asset_type": "EQUITY", "source_timeframe": "1d",
                     "snapshot_id": snapshot}],
        "grid": {"start": day, "end": day, "cadence": "EVERY_SESSION"},
        "events": ["CLOSE_BAND_5D_V1"],
    }
    path = root / "protocol.json"
    path.write_text(json.dumps(protocol))
    model = approved_model.__wrapped__()()
    candidate_path = root / "model.json"
    candidate_path.write_text(json.dumps(model))
    registry = root / "registry"
    ModelRegistry(registry).register(candidate_path, approved_at=datetime(2024, 6, 1,
                                                                          tzinfo=timezone.utc))
    plain, calibrated = root / "plain", root / "calibrated"
    evaluate_protocol(path, plain)
    evaluate_protocol(path, calibrated, model_registry=registry)

    def decision(directory):
        return json.loads((directory / "decisions.jsonl").read_text())

    before, after = decision(plain), decision(calibrated)
    assert before["decision_id"] == after["decision_id"]
    assert before["model_id"] is None and after["model_id"] == model["model_id"]
    left, right = root / "left", root / "right"
    merge_evaluations(path, [plain, calibrated], left)
    merge_evaluations(path, [calibrated, plain], right)
    assert decision(left)["model_id"] == model["model_id"] and decision(right)["model_id"] is None
    print("B05-06 equal decision ID, input order selects model",
          before["decision_id"], decision(left)["model_id"][:12], decision(right)["model_id"])
```

```text
B05-05 repeated older full input 2025-01-30T21:00:00+00:00 after corrected 2025-01-30T21:10:00+00:00 latest revisions [(1, 'UP'), (2, 'DOWN'), (2, 'DOWN'), (3, 'UP')]
B05-06 equal decision ID, input order selects model f61915bb023050dcc550fc2f 255aeaf68415 None
```

## 精确截止和缺前向收据

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow.parquet as pq

from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.decisions import evaluate_protocol, read_evaluation_manifest
from scripts.train_forecasts import train

with TemporaryDirectory() as name:
    root = Path(name)
    cache = root / "cache"
    source = demo_bundle("AAPL")
    snapshot = SnapshotStore(cache).save(source)
    decision, before, due = (source.bars[i] for i in (-15, -13, -10))
    assert before.end_at < due.end_at
    base = {
        "protocol_version": "1", "protocol_id": "one-cell-cutoff",
        "cache_root": str(cache),
        "samples": [{"symbol": "AAPL", "asset_type": "EQUITY",
                     "source_timeframe": "1d", "snapshot_id": snapshot}],
        "events": ["CLOSE_BAND_5D_V1"],
        "release": {},
        "splits": {
            "train": {"start": str(decision.session_date), "end": str(due.session_date)},
            "calibration": {"start": "2025-01-21", "end": "2025-01-24"},
            "test": {"start": "2025-01-27", "end": "2025-01-31"},
        },
    }

    def evaluate(case, cutoff, *, data_status=None):
        protocol = root / f"{case}.json"
        body = {**base, "grid": {"start": str(decision.session_date),
                                "end": str(decision.session_date), "cadence": "EVERY_SESSION",
                                "outcome_as_of": cutoff}}
        if data_status:
            body["data_status"] = data_status
        protocol.write_text(json.dumps(body))
        out = root / case
        evaluate_protocol(protocol, out)
        return (pq.read_table(out / "events.parquet").to_pylist()[0],
                json.loads((out / "decisions.jsonl").read_text()),
                read_evaluation_manifest(out))

    date_early, _, _ = evaluate("date-early", str(before.session_date))
    clock_early, _, _ = evaluate("clock-early", before.end_at.isoformat())
    clock_mature, _, _ = evaluate("clock-mature", due.usable_at.isoformat())
    assert date_early["status"] == "RIGHT_CENSORED"
    assert clock_early["status"] == clock_mature["status"] in {"UP", "DOWN", "RANGE"}
    assert clock_early["value"] == clock_mature["value"] == due.close
    assert clock_early["label_available_at"] == due.usable_at.isoformat()
    print("B05-07 before due", before.end_at.isoformat(),
          "date cutoff", date_early["status"], "datetime cutoff", clock_early["status"],
          "uses label not available until", clock_early["label_available_at"])

    counts = {}
    for case in ("date-early", "clock-early", "clock-mature"):
        summary = train(root / f"{case}.json", root / case, root / f"{case}-train")
        counts[case] = summary["models"]["CLOSE_BAND_5D_V1"]["sample_counts"]["train"]
    assert counts == {"date-early": 0, "clock-early": 1, "clock-mature": 1}
    print("B05-07 ordinary training train split counts", counts, "model not approved")

    artifact, decision_record, manifest = evaluate(
        "no-receipt-holdout", str(due.session_date), data_status="SEALED_FORWARD_HOLDOUT",
    )
    assert manifest["protocol"]["data_status"] == "SEALED_FORWARD_HOLDOUT"
    assert decision_record["mode"] == "FROZEN_DATA_REPLAY"
    assert not decision_record.get("issued_brief_digest")
    assert artifact["label_available_at"]
    print("B05-08 manifest declared", manifest["protocol"]["data_status"],
          "actual row mode", decision_record["mode"], "has issuance digest",
          bool(decision_record.get("issued_brief_digest")))
```

```text
B05-07 before due 2025-01-14T21:00:00+00:00 date cutoff RIGHT_CENSORED datetime cutoff UP uses label not available until 2025-01-17T21:00:00+00:00
B05-07 ordinary training train split counts {'date-early': 0, 'clock-early': 1, 'clock-mature': 1} model not approved
B05-08 manifest declared SEALED_FORWARD_HOLDOUT actual row mode FROZEN_DATA_REPLAY has issuance digest False
```

## 盘中验真有原栏，无真实收盘越线

第四段复用基线 SPX 触发夹具。父方案、原始日栏、15m 受控行情快照全程不变。用更早且真实存在的栏 ID 改写所报告的 CLOSE 见证，重新计算转移摘要。两种时钟均接收收盘 99 的反例，缺失栏 ID 的反例仍被正确拒绝。合成时钟分支并非自然生产实收。约 2.20 秒，峰值进程 RSS 178,968 KiB。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from test_index_context import daily, trigger_fixture

from elliottwaver.config import IndexGuidanceConfig
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import InputError
from elliottwaver.evaluation.index_research import _check_intraday_witness
from elliottwaver.index_intraday import build_intraday_tracking, intraday_transition_id
from elliottwaver.schemas.index_context import IndexContext
from elliottwaver.util import digest

run = daily.__wrapped__()
child, brief, origins = trigger_fixture(run)
parent = run.brief
plan = parent.index_guidance.tracks[0].plan
tracking = build_intraday_tracking(brief, child, parent, origins, IndexGuidanceConfig())
scan = brief.model_copy(
    update=dict(
        input_snapshot_id=child.snapshot_id,
        last_bar_id=child.bars[-1].bar_id,
        index_context=IndexContext(as_of=child.as_of, main_snapshot_id=child.snapshot_id,
                                   intraday=tracking),
    )
)
track = tracking.tracks[0]
original = next(item for item in track.variants if item.method == "CLOSE")
candidate = child.raw_bars[4]
assert track.selected_method == "CLOSE" and original.status == "TRIGGERED"
assert original.raw_bar_id == child.raw_bars[5].bar_id
assert candidate.close < plan.trigger.price < child.raw_bars[5].close

def rebind(bar_id):
    return track.model_copy(update={
        "variants": tuple(
            item.model_copy(update={
                "raw_bar_id": bar_id,
                "bar_end_at": candidate.end_at,
                "observable_at": candidate.observed_at,
                "price": candidate.close,
                "transition_id": intraday_transition_id(plan, item.method, item.status,
                                                        bar_id, identity=digest(plan)),
            }) if item.method == "CLOSE" else item
            for item in track.variants
        )
    })

with TemporaryDirectory() as root:
    store = SnapshotStore(Path(root))
    store.save(run.prepared)
    store.save(child)

    def check(item, live):
        return _check_intraday_witness(plan, parent, plan.issued_at, scan, child.as_of,
                                       item, store, live=live)

    for live in (False, True):
        assert check(track, live) is True
        assert check(rebind(candidate.bar_id), live) is True
        try:
            check(rebind("missing"), live)
        except InputError as exc:
            assert "preserved bar" in str(exc)
        else:
            raise AssertionError("missing-bar control unexpectedly passed")
        print("receipt clock" if live else "frozen clock", "threshold", plan.trigger.price,
              "genuine CLOSE", original.bar_end_at.isoformat(), child.raw_bars[5].close,
              "non-crossing CLOSE accepted", candidate.end_at.isoformat(), candidate.close,
              "missing-bar control rejected")
```

```text
frozen clock threshold 100 genuine CLOSE 2024-09-19T15:00:00+00:00 102.0 non-crossing CLOSE accepted 2024-09-19T14:45:00+00:00 99.0 missing-bar control rejected
receipt clock threshold 100 genuine CLOSE 2024-09-19T15:00:00+00:00 102.0 non-crossing CLOSE accepted 2024-09-19T14:45:00+00:00 99.0 missing-bar control rejected
```

## 端点审查接受合成区间

正常保存、读回并加载由六根合成栏构成的端点样本。除栏的价格区间来源外，正式区间与组件合成区间的 OHLC 数值、会话情况及端点完全相同。两份审查均报端点模板通过。

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.review_wave_cases import run

from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import MarketDataBundle

base = demo_bundle("AAPL")
bounds = ((100, 101), (104, 110), (104, 109), (108, 121), (115, 120), (117, 126))
data = tuple(
    bar.model_copy(update={"low": low, "high": high, "open": (low + high) / 2,
                           "close": (low + high) / 2})
    for bar, (low, high) in zip(base.bars[-6:], bounds, strict=True)
)
with TemporaryDirectory() as temporary:
    root = Path(temporary)
    cache = root / "cache"
    store = SnapshotStore(cache)
    observed = {}
    for range_type in ("OHLC", "COMPONENT_EXTREMA"):
        pairs = (*base.bars[:-6], *(bar.model_copy(update={"range_source": range_type})
                                    for bar in data))
        source = MarketDataBundle.model_validate(base.model_dump() | {"bars": pairs,
                                                                     "raw_bars": pairs})
        source_id = store.save(source)
        assert all(bar.range_source == range_type for bar in store.load(source_id).bars[-6:])
        case = {
            "case_id": f"impulse-{range_type}", "symbol": "AAPL", "timeframe": "1d",
            "decision_date": data[-1].session_date.isoformat(),
            "source_snapshot_id": source_id,
            "endpoints": [
                {"date": bar.session_date.isoformat(), "kind": "LOW" if i % 2 == 0 else "HIGH",
                 "price": bar.low if i % 2 == 0 else bar.high}
                for i, bar in enumerate(data)
            ],
        }
        cases = root / f"{range_type}-cases.json"
        cases.write_text(json.dumps({"cases": [case]}))
        report = run(cases, cache, root / f"{range_type}-review.json")
        row = report["reviews"][0]
        observed[range_type] = row["templates"]["IMPULSE"]["status"]
        assert row["status"] == "PASS"
    assert observed == {"OHLC": "PASS", "COMPONENT_EXTREMA": "PASS"}
    print("verified range control", observed["OHLC"],
          "component-synthesized range", observed["COMPONENT_EXTREMA"],
          "review scope ENDPOINT_GEOMETRY")
```

```text
verified range control PASS component-synthesized range PASS review scope ENDPOINT_GEOMETRY
```

## 旧版 20 日指数评分未区分历史回放

用一格已锁定的真实冻结国内指数行情。基线已冻结候选的参数不变，只在临时夹具中把日期、单指数范围、引擎和配置绑定为可测试的旧版入口范围，重算候选身份。未改原候选和原行情。以明确标为历史数据的正常结构化评估给实际旧版评分入口，未提供任何收据。数样本不足，未尝试注册模型。

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from prepare_index_target import score

from elliottwaver.evaluation.decisions import evaluate_protocol, read_evaluation_manifest
from elliottwaver.util import digest

read = lambda path: json.loads(Path(path).read_text())
registered = read("docs/reviews/ba9d0ae-full-audit/frozen-inputs.json")
source = next(cell["source"] for cell in registered["cells"] if cell["id"] == "cn-drop")
original = read("docs/protocols/cn-index-target-frozen-2026.json")
base = read("docs/protocols/cn-probability-release-2026.json")
with TemporaryDirectory() as name:
    root = Path(name)
    protocol = root / "protocol.json"
    protocol.write_text(json.dumps({
        "protocol_version": "1", "cache_root": source["root"],
        "grid": {"start": "2025-10-10", "end": "2025-10-10", "outcome_as_of": "2025-11-14",
                 "cadence": "LAST_SESSION_OF_WEEK"},
        "samples": [{"symbol": source["symbol"], "source_timeframe": source["timeframe"],
                     "asset_type": "INDEX", "snapshot_id": source["snapshot_id"]}],
        "release": base["release"], "events": ["TARGET_FIRST_20D_V1"],
        "data_status": "HISTORICAL_HOLDOUT",
    }))
    directory = root / "evaluation"
    evaluate_protocol(protocol, directory)
    manifest = read_evaluation_manifest(directory)
    decisions = [json.loads(row) for row in (directory / "decisions.jsonl").read_text().splitlines()]
    assert len(decisions) == 1 and decisions[0]["mode"] == "FROZEN_DATA_REPLAY"
    assert not decisions[0].get("issued_brief_digest")
    candidate = dict(original)
    candidate.pop("candidate_id")
    candidate.update(symbols=[source["symbol"]], frozen_at="2025-09-30T12:00:00Z",
                     engine_version=manifest["engine_version"], config_hash=manifest["config_hash"])
    fixture = root / "candidate.json"
    fixture.write_text(json.dumps({**candidate, "candidate_id": digest(candidate)}))
    model = score(fixture, directory, root / "scored")
    assert not ({"operational_allowed", "forward_evidence", "study_mode", "data_status"} & model.keys())
    entry = model["models"]["TARGET_FIRST_20D_V1"]
    assert entry["sample_counts"]["test"] > 0 and entry["status"] == "INSUFFICIENT_EVIDENCE"
    print("input", manifest["protocol"]["data_status"], decisions[0]["mode"], "no receipt",
          "scored rows", entry["sample_counts"]["test"], "status", entry["status"],
          "model output has no historical-only or forward evidence flag")
```

```text
input HISTORICAL_HOLDOUT FROZEN_DATA_REPLAY no receipt scored rows 6 status INSUFFICIENT_EVIDENCE model output has no historical-only or forward evidence flag
```

## 已写入理论回放收据的超时不能在原运行继续

复用基线已封存的规则网格和命令行夹具，选择开发集一个 `PRESENT` 格，只替换工作进程调用为一次确定的超时结果。用真实主程序写回、续跑和试延长时限；未运行引擎，不是资源耗尽。

```python
import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pytest import MonkeyPatch
from test_wave_theory_replay import frozen_cli

from scripts import replay_frozen_wave_theory as replay

with TemporaryDirectory() as temp, MonkeyPatch.context() as mp:
    spec = frozen_cli.__wrapped__(Path(temp), mp)
    slot = next(row for row in spec.grid["slots"]
                if row["split"] == "development" and row["status"] == "PRESENT")
    calls = []

    def transient(*args, **kwargs):
        calls.append(kwargs["timeout_s"])
        return {"outcome": "TIMEOUT", "timeout_s": kwargs["timeout_s"]}

    mp.setattr(replay, "run_worker", transient)
    args = ("--slot", slot["key"], "--candidate-only", "--timeout-seconds", "1")
    with contextlib.redirect_stdout(io.StringIO()):
        first = spec.command(*args, with_wheel=False)
        receipt = json.loads(spec.output.read_text())
        second = spec.command(*args, "--resume", with_wheel=False)
        assert json.loads(spec.output.read_text()) == receipt
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            spec.command(*args[:-1], "2", "--resume", with_wheel=False)
        except SystemExit as exc:
            changed = exc.code
        else:
            raise AssertionError("changed wall limit resumed in the same scope")
    assert first == second == changed == 2 and calls == [1.0]
    assert receipt["rows"][0]["candidate"]["outcome"] == "TIMEOUT"
    assert "scope or slot receipt differs" in err.getvalue()
    print("first", first, "resumed", second, "worker actually called", len(calls),
          "original TIMEOUT retained", True, "longer limit rejected", changed)
```

```text
first 2 resumed 2 worker actually called 1 original TIMEOUT retained True longer limit rejected 2
```

## 仅调整标注行顺序就可翻转一致性门禁

固定两位标注者的 53 个相同案例，双同意 21、双否 21、分歧 11。第二次只对其中五个分歧案例交换两位标注的写入顺序。人工复算同意率为 42/53。两条产品路径都读取完全相同的标注集合且给出不同门禁。没有校准和测试期，因此未批准模型。

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.label_wave_cases import score_labels

from elliottwaver.label_models import train_label_models

with TemporaryDirectory() as temp:
    root = Path(temp)
    fixed, permuted, cases = [], [], []
    for i in range(53):
        case_id = f"case-{i:02}"
        cases.append({"case_id": case_id, "split": "train"})
        voting = (True, True) if i < 21 else (False, False) if i < 42 else (True, False)
        record = [
            {"case_id": case_id, "annotator_id": annotator, "split": "train", "abstain": False,
             "selected_patterns": ["IMPULSE"] if yes else []}
            for annotator, yes in zip(("A", "B"), voting, strict=True)
        ]
        fixed.extend(record)
        permuted.extend(reversed(record) if 42 <= i < 47 else record)
    cases_path = root / "cases.json"
    cases_path.write_text(json.dumps({"cases": cases}))
    assert sorted(map(json.dumps, fixed)) == sorted(map(json.dumps, permuted))
    values = []
    for key, rows in (("fixed", fixed), ("permuted", permuted)):
        labels = root / f"{key}.json"
        labels.write_text(json.dumps({"labels": rows}))
        public = score_labels(labels, root / f"{key}-score.json", cases_path)["patterns"]["IMPULSE"]
        train = train_label_models(cases_path, labels, root / key)["models"]["IMPULSE"]
        gate = train["label_gate"]
        assert train["status"] == "INSUFFICIENT_EVIDENCE"  # no calibration/test rows by design
        assert public["double_valid_cases"] == gate["double_valid_cases"] == 53
        assert public["raw_agreement"] == 42 / 53
        assert public["cohen_kappa"] == gate["cohen_kappa"]
        assert public["gate"]["status"] == gate["status"]
        values.append(gate["status"])
        print(key, "same votes", 106, "agreement", round(public["raw_agreement"], 6),
              "kappa", round(gate["cohen_kappa"], 6), "score and training label gate",
              gate["status"])
    assert values == ["PASS", "LOW_AGREEMENT"]
```

```text
fixed same votes 106 agreement 0.792453 kappa 0.602048 score and training label gate PASS
permuted same votes 106 agreement 0.792453 kappa 0.585053 score and training label gate LOW_AGREEMENT
```

## 三角形研究的八周窗口跳过缺失周

从本批锁定的真实冻结行情读取科创 50 的原日线，正常聚周线。决策为协议留出期内的 2025-10-10。控制组用完整期；反例只在内存副本去掉 2025-10-24 结束的整周，不删交易日历。没重跑整个研究或改原档。

```python
import json
from pathlib import Path

from scripts.experiment_cn_triangle_20261118 import WEEKLY_HORIZON, _future_bars

from elliottwaver.data.periods import as_weekly
from elliottwaver.data.snapshots import SnapshotStore

reg = json.loads(Path("docs/reviews/ba9d0ae-full-audit/frozen-inputs.json").read_text())
row = next(row["source"] for row in reg["cells"] if row["id"] == "cn-drop")
source = SnapshotStore(Path(row["root"])).load(row["snapshot_id"])
full = as_weekly(source)
position = next(i for i, bar in enumerate(full.bars) if str(bar.session_date) == "2025-10-10")
decision = full.bars[position]
expected = full.bars[position + 1 : position + 1 + WEEKLY_HORIZON]
missing = expected[1].session_date.isocalendar()[:2]
before, err = _future_bars(full, decision, "1w", WEEKLY_HORIZON)
assert len(expected) == WEEKLY_HORIZON and before == expected and err is None
source_with_gap = source.model_copy(update={
    column: tuple(bar for bar in getattr(source, column)
                  if bar.session_date.isocalendar()[:2] != missing)
    for column in ("bars", "raw_bars")
})
gapped = as_weekly(source_with_gap)
assert gapped.sessions == full.sessions
assert expected[1].session_date not in {bar.session_date for bar in gapped.bars}
returned, err = _future_bars(gapped, decision, "1w", WEEKLY_HORIZON)
assert len(returned) == WEEKLY_HORIZON and err is None
assert returned[-1].session_date == full.bars[position + 1 + WEEKLY_HORIZON].session_date > before[-1].session_date
print("frozen index decision", decision.session_date, "registered horizon", WEEKLY_HORIZON,
      "missing week ending", expected[1].session_date,
      "control due", before[-1].session_date, "gapped due", returned[-1].session_date,
      "gapped status", err)
```

```text
frozen index decision 2025-10-10 registered horizon 8 missing week ending 2025-10-24 control due 2025-12-05 gapped due 2025-12-12 gapped status None
```
