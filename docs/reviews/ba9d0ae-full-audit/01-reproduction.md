# 01 批独立复现与执行记录

从基线工作树根目录执行。合成数据使本轮验证不依赖行情服务或真实账户。下列命令在本机串行完成，均限制每进程虚拟地址空间为 1.5 GiB。环境不能连接 systemd user bus，未使用 cgroup，也没有把虚拟地址空间上限等同于 RSS。无 Modal。输出目录单独存放，不写基线代码或既有报告。

## 五项独立反例

下列完整 Python 源码即实际探针。断言锁定了错误行为，修复验收需要把断言反转到对应的正确结果。可直接复制到 `/tmp` 或取第一个 Python 代码块。

```bash
mkdir -p /tmp/elliottwaver-audit-ba9d0ae
awk '/^```python$/{copy=1;next} /^```$/{if(copy) exit} copy' \
  docs/reviews/ba9d0ae-full-audit/01-reproduction.md > /tmp/elliottwaver-audit-ba9d0ae/b01.py
env PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  timeout -k 5s 60s prlimit --as=1610612736:1610612736 -- \
  .venv/bin/python /tmp/elliottwaver-audit-ba9d0ae/b01.py
```

```python
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from elliottwaver.config import DataConfig, Settings, load_settings
from elliottwaver.data import alpaca_provider as a
from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import available_pairs, resample_bundle
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.data import tushare_provider as t
from elliottwaver.data.tushare_provider import TushareProvider
from elliottwaver.data.workflow import fetch_bundle
from elliottwaver.errors import DataError
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle, Provenance
from elliottwaver.service import prepare_bundle

def utc(h, m):
    return datetime(2024, 7, 3, h, m, tzinfo=UTC)

def alpaca():
    class Clock(datetime):
        current = utc(13, 52)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    daily = dict(t="2024-07-02T04:00:00Z", o=100, h=101, l=99, c=100, v=10)
    minute = dict(daily, t="2024-07-03T13:30:00Z")

    class HTTP:
        def get_json(self, url, params=None):
            if not params:
                return {"id": "fixture", "class": "us_equity", "symbol": "AAPL"}
            if params["timeframe"] == "1Day":
                return {"bars": {"AAPL": [daily]}}
            Clock.current = utc(13, 55 if params["adjustment"] == "raw" else 57)
            return {"bars": {"AAPL": [minute]}}

    inst = route_symbol("AAPL")
    with patch.object(a, "datetime", Clock), patch.object(
        a, "alpaca_asset_endpoint", return_value="https://paper-api.alpaca.markets"
    ):
        bundle = a.AlpacaProvider(DataConfig(), http=HTTP()).fetch(
            inst, date(2024, 7, 2), date(2024, 7, 3), utc(13, 51), timeframe="1m"
        )
    request = AnalysisRequest(
        symbol="AAPL", timeframe="1m", as_of=utc(13, 51), evidence_as_of=utc(13, 53)
    )
    selected = prepare_bundle(request, bundle)
    assert len(selected.bars) == 1 and selected.raw_bars[0].observed_at == utc(13, 52)
    print("B01-01 raw finished 13:55, adjusted 13:57, attested", selected.bars[0].observed_at,
          "stored fetched_at", bundle.provenance.fetched_at, "visible at 13:53", len(selected.bars))

def tushare():
    day = date(2024, 6, 3)
    as_of = datetime(2024, 6, 3, 7, 5, tzinfo=UTC)
    times = ("10:30:00", "11:30:00", "12:30:00", "14:00:00", "15:00:00")
    rows = [
        dict(ts_code="000300.SH", trade_time=f"{day} {t}", open=100, high=101,
             low=99, close=100, vol=10, amount=100)
        for t in times
    ]
    rows[2]["high"] = 180
    request = AnalysisRequest(symbol="000300.SH", as_of=as_of, timeframe="60m")
    with TemporaryDirectory() as temp:
        settings = Settings(cache={"directory": temp}, analysis={"history_years": 1},
                            data={"cn_index_intraday_feed": "tushare-cn-index"})
        provider = TushareProvider(settings.data, feed="tushare-cn-index")
        with patch.object(provider, "_request", return_value=rows):
            bundle = fetch_bundle(request, settings, provider=provider)
        saved = SnapshotStore(Path(temp)).load(bundle.snapshot_id)
        zone = ZoneInfo("Asia/Shanghai")
        extra = [b for b in saved.bars if b.start_at not in saved.expected_bar_starts]
        assert len(saved.bars) == 5 and len(extra) == 1 and not missing_intervals(saved)
        assert max(b.high for b in saved.bars) == 180
        print("B01-02 expected 4 slots, stored", len(saved.bars), "extra",
              extra[0].start_at.astimezone(zone).strftime("%H:%M"),
              extra[0].end_at.astimezone(zone).strftime("%H:%M"),
              "missing intervals", len(missing_intervals(saved)), "max high", max(b.high for b in saved.bars))

def paired_resample():
    d = date(2024, 7, 3)
    inst = route_symbol("AAPL")
    session = load_calendar(inst, d, d).session(d)
    # 2024-07-03 is shortened. The injected 60m bars use the ordinary RTH windows.
    windows = []
    cursor = session.open_at
    while cursor < session.close_at:
        end = min(cursor + timedelta(hours=1), session.close_at)
        windows.append((cursor, end))
        cursor = end
    prices = [
        Bar(start_at=s, end_at=e, available_at=e, observed_at=utc(17, 2), session_date=d,
            open=100, high=101, low=99, close=100, volume=10)
        for s, e in windows
    ]
    raw = [b.model_copy(update={"observed_at": utc(17, 8)}) for b in prices]
    bundle = MarketDataBundle(
        instrument=inst, timeframe="60m", as_of=utc(17, 10), bars=prices, raw_bars=raw,
        sessions=(d,), expected_bar_starts=tuple(s for s, _ in windows),
        provenance=Provenance(provider="fixture", feed="fixture", adjustment="none",
                              price_coordinate_id="fixture", basis_date=d,
                              session_profile="fixture", calendar_version="fixture",
                              fetched_at=utc(17, 9), requested_start=d, requested_end=d)
    )
    daily = resample_bundle(bundle, "1d")
    source_visible = len(available_pairs(bundle.bars, bundle.raw_bars, utc(17, 4),
                                         observed_by=utc(17, 4)))
    output_visible = len(available_pairs(daily.bars, daily.raw_bars, utc(17, 4),
                                         observed_by=utc(17, 4)))
    assert (source_visible, output_visible) == (0, 1)
    print("B01-03 early close", session.close_at.time(), "raw observed", raw[0].observed_at.time(),
          "daily raw observed", daily.raw_bars[0].observed_at.time(),
          "input/output visible at 17:04", source_visible, output_visible)

def factor_receipt():
    def stamp(m):
        return datetime(2024, 6, 4, 2, m, tzinfo=UTC)

    class Clock(datetime):
        current = stamp(31)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    inst = route_symbol("600519.SH")
    provider = TushareProvider(DataConfig(), feed="tushare-cn-equity")
    old, today = date(2024, 6, 3), date(2024, 6, 4)

    def fetch(endpoint, params, fields):
        if endpoint == "adj_factor":
            Clock.current = stamp(45)
            return [dict(ts_code=inst.canonical_symbol, trade_date=str(d), adj_factor=f)
                    for d, f in ((old, 1.0), (today, 2.0))]
        assert endpoint == "stock_mins"
        return [dict(ts_code=inst.canonical_symbol, trade_time=f"{d} 10:30:00",
                     open=100, high=101, low=99, close=100, vol=10) for d in (old, today)]

    with patch.object(t, "datetime", Clock), patch.object(provider, "_request", side_effect=fetch):
        snapshot = provider.fetch(inst, old, today, stamp(30), timeframe="60m")
    request = AnalysisRequest(symbol=inst.canonical_symbol, as_of=stamp(30),
                              evidence_as_of=stamp(35), timeframe="60m")
    prepared = prepare_bundle(request, snapshot)
    assert prepared.bars[0].close == 50 and prepared.raw_bars[0].close == 100
    assert prepared.factors[-1].known_at is None
    print("B01-04 raw receipt 02:31, factors finish 02:45, raw/adjusted before 02:35",
          prepared.raw_bars[0].close, prepared.bars[0].close,
          "published fetched_at", prepared.provenance.fetched_at.time())

def explicit_end():
    end = date(2024, 6, 3)
    as_of = datetime(2024, 6, 4, 8, tzinfo=UTC)
    inst = route_symbol("000300.SH")
    provider = TushareProvider(DataConfig(), feed="tushare-cn-index")
    rows = [
        dict(ts_code=inst.canonical_symbol, trade_time=f"{d} {t}", open=100,
             high=101, low=99, close=100, vol=10)
        for d in (end, end + timedelta(days=1))
        for t in ("10:30:00", "11:30:00", "14:00:00", "15:00:00")
    ]
    with patch.object(provider, "_request", return_value=rows[:4]):
        original = provider.fetch(inst, end, end, as_of, timeframe="60m")
    assert len(original.bars) == 4
    with patch.object(provider, "_request", return_value=rows) as api:
        try:
            provider.fetch(inst, end, end, as_of, timeframe="60m")
        except DataError as error:
            assert "STALE_INTRADAY" in str(error)
            actual_end = api.call_args.args[1]["end_date"]
            assert actual_end.startswith("2024-06-04")
            print("B01-05 explicit end", end, "vendor request end", actual_end,
                  "full end-day rows became", str(error).split(":")[0])
        else:
            raise AssertionError("unexpected acceptance of end+1 rows")


def settings_examples():
    for path in sorted(Path.cwd().glob("config.*.example.yaml")) + [Path("config.example.yaml")]:
        config = load_settings(path)
        assert isinstance(config, Settings)
        print(path.name, config.analysis.engine_profile, config.data.us_index_feed or "unset")


if __name__ == "__main__":
    alpaca()
    tushare()
    paired_resample()
    factor_receipt()
    explicit_end()
    settings_examples()
```

实际输出

```text
B01-01 raw finished 13:55, adjusted 13:57, attested 2024-07-03 13:52:00+00:00 stored fetched_at 2024-07-03 13:52:00+00:00 visible at 13:53 1
B01-02 expected 4 slots, stored 5 extra 11:30 12:30 missing intervals 0 max high 180.0
B01-03 early close 17:00:00 raw observed 17:08:00 daily raw observed 17:02:00 input/output visible at 17:04 0 1
B01-04 raw receipt 02:31, factors finish 02:45, raw/adjusted before 02:35 100.0 50.0 published fetched_at 02:31:00
B01-05 explicit end 2024-06-03 vendor request end 2024-06-04 16:00:00 full end-day rows became STALE_INTRADAY
config.advanced.example.yaml hierarchical_v1 unset
config.free.example.yaml classic_v4 yahoo-index
config.variant.example.yaml hierarchical_v1 unset
config.example.yaml classic_v4 unset
```

## 定向基线回归

原命令及摘要如下。运行外壳启用了 200 秒外部时限，所有进程退出后才运行冻结输入核查。

```bash
env PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  MKL_NUM_THREADS=1 MPLCONFIGDIR=/tmp/elliottwaver-audit-ba9d0ae/mpl \
  timeout -k 5s 200s /usr/bin/time -v prlimit --as=1610612736:1610612736 -- .venv/bin/python -m pytest -q -p no:cacheprovider -m not network --basetemp=/tmp/elliottwaver-audit-ba9d0ae/b01-pytest \
  tests/test_contracts.py \
  tests/test_auction_and_manifest.py \
  tests/test_sources.py \
  tests/test_storage.py \
  tests/test_timeframes.py \
  tests/test_alpaca_contract.py \
  tests/test_baostock_provider.py \
  tests/test_tencent_provider.py \
  tests/test_tushare_provider.py \
  tests/test_yahoo_provider.py \
  tests/test_massive_provider.py \
  tests/test_eastmoney_daily.py \
  tests/test_daily_readiness.py \
  tests/test_index_daily_backup.py \
  tests/test_index_daily_evidence.py \
  tests/test_source_cache.py
```

```text
167 passed, 761 warnings in 42.68s
	Command being timed: "prlimit --as=1610612736:1610612736 -- .venv/bin/python -m pytest -q -p no:cacheprovider -m not network --basetemp=/tmp/elliottwaver-audit-ba9d0ae/b01-pytest tests/test_contracts.py tests/test_auction_and_manifest.py tests/test_sources.py tests/test_storage.py tests/test_timeframes.py tests/test_alpaca_contract.py tests/test_baostock_provider.py tests/test_tencent_provider.py tests/test_tushare_provider.py tests/test_yahoo_provider.py tests/test_massive_provider.py tests/test_eastmoney_daily.py tests/test_daily_readiness.py tests/test_index_daily_backup.py tests/test_index_daily_evidence.py tests/test_source_cache.py"
	User time (seconds): 22.41
	System time (seconds): 5.60
	Percent of CPU this job got: 64%
	Elapsed (wall clock) time (h:mm:ss or m:ss): 0:43.43
	Average shared text size (kbytes): 0
	Average unshared data size (kbytes): 0
	Average stack size (kbytes): 0
	Average total size (kbytes): 0
	Maximum resident set size (kbytes): 239208
	Average resident set size (kbytes): 0
	Major (requiring I/O) page faults: 2
	Minor (reclaiming a frame) page faults: 362140
	Voluntary context switches: 7473
	Involuntary context switches: 1639
	Swaps: 0
	File system inputs: 17632
	File system outputs: 104848
	Socket messages sent: 0
	Socket messages received: 0
	Signals delivered: 0
	Page size (bytes): 4096
	Exit status: 0
```

## 冻结行情登记

下列代码是实际的只读验收步骤，输出见 [frozen-inputs.json](frozen-inputs.json)。先用默认 Arrow 线程在 1.5 GiB 虚拟空间预算内读报 `MemoryError`，未把失败记为快照损坏。将 Arrow CPU 和 IO 线程各钉为 1，设 `ARROW_DEFAULT_MEMORY_POOL=system`、`MALLOC_ARENA_MAX=2`，相同上限下实际读完 10 格，峰值 RSS 207,740 KiB，0 swap。输出不包含引擎或发行结果。

```bash
awk '/^```python$/{n++; if(n==2) copy=1; next} /^```$/{if(copy) exit} copy' \
  docs/reviews/ba9d0ae-full-audit/01-reproduction.md > /tmp/elliottwaver-audit-ba9d0ae/freeze-inputs.py
env PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  ARROW_DEFAULT_MEMORY_POOL=system MALLOC_ARENA_MAX=2 \
  timeout -k 5s 120s /usr/bin/time -v prlimit --as=1610612736:1610612736 -- \
  .venv/bin/python /tmp/elliottwaver-audit-ba9d0ae/freeze-inputs.py \
  > /tmp/elliottwaver-audit-ba9d0ae/b01-freeze-inputs.json
```

```python
import hashlib
import json
from pathlib import Path
import pyarrow
pyarrow.set_cpu_count(1)
pyarrow.set_io_thread_count(1)

from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.service import prepare_bundle

protocol = Path("docs/protocols/search-usability-baseline-v1.json")
grid = json.loads(protocol.read_text())
sources = {}
rows = []
for cell in grid["cases"]:
    spec = cell["source"]
    assert cell["request"]["mode"] == "FROZEN_DATA_REPLAY"
    key = (spec["root"], spec["snapshot_id"])
    if key not in sources:
        # load() itself is read-only. Do not initialize a SQLite index in the old cache.
        store = object.__new__(SnapshotStore)
        store.root = Path(key[0])
        sources[key] = store.load(key[1])
    source = sources[key]
    assert source.instrument.canonical_symbol == spec["symbol"]
    assert source.timeframe == spec["timeframe"]
    assert source.provenance.feed == spec["feed"]
    assert source.provenance.adjustment == spec["adjustment"]
    req = AnalysisRequest.model_validate(cell["request"])
    prepared = prepare_bundle(req, source)
    actual = prepared.raw_daily_context[-1] if req.timeframe == "1w" else prepared.raw_bars[-1]
    prepared_tail = prepared.raw_bars[-1]
    assert actual.bar_id == cell["signal_bar_id"] and actual.end_at == req.bar_end_at
    assert prepared_tail.start_at.isoformat() == cell["prepared_start"].replace("Z", "+00:00")
    manifest = Path(key[0]) / "snapshots" / key[1] / "manifest.json"
    rows.append({
        "id": cell["id"], "source": spec,
        "source_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "source_as_of": source.as_of.isoformat(),
        "source_fetched_at": source.provenance.fetched_at.isoformat(),
        "request": cell["request"], "entrypoint": cell["entrypoint"],
        "prepared_snapshot_id": prepared.snapshot_id,
        "prepared_bars": len(prepared.bars),
        "prepared_missing_intervals": len(missing_intervals(prepared)),
        "prepared_tail_bar_id": prepared_tail.bar_id,
        "prepared_tail_start": prepared_tail.start_at.isoformat(),
        "signal_bar_id": actual.bar_id,
    })
print(json.dumps({
    "scope": "independent read-only source and prepared-data verification, no engine or issuance",
    "mode": "FROZEN_DATA_REPLAY",
    "baseline": "ba9d0ae9441ee895d988f8147f5af41bd5cf4813",
    "protocol": str(protocol),
    "protocol_sha256": hashlib.sha256(protocol.read_bytes()).hexdigest(),
    "unique_sources": len(sources),
    "cells": rows
}, indent=2))
```
