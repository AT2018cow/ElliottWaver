# 第七批 · 原冻结格复验方法和只读证据口径

以下脚本只用于审查，不是生产代码。引擎从第 06 批的候选 wheel 实际安装目录导入，不使用可编辑安装。原冻结快照只在临时缓存的指定 ID 下以只读用途链接，索引、报表与核销数据库均在临时根建立。无对外网络和供应商请求。已有清单只作同源、同包、同设置的业务摘要对照，不计作本轮通过。运行前确认第 06 批进程终止且没有并行重型任务。

从仓库根将下列片段分别保存为 `/tmp/elliottwaver-audit-ba9d0ae/b07/` 下的同名文件。继续用第 03/06 批记录的 `scope-metrics.sh` 和 `monitor-cgroup.py`，以及第 06 批验证过的安装目录。样本 ID 与顺序在[冻结输入登记](frozen-inputs.json)。不要在无实际内存作用域的情况下运行重型引擎。

```bash
root=/tmp/elliottwaver-audit-ba9d0ae
mkdir -p "$root/b07/run"
flock -n "$root/heavy.lock" /bin/bash "$root/b07/run-frozen.sh" ndx-known-gap
flock -n "$root/heavy.lock" /bin/bash "$root/b07/run-frozen.sh" \
  cn-trend cn-drop us-sideways cn-weekly us-weekly cn-intraday us-intraday \
  ndx-known-gap cn-000688-retention cn-000698-retention
python3 "$root/b07/verify-frozen-receipts.py" --terminal
flock -n "$root/heavy.lock" /bin/bash "$root/b07/run-cli.sh" \
  ndx-known-gap us-intraday us-intraday-mature cn-weekly
```

`INPUT_VERIFIED` 和 `ANALYZED` 是中间状态。必须有正常作用域退出、实际归档读回和独立验真的最终回执才能计为一个已复验格。未到终态的格保留尝试日志，不借旧业务摘要或预检充抵。允许独立列出某条业务检查不成立，不因程序正常退出就宣称全部满足承诺。`receipt_clock_control` 只是把相同冻结副本用严格的证据时钟再准备一次，不发行实时报告。

## `run-frozen.sh`

```bash
#!/bin/bash
set -euo pipefail
root=/home/ss/codex_ws/EliotBot
audit=/tmp/elliottwaver-audit-ba9d0ae
work=$audit/b07
package=$audit/b06/wheel-stage/installed
python=$root/.venv/bin/python
cd "$root"
[[ $(git rev-parse HEAD) == ba9d0ae9441ee895d988f8147f5af41bd5cf4813 ]]
for cell; do
    [[ "$cell" =~ ^[a-z0-9-]+$ ]]
    attempt=01
    while [[ -e "$work/$cell-$attempt-systemd.log" || -e "$work/run/$cell-$attempt" ]]; do
        old="$work/run/$cell-$attempt/receipt.json"
        if [[ -f "$old" ]] && compgen -G "$work/$cell-$attempt-scope-*/outcome.log" >/dev/null; then
            "$python" "$work/verify-cell.py" "$cell" "$old" "$work/$cell-$attempt-scope-"*/outcome.log
            continue 2
        fi
        printf -v attempt '%02d' "$((10#$attempt+1))"
    done
    tag=$cell-$attempt
    unit=elliottwaver-audit-ba9d0ae-b07-$tag
    printf 'START %s\n' "$tag"
    "$python" "$audit/b06/monitor-cgroup.py" "$unit.scope" "$work/$tag-cgroup.jsonl" &
    observer=$!
    set +e
    systemd-run --user --scope --quiet --unit="$unit" -p MemoryMax=2304M -p MemorySwapMax=0 -- \
        /bin/bash "$audit/b03/scope-metrics.sh" "$work" "$tag" 220s \
        /usr/bin/env PYTHONPATH="$package" "$python" "$work/frozen-cell.py" "$cell" "$work/run/$tag" "$package"
    status=$?
    sleep 1
    if kill -0 "$observer" 2>/dev/null; then
        kill "$observer" 2>/dev/null
    fi
    wait "$observer" 2>/dev/null
    set -e
    journalctl --user --unit="$unit.scope" --no-pager --output=short-iso > "$work/$tag-systemd.log"
    printf 'END %s exit=%s\n' "$tag" "$status"
    if rg -q "failed with result 'oom-kill'|killed by the oom killer" -i "$work/$tag-systemd.log"; then
        exit 21
    fi
    if [[ "$status" != 0 ]]; then
        exit "$status"
    fi
    "$python" "$work/verify-cell.py" "$cell" "$work/run/$tag/receipt.json" "$work/$tag-scope-"*/outcome.log
done
```

## `frozen-cell.py`

```python
"""Audit-only runner for one of the ten original frozen cells."""

import argparse
import hashlib
import json
import os
from collections import Counter
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import pyarrow as pa
import yaml

import elliottwaver
from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data.periods import background_bundle
from elliottwaver.data.quality import missing_intervals
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError
from elliottwaver.evaluation.decisions import _event_rows
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.settlement import SettlementStore
from elliottwaver.timeframes import BACKGROUND_TIMEFRAMES
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report, read_issuance
from elliottwaver.visualization.report_formatter import publish_report

SOURCE_SHA = "ceaff8487ed456e64739a243b51c80848863718781d130a39f25c4b84c88a356"
FROZEN = "FROZEN_DATA_REPLAY"
ROOT = Path("/home/ss/codex_ws/EliotBot")
AUDIT = ROOT / "docs/reviews/ba9d0ae-full-audit"
PROFILE = ROOT / "docs/protocols/search-usability-v091.yaml"
REPORTS = ROOT / "reports/search-usability"
PRIOR = REPORTS / "v093-candidate-v1/su-a-to-e-final-acceptance.json"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest_at(path):
    return json.loads((path / "manifest.json").read_bytes())


def verify_report_files(path):
    meta = manifest_at(path)
    actual = {file.name: sha(file) for file in path.iterdir()
              if file.is_file() and file.name != "manifest.json"}
    declared = {name: (value["sha256"] if isinstance(value, dict) else value)
                for name,value in meta["files"].items()}
    if actual != declared:
        raise ValueError(f"Report fixture has inconsistent checksum or file inventory: {path}")
    return {"manifest_sha256": sha(path/"manifest.json"), "files": actual}


def previous_cell(cell_id):
    base = json.loads(PRIOR.read_bytes())
    prior = base["representative_cases"][cell_id]
    path = REPORTS / prior["receipt"]
    historical = json.loads(path.read_bytes())
    checksum = historical.pop("receipt_digest")
    assert checksum == prior["receipt_digest"] == digest(historical)
    source = historical["result"]
    assert source["source_hash"] == SOURCE_SHA
    round_data, = source["rounds"]
    return source["prepared"]["snapshot_id"], round_data, {
        "receipt": str(path.relative_to(ROOT)), "sha256": sha(path), "business_receipt_digest": checksum,
        "mode": "PREVIOUS_REFERENCE_ONLY", "registered_status": prior["status"],
    }


def compact_settlements(data):
    result = []
    for event in data:
        latest = event["latest"]
        result.append({
            "id": event["event_id"], "scope": event["scope"],
            "status": event["status"], "outcome": latest["outcome"] if latest else None,
            "session": latest["session"] if latest else None,
            "bar_id": latest["bar_id"] if latest else None,
            "initial_outcome": event["initial"]["outcome"] if event["initial"] else None,
        })
    return result


def stage_check(out, stage, happened):
    with (out / "stages.jsonl").open("a") as stream:
        stream.write(canonical_json({"stage": stage, "evidence": happened}) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def compare_label_cutoffs(source, prepared, saved):
    """Controlled cutoff comparison on true frozen input, not a second training case."""
    periods = [session for session in sorted(set(source.sessions)) if session > saved.market_asof]
    assert len(periods) >= 5
    by_session = {bar.session_date:bar for bar in source.bars}
    early, due = (by_session[periods[i]] for i in (1,4))
    assert early.usable_at < due.usable_at and saved.decision_atr is not None
    d = {"symbol":saved.symbol,"decision_id":saved.brief_digest,"as_of":saved.as_of.isoformat(),
         "mode":saved.mode,"outlook":(saved.outlook.model_dump(mode="json") if saved.outlook else None)}
    rows = {}
    for label, cut in (("date_early",early.session_date),("clock_early",early.usable_at),
                       ("clock_mature",due.usable_at)):
        event, = _event_rows({"events":["CLOSE_BAND_5D_V1"],"grid":{"outcome_as_of":cut.isoformat()}},
                             d,source,prepared,(),saved.decision_atr)
        rows[label] = {"cutoff":cut.isoformat(),**{k:event[k] for k in
                       ("status","value","due_date","label_available_at")}}
    contradiction = (
        rows["date_early"]["status"] == "RIGHT_CENSORED" and
        rows["clock_early"]["status"] == rows["clock_mature"]["status"] in {"UP","DOWN","RANGE"} and
        rows["clock_early"]["value"] == rows["clock_mature"]["value"] == due.close and
        rows["clock_early"]["label_available_at"] == due.usable_at.isoformat()
    )
    return {"existing_finding":"B05-07","actual_source":"same cn-drop source and decision",
            "evidence_mode":FROZEN,"method":"actual event extraction, not CLI or retraining",
            "breach_reproduced":contradiction,"rows":rows}


def run(cell_id, out, installed):
    prior_input, prior_result, prior_ref = previous_cell(cell_id)
    assert package_source_digest() == SOURCE_SHA
    assert Path(elliottwaver.__file__).resolve().parent == installed.resolve() / "elliottwaver"
    registration = json.loads((AUDIT / "frozen-inputs.json").read_bytes())
    assert sha(ROOT / registration["protocol"]) == registration["protocol_sha256"]
    cell, = [row for row in registration["cells"] if row["id"]==cell_id]
    out.mkdir(parents=False)
    sample = cell["source"]
    source_id = sample["snapshot_id"]
    source_files = ROOT / sample["root"] / "snapshots" / source_id
    source_store = SnapshotStore(out / "source-readback")
    (source_store.root / "snapshots").mkdir()
    (source_store.root / "snapshots" / source_id).symlink_to(source_files, target_is_directory=True)
    assert sha(source_files/"manifest.json")==cell["source_manifest_sha256"]
    request = AnalysisRequest.model_validate(cell["request"])
    assert request.mode == FROZEN and request.evidence_as_of is None
    source = source_store.load(source_id)
    assert source.snapshot_id == source_id and source.as_of.isoformat() == cell["source_as_of"]
    assert (source.instrument.canonical_symbol,source.timeframe,source.provenance.feed,
            source.provenance.adjustment) == (sample["symbol"],sample["timeframe"],sample["feed"],
                                              sample["adjustment"])
    assert source.provenance.fetched_at.isoformat() == cell["source_fetched_at"]
    bare_prepared = prepare_bundle(request, source)
    prepared = bare_prepared
    raw = prepared.raw_bars
    tail = raw[-1]
    anchor_index = next(i for i,b in enumerate(source.raw_bars) if b.end_at == request.bar_end_at)
    anchor = source.raw_bars[anchor_index]
    analysis_anchor = source.bars[anchor_index]
    assert anchor.bar_id == cell["signal_bar_id"]
    assert (prepared.snapshot_id, len(raw), tail.bar_id, tail.start_at.isoformat()) == (
        cell["prepared_snapshot_id"], cell["prepared_bars"], cell["prepared_tail_bar_id"], cell["prepared_tail_start"])
    assert prepared.snapshot_id == cell["prepared_snapshot_id"]
    assert tail.end_at == request.bar_end_at
    assert len(missing_intervals(prepared)) == cell["prepared_missing_intervals"]
    assert all(a.is_final and b.is_final and a.usable_at <= request.as_of
               and b.usable_at <= request.as_of and a.end_at <= request.bar_end_at
               and b.end_at <= request.bar_end_at for a,b in zip(prepared.bars, raw, strict=True))
    if cell["entrypoint"]=="brief" and request.timeframe.endswith("m") and request.timeframe in BACKGROUND_TIMEFRAMES:
        target = BACKGROUND_TIMEFRAMES[request.timeframe]
        try:
            context = background_bundle(source, target, as_of=request.as_of)
            effective = prepare_bundle(request.model_copy(update={"timeframe":target}), context)
        except DataError:
            effective = None
        if effective is not None:
            prepared = prepare_bundle(request, source.model_copy(update={"auxiliary":effective.bars}))
    assert prepared.snapshot_id == prior_input
    assert prepared.raw_bars == raw and prepared.bars == bare_prepared.bars
    assert all(bar.end_at <= request.bar_end_at and bar.usable_at <= request.as_of and bar.is_final
               for bar in prepared.auxiliary)
    case_evidence = request.model_copy(update={"mode":"LIVE", "evidence_as_of":request.as_of})
    late_anchor = max(anchor.observed_at,analysis_anchor.observed_at) > request.as_of
    try:
        only_arrived = prepare_bundle(case_evidence, source)
    except DataError as exc:
        without_late = {"state":"INPUT_REJECTED", "reason":str(exc),"tail":None}
        early_raw_signal = False
    else:
        without_late = {"state":"PREFIX_AVAILABLE", "tail":only_arrived.raw_bars[-1].end_at,
                        "bars":len(only_arrived.raw_bars)}
        early_raw_signal = only_arrived.raw_bars[-1].end_at == request.bar_end_at
    controlled_receipt = {
        "kind":"CLOCK_CONTROL_DATA_PREPARATION_ONLY", "actual_issuance":False,
        "frozen_raw_signal_observed":anchor.observed_at,
        "frozen_analysis_signal_observed":analysis_anchor.observed_at,
        "actual_signal_received_after_market_cutoff":late_anchor,
        "same_market_cutoff_as_evidence_cutoff":without_late,
        "nominal_only_frozen_tail_excluded_if_late":not (late_anchor and early_raw_signal),
    }
    stage_check(out, "INPUT_VERIFIED", {"prepared_snapshot_id":prepared.snapshot_id,
                "bare_prepared_id":bare_prepared.snapshot_id, "raw":tail.bar_id,
                "attached_auxiliary_bars":len(prepared.auxiliary)})
    config = Settings(**yaml.safe_load(PROFILE.read_bytes()))
    if cell["entrypoint"]=="brief":
        run_report = build_brief(request, source, config)
        result = run_report.result
        assert run_report.prepared.snapshot_id == prepared.snapshot_id
    else:
        run_report = None
        result = AnalysisService(config).analyze_with_context(request, prepared).result
    assert (result.input_snapshot_id, result.as_of, result.mode, result.evidence_as_of,
            result.timeframe, result.feed, result.adjustment) == (
                prepared.snapshot_id,request.as_of,FROZEN,None,request.timeframe,sample["feed"],sample["adjustment"])
    stage_check(out, "ANALYZED", {"status":result.status, "result_digest":result.result_digest})
    checks = {"same_cutoff_live_control_never_admits_later_recorded_signal":
              controlled_receipt["nominal_only_frozen_tail_excluded_if_late"]}
    checks["matches_prior_result_digest"] = result.result_digest == prior_result["result_digest"]
    checks["matches_prior_status"] = result.status == prior_ref["registered_status"]
    checks["DIAGNOSTIC_LIMITS_NOT_ISSUED_AS_OK"] = not (
        result.diagnostics.search_truncated and result.status == "OK"
    )
    checked_pivots = 0
    invalid_pivots = []
    for scenario in result.scenarios:
        for wave in scenario.completed_waves:
            pivot = wave.pivot
            checked_pivots+=1
            if (not 0<=pivot.index<len(raw) or pivot.confirmed_at is None
                or pivot.confirmed_at>request.as_of or pivot.extreme_at>request.bar_end_at):
                invalid_pivots.append([scenario.scenario_id, wave.label, pivot.index])
    checks["displayed_completed_pivots_time_and_index"] = not invalid_pivots
    proof_states = dict(Counter(s.structure.status if s.structure else "NO_PROOF"
                                for s in result.scenarios))
    proof_depths = [dict(scenario=s.scenario_id, status=s.structure.status,
                         requested=s.structure.requested_depth, verified=s.structure.verified_depth,
                         nodes=len(s.structure.nodes)) for s in result.scenarios if s.structure]
    checked_points = 0
    out_of_clock_points = []
    for scenario in result.scenarios:
        if not scenario.structure:
            continue
        for node in scenario.structure.all_proof_nodes():
            for point in node.points:
                checked_points += 1
                if any(t is not None and t > request.bar_end_at for t in
                       (point.extreme_bar_end_at, point.confirmation_bar_end_at)) or (
                    point.pivot.confirmed_at is not None and point.pivot.confirmed_at > request.as_of
                ):
                    out_of_clock_points.append([scenario.scenario_id,node.node_id,point.point_id])
    checks["proof_market_and_nominal_cutoffs"] = not out_of_clock_points
    if run_report is None:
        directory = publish_report(result, prepared, out, formats=("md","html"))
        reread = AnalysisResult.model_validate_json((directory / "analysis.json").read_bytes())
        checks["result_identity_after_public_archive_read"] = (
            reread.mode == FROZEN and reread.result_digest == result.result_digest ==
            digest(reread.model_dump(mode="json",exclude={"mode","result_digest","run_id","analyzed_at"})))
        checks["no_live_issuance_file"] = not (directory / "issuance.json").exists()
        additional = {"decision_type":"analysis", "archive":str(directory.relative_to(out))}
    else:
        brief = run_report.brief
        directory = publish_brief(run_report, out, formats=("md","html"))
        saved, saved_result = read_brief_report(directory,expected_digest=brief.brief_digest)
        checks["result_identity_after_public_archive_read"] = (
            saved_result.result_digest == result.result_digest and saved.mode == saved_result.mode == FROZEN
            and saved.last_bar_end_at == request.bar_end_at and saved.evidence_as_of is None)
        checks["matches_prior_brief_digest"] = brief.brief_digest == prior_result["brief_digest"]
        checks["no_live_issuance_file"] = read_issuance(directory,saved) is None and not (
            directory/"issuance.json").exists()
        local = out / "state"
        history = HistoryStore(local)
        history.register(saved,directory)
        (row,) = history.query(saved.symbol,mode=FROZEN,timeframe=saved.timeframe)
        checks["history_roundtrip"] = history.load(row).brief_digest == saved.brief_digest
        checks["history_does_not_return_as_live"] = not history.query(
            saved.symbol,mode="LIVE",timeframe=saved.timeframe)
        checks["no_operational_forecast_from_frozen_input"] = saved.forecast_status != "APPROVED"
        if saved.outlook is not None and saved.outlook.status == "AVAILABLE":
            o = saved.outlook
            required_horizon, required_unit = ((5,"BARS") if saved.timeframe.endswith("m")
                                              else (2,"WEEKS") if saved.timeframe == "1w"
                                              else (5,"SESSIONS"))
            checks["declared_outlook_length_and_order"] = (
                o.horizon == required_horizon == len(o.periods) and o.horizon_unit == required_unit
                and o.issued_at is not None and o.issued_at <= o.periods[0].start_at
                and all(a.end_at <= b.start_at for a,b in zip(o.periods,o.periods[1:]))
            )
        if saved.status == "INSUFFICIENT_DATA":
            checks["known_gap_no_report_cards"] = not saved.cards
        local_store = SnapshotStore(local)
        local_store.save(prepared)
        local_store.save(source)
        settlement = SettlementStore(local)
        settlement.register_brief(saved,directory)
        initial = compact_settlements(settlement.settle_brief(saved,directory,prepared))
        checks["prefix_only_has_no_matured_outcome"] = not any(
            row["outcome"] in {"UP","DOWN","RANGE","TARGET_FIRST","CONFIRMED_FIRST","INVALIDATED_FIRST",
                               "STAGE_EXIT_FIRST","AMBIGUOUS_SAME_BAR","EXPIRED"} for row in initial)
        subsequent = compact_settlements(settlement.settle_brief(saved,directory,source))
        checks["same_source_label_rerun_idempotent"] = subsequent == compact_settlements(
            settlement.settle_brief(saved,directory,source))
        additional = {
            "decision_type":"brief", "brief_digest":saved.brief_digest, "brief_status":saved.status,
            "archive":str(directory.relative_to(out)), "history_mode":row["mode"],
            "background_state":saved.background_state,"weekly_state":saved.weekly_state,
            "forecast_status":saved.forecast_status,"issues":[issue.code for issue in saved.issues],
            "source_fetched_at":source.provenance.fetched_at,
            "signal_observed_at":tail.observed_at,
            "outlook":({"status":saved.outlook.status,"unit":saved.outlook.horizon_unit,
                         "periods":len(saved.outlook.periods)} if saved.outlook else None),
            "cards":len(saved.cards), "index_guidance_tracks":len(
                saved.index_guidance.tracks if saved.index_guidance else ()),
            "settlement_on_prefix":initial, "settlement_on_original_snapshot":subsequent,
        }
    if cell_id == "cn-drop":
        additional["structured_label_cutoff_comparison"] = compare_label_cutoffs(source,prepared,saved)
    files=verify_report_files(directory)
    assert sha(source_files/"manifest.json")==cell["source_manifest_sha256"]
    receipt={
        "id":cell_id,"mode":FROZEN,"market_cutoff":request.as_of,"bar_end":tail.end_at,
        "source":sample,"source_manifest_sha256":cell["source_manifest_sha256"],
        "settings_sha256":sha(PROFILE),"package_sha256":SOURCE_SHA,
        "prepared_snapshot_id":prepared.snapshot_id,"bare_prepared_snapshot_id":bare_prepared.snapshot_id,
        "prepared_bars":len(raw),"attached_auxiliary_bars":len(prepared.auxiliary),
        "prepared_source_gaps":len(missing_intervals(prepared)),"prepared_tail_bar_id":tail.bar_id,
        "result_digest":result.result_digest,"status":result.status,"candidates":len(result.scenarios),
        "engine_version":result.engine_version,"config_hash":result.config_hash,
        "search_truncated":result.diagnostics.search_truncated,
        "truncation_reason":result.diagnostics.truncation_reason,
        "proof_states":proof_states,"proof_depths":proof_depths,"checked_proof_points":checked_points,
        "out_of_clock_proof_points":out_of_clock_points,
        "checked_displayed_pivots":checked_pivots,"invalid_pivots":invalid_pivots,
        "prior":prior_ref,"archives":files,"checks":checks,"receipt_clock_control":controlled_receipt,**additional,
    }
    atomic_write(out/"receipt.json",canonical_json({**receipt,"audit_digest":digest(receipt)}))
    print("FROZEN_RESULT",cell_id,result.status,"checks",len(checks),"differences",
          sorted(key for key,passed in checks.items() if not passed),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cell")
    parser.add_argument("out",type=Path)
    parser.add_argument("installed",type=Path)
    args=parser.parse_args()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    started=perf_counter()
    with patch("socket.socket.connect",side_effect=AssertionError("network off during actual freeze")):
        run(args.cell,args.out,args.installed)
    print(f"elapsed {perf_counter()-started:.2f}s",flush=True)


if __name__ == "__main__":
    main()
```

## `verify-cell.py`

```python
from pathlib import Path
import hashlib, json, sys

cell, r, o = sys.argv[1:]
raw = Path(r).read_bytes()
record = json.loads(raw)
actual = record.pop("audit_digest")
expected = hashlib.sha256(json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
assert expected == actual and record["id"] == cell and record["mode"] == "FROZEN_DATA_REPLAY"
assert record["checks"], "No checks"
metrics = Path(o).read_text()
assert metrics.startswith("exit=0\n") and "\noom 0\n" in metrics and "\noom_kill 0\n" in metrics
assert "\nmemory.swap.peak\n0\n" in metrics
print(cell, record["status"], actual, flush=True)
```

## `verify-frozen-receipts.py`

```python
from pathlib import Path
from collections import Counter
import argparse, hashlib, json, re

parser=argparse.ArgumentParser()
parser.add_argument('--terminal',action='store_true')
parser.add_argument('--out',type=Path)
args=parser.parse_args()
w=Path(__file__).resolve().parent
report=Path('docs/reviews/ba9d0ae-full-audit')
source=json.loads((report/'frozen-inputs.json').read_bytes())
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
cdigest=lambda r:hashlib.sha256(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(',',':'),allow_nan=False).encode()).hexdigest()
receipts=[]
incomplete=[]
for c in source['cells']:
    i=c['id']
    attempts=[]
    accepted=[]
    for log in sorted(w.glob(f'{i}-*-systemd.log')):
        tag=log.name.removesuffix('-systemd.log')
        paths=list(w.glob(f'{tag}-scope-*/outcome.log'))
        trace=w/f'{tag}-cgroup.jsonl'
        attempt=w/'run'/tag
        stages=attempt/'stages.jsonl'
        attempt_row={
            'tag':tag,'systemd_journal_sha256':sha(log),'cgroup_trace_sha256':sha(trace),
            'checkpoints':([json.loads(line) for line in stages.read_text().splitlines()] if stages.exists() else []),
        }
        if not paths:
            attempt_row['outcome']='OOM_KILL' if 'oom-kill' in log.read_text() else 'NO_TERMINAL_CGROUP_MEASUREMENT'
            attempts.append(attempt_row)
            continue
        o,=paths
        s=o.read_text()
        nums=lambda key:int(re.search(rf'(?m)^{re.escape(key)}\n(\d+)',s)[1])
        elapsed=re.search(r'Elapsed \(wall clock\) time .*: (\S+)$',(o.parent/'task.log').read_text(),re.M)
        values=tuple(map(float,elapsed[1].split(':'))) if elapsed else ()
        terminal={
            'exit_code':int(re.search(r'(?m)^exit=(\d+)',s)[1]),
            'cgroup_peak_bytes':nums('memory.peak'),'cgroup_swap_peak_bytes':nums('memory.swap.peak'),
            'memory_events':{k:int(v) for k,v in re.findall(r'(?m)^(\w+) (\d+)$',s)},
            'seconds':round(sum(v*60**j for j,v in enumerate(reversed(values))),2) if values else None,
            'outcome_sha256':sha(o),
        }
        limits=(o.parent/'limits.log').read_text()
        assert '\nmemory.max\n2415919104\n' in limits and '\nmemory.swap.max\n0\n' in limits
        assert '\nRLIMIT_AS_KiB=unlimited\n' in limits
        attempt_row.update(outcome='COMPLETED' if terminal['exit_code']==0 else 'FAILED_ATTEMPT',terminal=terminal)
        attempts.append(attempt_row)
        if terminal['exit_code']!=0:
            continue
        r=json.loads((attempt/'receipt.json').read_bytes())
        expect=r.pop('audit_digest')
        assert cdigest(r)==expect
        assert r['id']==i and r['source_manifest_sha256']==c['source_manifest_sha256']
        assert r['bare_prepared_snapshot_id']==c['prepared_snapshot_id']
        assert terminal['memory_events']['oom']==terminal['memory_events']['oom_kill']==0
        assert terminal['cgroup_swap_peak_bytes']==0
        assert [s['stage'] for s in attempt_row['checkpoints']]==['INPUT_VERIFIED','ANALYZED']
        a=attempt/r['archive']
        assert sha(a/'manifest.json')==r['archives']['manifest_sha256']
        assert {p.name:sha(p) for p in a.iterdir() if p.is_file() and p.name!='manifest.json'}==r['archives']['files']
        accepted.append({**r,'audit_digest':expect})
    if not accepted:
        incomplete.append(i)
        continue
    assert len(accepted)==1
    receipts.append({**accepted[0],'attempts':attempts})
assert len(receipts)+len(incomplete)==len(source['cells'])==10
record={
    'baseline':source['baseline'],'source_registration_sha256':sha(report/'frozen-inputs.json'),
    'condition':'Source locked and actual wheel run. Evidence mode FROZEN_DATA_REPLAY. Not release certification.',
    'memory_max_bytes':2415919104,'memory_swap_max_bytes':0,'timeout_seconds':220,'timeout_grace_seconds':12,
    'complete':not incomplete,'cells_expected':len(source['cells']),'cells_completed':len(receipts),
    'case_status_counts':dict(Counter(r['status'] for r in receipts)),
    'differences':[{'case':r['id'],'checks':[k for k,v in r['checks'].items() if not v]}
                   for r in receipts if not all(r['checks'].values())],
    'incomplete':incomplete,'receipts':receipts,
}
if args.terminal: assert not incomplete
if args.out:
    args.out.write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({k:v for k,v in record.items() if k!='receipts'},ensure_ascii=False))
```

## `protocol-check.py`

```python
import json
from collections import Counter
from datetime import date
from pathlib import Path

import yaml

from elliottwaver.config import Settings
from elliottwaver.evaluation.decisions import _load_protocol
from elliottwaver.evaluation.index_research import _protocol as load_trading
from elliottwaver.evaluation.forward import holdout_plan
from elliottwaver.evaluation.theory_grid import load_theory_grid, read_sealed_grid
from elliottwaver.util import canonical_json, digest

root=Path('docs/protocols')
coverage=Path('docs/reviews/ba9d0ae-full-audit/coverage.tsv')
paths=[Path(row.split('\t')[-1]) for row in coverage.read_text().splitlines()[1:]
       if row.split('\t')[0:2]==['07','protocol'] and Path(row.split('\t')[-1]).suffix in {'.json','.yaml'}]
records=[]
for p in paths:
    row={'path':str(p),'check':'static-parse','operational_claim':'NONE_FROM_CONFIG_ONLY'}
    r=yaml.safe_load(p.read_bytes()) if p.suffix=='.yaml' else json.loads(p.read_bytes())
    row['data_fingerprint']=digest(r)
    name=p.name
    if {'protocol_version','samples','grid','events'}<=r.keys():
        row['check']='evaluation.decisions._load_protocol'
        row['samples']=len(r['samples'])
        row['events']=r['events']
        row['grid']=r['grid']
        row['timeframe']=r.get('timeframe','automatic')
        row['sample_timeframes']=dict(Counter(s['source_timeframe'] for s in r['samples']))
        row['evidence_declaration']=r.get('evaluation_mode',r.get('evidence_mode',r.get('evidence_class')))
        if 'splits' in r:
            row['test']=r['splits']['test']
        try:
            _load_protocol(p)
            row['result']='ACCEPTED_AT_LOAD_ONLY'
        except Exception as exc:
            row['result']='REJECTED_AT_LOAD'
            row['exception']=f'{type(exc).__name__}: {exc}'
    elif name=='elliott-wave-history-v1.yaml':
        model=load_theory_grid(p)
        row.update(check='load_theory_grid',sample_count=len(model.samples),result='ACCEPTED_AT_LOAD_ONLY')
    elif name=='elliott-wave-history-grid-v1.json':
        sealed=read_sealed_grid(p,load_theory_grid(root/'elliott-wave-history-v1.yaml'))
        row.update(check='read_sealed_grid',slots=len(sealed['slots']),grid_digest=sealed['grid_digest'],
                   result='SEALED_GRID_INTEGRITY_VERIFIED_NOT_REPLAYED',
                   by_status=dict(Counter(s['status'] for s in sealed['slots'])),
                   by_split=dict(Counter(s['split'] for s in sealed['slots'])))
    elif name=='single-index-etf-shadow-template-v1.json':
        try:
            model=load_trading(p)
            row.update(check='index_research._protocol',grid_slots=len(model.grid),
                       first_cutoff=model.grid[0].cutoff,mode=model.mode,result='ACCEPTED_AT_LOAD_ONLY')
        except Exception as exc:
            row.update(check='index_research._protocol',result='REJECTED_AT_LOAD',exception=f'{type(exc).__name__}: {exc}')
    elif name=='search-usability-v091.yaml':
        settings=Settings(**r)
        row.update(check='Settings',engine=settings.analysis.engine_profile,result='ACCEPTED_AT_LOAD_ONLY')
    else:
        row['check']='structured-registration-review'
        row['result']='REGISTRATION_ONLY'
        row['kind']=r.get('kind',r.get('stage'))
        row['object_counts']={key:len(value) for key,value in r.items() if isinstance(value,(list,dict))}
    records.append(row)
print(canonical_json(records))
for row in records:
    if row['result']=='REJECTED_AT_LOAD':
        print(row['path'],row['exception'],file=__import__('sys').stderr)
```

## `run-cli.sh`

```bash
#!/bin/bash
set -euo pipefail
root=/home/ss/codex_ws/EliotBot
audit=/tmp/elliottwaver-audit-ba9d0ae
work=$audit/b07
installed=$audit/b06/wheel-stage/installed
python=$root/.venv/bin/python
cd "$root"
[[ $(git rev-parse HEAD) == ba9d0ae9441ee895d988f8147f5af41bd5cf4813 ]]
for cell; do
    [[ "$cell" =~ ^(cn-weekly|ndx-known-gap|us-intraday|us-intraday-mature)$ ]]
    n=1
    while [[ -e "$work/run/cli-$cell-$n" || -e "$work/cli-$cell-$n-systemd.log" ]]; do n=$((n+1)); done
    tag=cli-$cell-$n
    unit=elliottwaver-audit-ba9d0ae-b07-$tag
    "$python" "$audit/b06/monitor-cgroup.py" "$unit.scope" "$work/$tag-cgroup.jsonl" &
    observer=$!
    set +e
    systemd-run --user --scope --quiet --unit="$unit" -p MemoryMax=2304M -p MemorySwapMax=0 -- \
        /bin/bash "$audit/b03/scope-metrics.sh" "$work" "$tag" 220s \
        /usr/bin/env PYTHONPATH="$installed" "$python" "$work/frozen-cli.py" "$cell" "$work/run/$tag"
    status=$?
    sleep 1
    if kill -0 "$observer" 2>/dev/null; then kill "$observer" 2>/dev/null; fi
    wait "$observer" 2>/dev/null
    set -e
    journalctl --user --unit="$unit.scope" --no-pager --output=short-iso > "$work/$tag-systemd.log"
    if [[ "$status" != 0 ]]; then exit "$status"; fi
    [[ -f "$work/run/$tag/receipt.json" ]]
done
```

## `frozen-cli.py`

```python
"""Isolated actual Typer invocation on one of the frozen acceptance cells."""
import hashlib, json, os, sys
from pathlib import Path
from unittest.mock import patch
import pyarrow as pa
import yaml
from typer.testing import CliRunner
from elliottwaver.cli.main import app
from elliottwaver.service import prepare_bundle
from elliottwaver.data.quality import missing_intervals
from elliottwaver.config import Settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest

root=Path('/home/ss/codex_ws/EliotBot')
r=json.loads((root/'docs/reviews/ba9d0ae-full-audit/frozen-inputs.json').read_bytes())
profile=root/'docs/protocols/search-usability-v091.yaml'
cell_id,out=sys.argv[1],Path(sys.argv[2]).resolve()
assert cell_id in ('cn-weekly','ndx-known-gap','us-intraday','us-intraday-mature')
assert package_source_digest()=='ceaff8487ed456e64739a243b51c80848863718781d130a39f25c4b84c88a356'
pa.set_cpu_count(1); pa.set_io_thread_count(1)
out.mkdir()
cache=out/'cache'
output=out/'reports'
cfg=out/'config.yaml'
values=yaml.safe_load(profile.read_bytes())
values['cache']=dict(directory=str(cache))
cfg.write_text(yaml.safe_dump(values))
assert Settings(**values).cache.directory==cache
source=SnapshotStore(cache)
(source.root/'snapshots').mkdir()
entry,=[c for c in r['cells'] if c['id']==cell_id.removesuffix('-mature')]
sample=entry['source']
snapshot=sample['snapshot_id']
(source.root/'snapshots'/snapshot).symlink_to(root/sample['root']/'snapshots'/snapshot,target_is_directory=True)
request=AnalysisRequest.model_validate(entry['request'])
bundle=source.load(snapshot)
requested=prepare_bundle(request,bundle)
paired={raw.end_at:(raw,adjusted) for raw,adjusted in zip(bundle.raw_bars,bundle.bars,strict=True)}
after=[(raw,adjusted) for end,(raw,adjusted) in paired.items() if request.bar_end_at<end<=request.as_of]
pending=[{'bar_id':raw.bar_id,'end':raw.end_at,'paired_usable_at':max(raw.usable_at,adjusted.usable_at)}
         for raw,adjusted in after]
assert all(item['paired_usable_at']>request.as_of for item in pending)
cutoff=max(item['paired_usable_at'] for item in pending) if cell_id.endswith('-mature') else request.as_of
no_slot=request.model_copy(update={'bar_end_at':None,'as_of':cutoff})
unpinned=prepare_bundle(no_slot,bundle)
if not cell_id.endswith('-mature'):
    assert unpinned.raw_bars[-1].bar_id==entry['prepared_tail_bar_id']
    assert unpinned.raw_bars==requested.raw_bars and unpinned.bars==requested.bars
requested_input={'snapshot_id':requested.snapshot_id,'tail':requested.raw_bars[-1].bar_id,
                 'gaps':len(missing_intervals(requested)),'warnings':requested.provenance.warnings}
unpinned_input={'snapshot_id':unpinned.snapshot_id,'tail':unpinned.raw_bars[-1].bar_id,
                'gaps':len(missing_intervals(unpinned)),'warnings':unpinned.provenance.warnings}
args=[entry['entrypoint'],request.symbol,'--offline','--snapshot',snapshot,'--as-of',cutoff.isoformat(),
      '--timeframe',request.timeframe,'--config',str(cfg),'--output-dir',str(output),'--format','md','--json']
os.chdir(out)
with patch('socket.socket.connect',side_effect=AssertionError('no network in offline audit')):
    result=CliRunner().invoke(app,args)
(out/'stdout.json').write_text(result.stdout)
(out/'stderr.txt').write_text(result.stderr)
if result.exit_code not in (0,3):
    print(result.exception,result.stderr,flush=True)
    raise RuntimeError(f'CLI returned {result.exit_code}')
payload=json.loads(result.stdout)
record={'cell':cell_id,'arguments':args,'exit_code':result.exit_code,'status':payload['status'],
        'mode':payload['mode'],'result_digest':payload['result_digest'],'brief_digest':payload.get('brief_digest'),
        'evidence_as_of':payload.get('evidence_as_of'),'input_snapshot_id':payload['input_snapshot_id'],
        'archives':[str(p.relative_to(output)) for p in output.rglob('manifest.json')],
        'no_issuance_file':not list(output.rglob('issuance.json')),
        'input_with_exact_slot':requested_input,'input_with_market_cutoff_only':unpinned_input,
        'later_bars_already_complete_but_not_yet_usable':pending,
        'status_diagnostics':tuple(x['code'] for x in payload.get('issues',()))}
assert record['mode']=='FROZEN_DATA_REPLAY' and record['evidence_as_of'] is None and record['no_issuance_file']
if cell_id=='cn-weekly':
    assert (record['status'],result.exit_code)==('OK',0)
if cell_id=='ndx-known-gap':
    assert result.exit_code==3 and record['status'] in {'INSUFFICIENT_DATA','STALE_DATA'}
assert len(record['archives'])==1
atomic_write(out/'receipt.json',canonical_json({**record,'receipt_digest':digest(record)}))
print(record['cell'],record['status'],record['exit_code'],flush=True)
```
