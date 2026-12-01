# 第四批 · 发行收据、分析模式与历史因果复现

所有模拟归档和历史库存放在独立临时目录；实际旧档只读。仓库根目录运行。第一段的子进程用时 1.47 秒，峰值 RSS 148,136 KiB。第二段 4.27 秒，196,680 KiB。此处的历史时点为合成交易钟，不是实际市况或实际转移证据。

```bash
work=/tmp/elliottwaver-audit-ba9d0ae/b04
doc=docs/reviews/ba9d0ae-full-audit/04-causality-reproduction.md
mkdir -p "$work"
# probe 选择所需 Python 段落的序号
probe=1
awk -v n="$probe" '/^```python$/{count++; copy=(count==n);next} /^```$/{if(copy) exit} copy' \
    "$doc" > "$work/causality-probe.py"
env PYTHONPATH=tests PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  MKL_NUM_THREADS=1 MPLCONFIGDIR=/tmp/elliottwaver-audit-ba9d0ae/mpl MALLOC_ARENA_MAX=2 \
  ARROW_DEFAULT_MEMORY_POOL=system timeout -k 3s 35s /usr/bin/time -v \
  prlimit --as=1610612736:1610612736 -- .venv/bin/python "$work/causality-probe.py"
```

## 1 · 收据兼容与分析模式配对

```python
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch

from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.errors import DataError
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import canonical_json
from elliottwaver.visualization.brief_formatter import (
    publish_brief, read_brief_report, read_issuance,
)

source = demo_bundle("AAPL")
now = source.as_of


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return now.astimezone(tz)


def run(mode):
    req = AnalysisRequest(symbol="AAPL", as_of=now, mode=mode)
    with patch("elliottwaver.brief.datetime", Clock):
        return build_brief(req, source, Settings(), include_weekly=False, check_windows=False)


with TemporaryDirectory() as temp:
    root = Path(temp)
    live = run("LIVE")
    receipt_at = now + timedelta(minutes=3)
    between = now + timedelta(minutes=1)
    directory = publish_brief(live, root, formats=(), clock=lambda: receipt_at)
    expected = live.brief.brief_digest
    assert read_issuance(directory, live.brief) == receipt_at
    control = HistoryStore(root / "control-db")
    control.register(live.brief, directory)
    assert control.query("AAPL", mode="LIVE", visible_by=between) == []

    modified = copytree(directory, root / "old-shaped")
    (modified / "issuance.json").unlink()
    try:
        read_brief_report(modified, expected_digest=expected)
    except DataError:
        pass
    else:
        raise AssertionError("current manifest accepted its missing receipt")
    path = modified / "manifest.json"
    manifest = json.loads(path.read_text())
    assert manifest["schema_version"] == "1.3"
    manifest["schema_version"] = "1.1"
    path.write_text(canonical_json(manifest))
    brief, _ = read_brief_report(modified, expected_digest=expected)
    assert brief.mode == "LIVE" and read_issuance(modified, brief) is None
    history = HistoryStore(root / "copy-db")
    history.register(brief, modified)
    admitted = history.query("AAPL", mode="LIVE", visible_by=between)
    assert len(admitted) == 1 and datetime.fromisoformat(admitted[0]["observed_at"]) == now
    next_brief = brief.model_copy(update={"brief_digest": "next", "as_of": between})
    assert history.previous(next_brief)["brief_digest"] == expected
    print("B04-03 receipt at", receipt_at.isoformat(), "history cutoff", between.isoformat(),
          "unmodified count 0; downgraded count", len(admitted),
          "fallback observation", admitted[0]["observed_at"])

    frozen = run("FROZEN_DATA_REPLAY")
    original = publish_brief(frozen, root, formats=())
    altered = copytree(original, root / "mode-mismatch")
    primary = altered / "daily.json"
    primary_raw = json.loads(primary.read_text())
    assert primary_raw["mode"] == "FROZEN_DATA_REPLAY"
    primary_raw["mode"] = "LIVE"
    primary.write_text(canonical_json(primary_raw))
    path = altered / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["files"]["daily.json"] = hashlib.sha256(primary.read_bytes()).hexdigest()
    path.write_text(canonical_json(manifest))
    b, r = read_brief_report(altered, expected_digest=frozen.brief.brief_digest)
    assert b.mode == "FROZEN_DATA_REPLAY" and r.mode == "LIVE"
    assert r.result_digest == frozen.result.result_digest
    print("B04-04 mode accepted, brief", b.mode, "main analysis", r.mode, "digest unchanged")
```

```text
B04-03 receipt at 2025-01-30T21:03:00+00:00 history cutoff 2025-01-30T21:01:00+00:00 unmodified count 0; downgraded count 1 fallback observation 2025-01-30T21:00:00+00:00
B04-04 mode accepted, brief FROZEN_DATA_REPLAY main analysis LIVE digest unchanged
```

## 2 · 日线影线来源与发行前行情

```python
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_outlook_condition_audit import issued_path

from elliottwaver.brief import build_brief, compare_decisions
from elliottwaver.config import Settings
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest, Bar
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

source_for, rows, initial, options, split = issued_path.__wrapped__()
settings = Settings(**options)


def comparison(prior, current, previous_source, current_source):
    return compare_decisions(
        prior.brief, current.brief, previous_result=prior.result, current_result=current.result,
        previous_source=previous_source, current_source=current_source,
    )


def event(change, bar):
    return next(e for e in change.events if e.get("bar_id") == bar.bar_id
                and e.get("kind") == "INVALIDATION")


def current_of(source):
    return build_brief(
        AnalysisRequest(symbol="SPX", as_of=source.as_of, mode="FROZEN_DATA_REPLAY"),
        source, settings, include_weekly=False, check_windows=False,
    )


# Same apparent shape and prices, but only the control has a certified OHLC range.
for kind in ("OHLC", "COMPONENT_EXTREMA"):
    original = rows[split]
    bar = Bar.model_validate(original.model_dump() | {
        "open": 120, "high": 121, "low": 98, "close": 120, "range_source": kind,
    })
    source = source_for((*rows[:split], bar))
    compared = comparison(initial, current_of(source), initial.source, source)
    observed = event(compared, bar)
    assert observed["status"] == "TRIGGERED" and compared.change == "HARD_INVALIDATED"
    assert bar.close > observed["price"] > bar.low
    print("B04-05 historical wick", kind, "transition", compared.change,
          "wire status", observed["status"], "price", observed["observed"])


# Delay the publication, not the evidence: the first follow-up bar belongs
# entirely to the time before the report exists, the second does not.
previous_source = source_for(rows[:split])
current_source = source_for(rows[:split+2])
late_issue = rows[split].end_at + timedelta(minutes=4)
assert rows[split].end_at < late_issue < rows[split+1].start_at
now = late_issue


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return now.astimezone(tz)


def as_live(bundle, *, issuance=None):
    req = AnalysisRequest(symbol="SPX", as_of=bundle.as_of, evidence_as_of=bundle.as_of, mode="LIVE")
    with patch("elliottwaver.brief.datetime", Clock):
        return build_brief(
            req, bundle, settings, include_weekly=False, check_windows=False,
            outlook_issued_at=issuance,
        )


prior = as_live(previous_source, issuance=late_issue)
assert prior.brief.outlook.issued_at == late_issue
assert prior.brief.outlook.periods[0].start_at > late_issue
with TemporaryDirectory() as temp:
    root = Path(temp)
    published = publish_brief(prior, root, formats=(), clock=lambda: late_issue)
    persisted, _ = read_brief_report(published)
    hist = HistoryStore(root / "db")
    hist.register(persisted, published)
    now = current_source.as_of
    current = as_live(current_source)
    assert hist.previous(current.brief)["brief_digest"] == persisted.brief_digest
    compared = comparison(prior, current, previous_source, current_source)
    observed = event(compared, rows[split])
    assert observed["status"] == "TRIGGERED" and compared.change == "HARD_INVALIDATED"
    print("B04-06 pre-publication bar end", rows[split].end_at.isoformat(),
          "issuance", late_issue.isoformat(), "first outlook session",
          persisted.outlook.periods[0].end_session, "history", compared.change)
```

```text
B04-05 historical wick OHLC transition HARD_INVALIDATED wire status TRIGGERED price 98.0
B04-05 historical wick COMPONENT_EXTREMA transition HARD_INVALIDATED wire status TRIGGERED price 98.0
B04-06 pre-publication bar end 2024-06-13T20:00:00+00:00 issuance 2024-06-13T20:04:00+00:00 first outlook session 2024-06-14 history HARD_INVALIDATED
```

## 3 · CLI 时间范围、图表正向对照及真实旧档只读

图表对照确认已完成楔形的末点与其后的暂定端点分别标注，未把其中的正常虚线路径计作问题。CLI 在行情接口处替换为合成报价，取数模式和 JSON 走正式路径。旧档直接用当前仓库码打开，只比对其原来的业务与收据摘要。总用时 3.47 秒，峰值 RSS 257,692 KiB。

```python
import json
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from test_outlook_condition_audit import issued_path

from elliottwaver.cli import main as cli
from elliottwaver.data.demo import demo_bundle
from elliottwaver.visualization.brief_formatter import read_brief_report, read_issuance
from elliottwaver.visualization.chart_builder import build_plotly, svg_chart

_, _, run, _, _ = issued_path.__wrapped__()
completed_i, completed = next(
    (i, item) for i, item in enumerate(run.result.scenarios) if item.stage == "COMPLETE"
)
assert completed.completed_waves[-1].pivot.state == "CONFIRMED"
assert completed.developing_tip.state == "DEVELOPING"
assert completed.completed_waves[-1].pivot.index < completed.developing_tip.index
chart = build_plotly(run.result, run.prepared)
buttons = chart.layout.updatemenus[0].buttons


def tip_for(index):
    mask = buttons[index].args[0]["visible"]
    return next(
        trace for visible, trace in zip(mask, chart.data, strict=True)
        if visible and trace.name == "Developing (unconfirmed)"
    )


orange = tip_for(completed_i)
assert list(orange.x) == [completed.completed_waves[-1].pivot.index, completed.developing_tip.index]
assert list(orange.y) == [completed.completed_waves[-1].pivot.price, completed.developing_tip.price]
assert "stroke: #b98137" in svg_chart(run.result, run.prepared, completed_i).decode()
dev_i, developing = next(
    (i, item) for i, item in enumerate(run.result.scenarios)
    if item.developing_tip.state == "DEVELOPING"
)
assert list(tip_for(dev_i).x)[-1] == developing.developing_tip.index
print("chart control", completed.completed_waves[-1].pivot.state, completed.developing_tip.state,
      "distinct completed endpoint and later tip in Plotly; SVG control passed")

source = demo_bundle("AAPL")
last_day = source.bars[-5].session_date.isoformat()
received = []


def mock_feed(request, settings, **kwargs):
    received.append(request)
    selected = tuple(bar for bar in source.bars if bar.session_date <= request.end)
    return source.model_copy(update={
        "bars": selected,
        "raw_bars": selected,
        "as_of": request.as_of,
        "provenance": source.provenance.model_copy(update={"basis_date": selected[-1].session_date}),
    })


with patch.object(cli, "fetch_bundle", mock_feed):
    runner = CliRunner()
    args = ["data", "fetch", "AAPL", "--end", last_day]
    bounded = runner.invoke(cli.app, args)
    explicit = runner.invoke(cli.app, [*args, "--as-of", source.as_of.isoformat()])
for case in (bounded, explicit):
    assert case.exit_code == 0, case.output
row, controlled = json.loads(bounded.stdout), json.loads(explicit.stdout)
assert row["last"] == controlled["last"] == last_day
assert row["mode"] == received[0].mode == "LIVE"
assert controlled["mode"] == received[1].mode == "FROZEN_DATA_REPLAY"
print("B04-07 identical historical last session", last_day, "end only", row["mode"],
      "end + explicit as-of", controlled["mode"])

prior = json.loads(
    Path("reports/search-usability/su-final-v1/wheel-old-report-readback.json").read_text()
)
for lineage in ("legacy", "classical"):
    row = prior[lineage]
    path = Path(row["path"])
    brief, main = read_brief_report(path, expected_digest=row["digest"])
    receipt = read_issuance(path, brief)
    assert brief.mode == main.mode == "LIVE" and receipt is not None
    actual_sha = sha256((path / "issuance.json").read_bytes()).hexdigest()
    assert actual_sha == row["receipt_sha"]
    print("legacy acceptance", lineage, brief.timeframe, receipt.isoformat(),
          brief.brief_digest, actual_sha)
```

```text
chart control CONFIRMED DEVELOPING distinct completed endpoint and later tip in Plotly; SVG control passed
B04-07 identical historical last session 2025-01-24 end only LIVE end + explicit as-of FROZEN_DATA_REPLAY
legacy acceptance legacy 1d 2026-11-27T02:21:51.969692+00:00 17ad416a97917dc19e8e58f95b5ca1f2d381b3475fa11fe9ab77895375bfb575 eea402577d2ee0c6beaa7caa70e396af75860412383a796552af360e363b6ab5
legacy acceptance classical 1d 2026-11-28T18:08:09.379056+00:00 b2d20c7b3bf55011c06f9c4f33247d393d0e03938939b8ac69af1224d7a7ea13 8d21625554bf94ee5a537cd5e710bdcf0f1cf5ec95528b53c68e68767f0b01d7
```
