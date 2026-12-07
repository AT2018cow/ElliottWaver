"""OHLC-only review packets, separate from candidate-driven label exports."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import shutil
import tempfile
from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from decimal import Decimal
from itertools import pairwise
from operator import attrgetter
from pathlib import Path
from secrets import token_hex
from typing import Literal, get_args

from pydantic import Field, model_validator

from elliottwaver.data.calendar import load_calendar
from elliottwaver.data.periods import bar_available
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.evaluation.theory_grid import TheoryGridProtocol, TheorySlot, scoped_observations
from elliottwaver.evaluation.theory_seal import TheoryCandidateSeal
from elliottwaver.schemas.market import AnalysisRequest, Bar, Contract, MarketDataBundle
from elliottwaver.schemas.wave import Degree, Pattern
from elliottwaver.util import atomic_write, canonical_json, digest

BLIND_VERSION = "theory-blind-ohlc-v1"
Scope = Literal["DEVELOPMENT_ONLY", "DAY_USE_REVIEW", "FROZEN_HOLDOUT"]


class ReviewEndpoint(Contract):
    bar: int = Field(ge=1)
    side: Literal["HIGH", "LOW"]
    label: str = Field(min_length=1, max_length=20)


class ReviewCount(Contract):
    role: Literal["PRIMARY", "ALTERNATE"]
    pattern: Pattern
    degree: Degree
    stage: Literal["COMPLETE", "DEVELOPING", "UNDETERMINED"]
    endpoints: tuple[ReviewEndpoint, ...] = Field(min_length=2)

    @model_validator(mode="after")
    def chronology(self):
        bars = tuple(point.bar for point in self.endpoints)
        if bars != tuple(sorted(set(bars))):
            raise ValueError("endpoint bars must strictly increase")
        return self


class ReviewLabel(Contract):
    case_id: str = Field(pattern=r"^[a-f0-9]{24}$")
    status: Literal["REVIEWED", "ABSTAIN"]
    counts: tuple[ReviewCount, ...]
    uncertainty: str = Field(max_length=2000)

    @model_validator(mode="after")
    def independent_count(self):
        if self.status == "ABSTAIN":
            if self.counts or not self.uncertainty.strip():
                raise ValueError("abstention needs a reason and no guessed count")
        elif not self.counts or sum(c.role == "PRIMARY" for c in self.counts) != 1:
            raise ValueError("reviewed case needs one primary count")
        return self


class ReviewSubmission(Contract):
    version: Literal[BLIND_VERSION]
    packet_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewer: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    cases: tuple[ReviewLabel, ...]


def select_review_slots(
    protocol: TheoryGridProtocol,
    grid: dict,
    development: tuple[str, ...] = (),
    *,
    day_use: tuple[str, ...] = (),
) -> tuple[Scope, tuple[TheorySlot, ...]]:
    if development and day_use:
        raise ValueError("choose either development or day-use review slots")
    by_key = {
        row["key"]: TheorySlot.model_validate({k: v for k, v in row.items() if k != "key"})
        for row in grid["slots"]
    }
    samples = {sample.key: sample for sample in protocol.samples}

    def covered(slot: TheorySlot) -> bool:
        return (
            slot.sample in samples
            and (
                slot.timeframe == samples[slot.sample].timeframe
                or slot.session_scope is not None
                and (samples[slot.sample].timeframe, slot.timeframe) == ("1d", "1w")
            )
            and slot.status == "PRESENT"
            and not slot.missing_in_window
        )

    if day_use:
        if len(set(day_use)) != len(day_use) or any(
            key not in by_key
            or by_key[key].split not in {"development", "calibration"}
            or not covered(by_key[key])
            or by_key[key].available_bars < 2
            for key in day_use
        ):
            raise ValueError("day-use slots must be distinct covered non-holdout inputs")
        return "DAY_USE_REVIEW", tuple(by_key[key] for key in day_use)

    def eligible(slot: TheorySlot, split: str) -> bool:
        return (
            covered(slot)
            and slot.split == split
            and slot.available_bars >= protocol.performance.min_prefix_bars
        )

    if development:
        if len(set(development)) != len(development) or any(
            key not in by_key or not eligible(by_key[key], "development") for key in development
        ):
            raise ValueError("development slots must be distinct covered development inputs")
        return "DEVELOPMENT_ONLY", tuple(by_key[key] for key in development)
    requested = []
    for sample in samples:
        options = sorted(
            (
                slot.key
                for slot in by_key.values()
                if slot.sample == sample and eligible(slot, "holdout")
            ),
            key=lambda key: (digest([protocol.sampling_seed, key]), key),
        )
        limit = protocol.blind_cases_per_sample
        if len(options) < limit or grid["selection"][sample]["blind"] != options[:limit]:
            raise ValueError(f"blind holdout selection differs for {sample}")
        requested.extend(by_key[key] for key in options[:limit])
    return "FROZEN_HOLDOUT", tuple(requested)


def review_prefix(
    bundle: MarketDataBundle, slot: TheorySlot, window: int
) -> tuple[tuple[Bar, Bar], ...]:
    """Check the registered denominator against both raw and analysis prices."""
    if slot.session_scope is not None:
        return tuple(pair for pair, _ in _scoped_review_prefix(bundle, slot, window))
    if not (slot.start and slot.end and slot.cutoff and slot.signal_bar_id) or (
        slot.status != "PRESENT" or slot.timeframe != bundle.timeframe
    ):
        raise ValueError(f"ineligible blind slot {slot.key}")
    daily = slot.timeframe == "1d"
    if daily:
        expected = [s for s in bundle.sessions if bundle.bars[0].session_date <= s <= slot.session]
        coordinate = attrgetter("session_date")
    else:
        expected = [
            s for s in bundle.expected_bar_starts if bundle.bars[0].start_at <= s <= slot.start
        ]
        coordinate = attrgetter("start_at")
    by_key = {coordinate(a): (a, b) for a, b in zip(bundle.bars, bundle.raw_bars, strict=True)}
    if len(by_key) != len(bundle.bars):
        raise ValueError(f"duplicate source interval for {slot.key}")
    pairs = []
    for key in expected[-window:]:
        pair = by_key.get(key)
        if (
            not pair
            or not all(b.is_final and b.end_at <= slot.end for b in pair)
            or (bar_available(*pair, False) > slot.cutoff)
        ):
            raise ValueError(f"missing or unavailable expected bar for {slot.key}")
        pairs.append(pair)
    if not pairs or len(pairs) != slot.available_bars:
        raise ValueError(f"blind prefix denominator differs for {slot.key}")
    signal, raw = pairs[-1]
    if (
        signal.start_at != slot.start
        or signal.end_at != slot.end
        or signal.session_date != slot.session
        or raw.bar_id != slot.signal_bar_id
        or bar_available(signal, raw, False) != slot.cutoff
    ):
        raise ValueError(f"blind prefix did not end at the registered signal for {slot.key}")
    return tuple(pairs)


def _scoped_review_prefix(bundle, slot, window):
    scope = slot.session_scope
    if not (
        scope.matches(bundle)
        and slot.start
        and slot.end
        and slot.cutoff
        and slot.status == "PRESENT"
    ):
        raise ValueError(f"ineligible scoped blind slot {slot.key}")
    history = deque(maxlen=window)
    for observation in scoped_observations(
        bundle,
        slot.timeframe,
        bundle.bars[0].session_date,
        slot.session,
        scope.nominal_delay_minutes,
    ):
        market_slot = observation[0]
        if market_slot.start is not None and market_slot.start > slot.start:
            break
        history.append(observation)
    if not history:
        raise ValueError(f"scoped blind prefix is empty for {slot.key}")
    market_slot, state, available, raw = history[-1]
    if (
        state != "PRICED"
        or raw.bar_id != slot.signal_bar_id
        or available != slot.cutoff
        or (market_slot.day, market_slot.start, market_slot.end, market_slot.phase)
        != (slot.session, slot.start, slot.end, slot.phase)
        or (
            slot.constituent_sessions is not None
            and market_slot.sessions != slot.constituent_sessions
        )
    ):
        raise ValueError(f"scoped blind prefix differs from the frozen slot for {slot.key}")
    priced = []
    empty = 0
    for observed_slot, status, known, _raw in history:
        if status == "PRICED" and known <= slot.cutoff:
            priced.append(observed_slot)
        elif status == "VERIFIED_NO_TRADE" and known <= slot.cutoff:
            empty += 1
        else:
            raise ValueError(
                f"missing or late evidence inside the scoped blind prefix for {slot.key}"
            )
    if len(priced) != slot.available_bars or empty != slot.verified_empty_in_window:
        raise ValueError(f"scoped blind prefix denominator differs for {slot.key}")
    if bundle.timeframe != slot.timeframe:
        from elliottwaver.service import prepare_bundle

        bundle = prepare_bundle(
            AnalysisRequest(
                symbol=bundle.instrument.canonical_symbol,
                timeframe=slot.timeframe,
                mode="FROZEN_DATA_REPLAY",
                as_of=slot.cutoff,
                bar_end_at=slot.end,
            ),
            bundle,
        )
    pairs = {
        (bar.start_at, bar.end_at): (bar, original)
        for bar, original in zip(bundle.bars, bundle.raw_bars, strict=True)
    }
    return tuple((pairs[item.start, item.end], item.phase) for item in priced)


def _bars_csv(bars: tuple[Bar, ...], phases: tuple[str, ...] = ()) -> str:
    content = io.StringIO(newline="")
    writer = csv.writer(content, lineterminator="\n")
    columns = ("bar", "session", "open", "high", "low", "close")
    if phases:
        columns += ("exchange_phase", "interval_minutes", "gap_minutes")
    writer.writerow(columns)
    session = 0
    prior = None
    for pos, bar in enumerate(bars, 1):
        if bar.session_date != prior:
            session += 1
            prior = bar.session_date
        row = (pos, session, bar.open, bar.high, bar.low, bar.close)
        if phases:
            gap = (bar.start_at - bars[pos - 2].end_at).total_seconds() / 60 if pos > 1 else 0
            row += (phases[pos - 1], (bar.end_at - bar.start_at).total_seconds() / 60, gap)
        writer.writerow(row)
    return content.getvalue()


def _candles(bars: tuple[Bar, ...], tick: float) -> str:
    margin, height = 84, 385
    width = max(850, len(bars) * 4 + margin + 20)
    span = width - margin - 20
    bottom = min(bar.low for bar in bars)
    top = max(bar.high for bar in bars)
    span_ticks = math.ceil((top - bottom) / tick)
    stride = max(1, math.ceil(span_ticks / 5))
    floor_ticks = math.floor(bottom / tick)
    precision = max(0, -Decimal(str(tick)).normalize().as_tuple().exponent)

    def y(price: float) -> float:
        return 15 + (height - 60) * (1 - (price / tick - floor_ticks) / (stride * 6))

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" role="img" aria-label="线性价格 K 线图">',
        '<rect width="100%" height="100%" fill="white"/>',
    ]
    for i in range(7):
        price = (floor_ticks + i * stride) * tick
        row = y(price)
        svg.append(f'<path d="M{margin} {row:.2f}H{width - 10}" stroke="#e4e8eb"/>')
        svg.append(f'<text x="3" y="{row + 4:.2f}" font-size="12">{price:.{precision}f}</text>')
    step = span / len(bars)
    for i, bar in enumerate(bars, 1):
        x = margin + (i - 0.5) * step
        color = "#087e82" if bar.close >= bar.open else "#b63a48"
        svg.append(
            f'<path d="M{x:.2f} {y(bar.high):.2f}V{y(bar.low):.2f}" stroke="{color}"/>'
            f'<rect x="{x - step * 0.28:.2f}" y="{y(max(bar.open, bar.close)):.2f}" '
            f'width="{step * 0.56:.2f}" height="{max(1, abs(y(bar.open) - y(bar.close))):.2f}" '
            f'fill="{color}"><title>栏 {i} O={bar.open} H={bar.high} L={bar.low} C={bar.close}</title></rect>'
        )
        if i in {1, len(bars)} or (i % max(1, math.ceil(len(bars) / 12)) == 0):
            svg.append(
                f'<text x="{x:.2f}" y="{height - 9}" text-anchor="middle" font-size="12">{i}</text>'
            )
    return "\n".join([*svg, "</svg>"]) + "\n"


def _write_review(
    path: Path, packet_id: str, cases: list[dict], charts: dict, phases: dict
) -> None:
    path.mkdir()
    for name in ("charts", "data"):
        (path / name).mkdir()
    sections = []
    for row in cases:
        key = row["case_id"]
        bars = charts[key]
        atomic_write(path / f"data/{key}.csv", _bars_csv(bars, phases.get(key, ())))
        atomic_write(path / f"charts/{key}.svg", _candles(bars, row["tick_size"]))
        sections.append(
            f"<section><h2>{key} · {row['timeframe']} · {len(bars)} 栏</h2>"
            f'<p>最小报价单位 {row["tick_size"]}。<a href="data/{key}.csv">栏号与价格表</a>'
            + ("。价格表含匿名交易阶段、栏时长与两栏空档。" if key in phases else "")
            + "</p>"
            f'<div class="chart"><img src="charts/{key}.svg" alt="线性价格 K 线图"></div></section>'
        )
    names = "、".join(get_args(Degree))
    atomic_write(
        path / "index.html",
        '<!doctype html><html lang="zh"><meta charset="utf-8"><title>经典波浪独立读图</title>'
        "<style>body{font:16px system-ui;margin:24px;color:#253039}.chart{overflow:auto}</style>"
        "<h1>经典波浪独立读图</h1><p>请只用本材料。图上是线性价格，自 1 编号。"
        "先标正统端点、浪位和浪级，再补充备选或不可判信息。每案可留一套主选和任意备选，"
        "没有可判断数法时记录弃权理由。不要查看该时点的引擎输出或外部行情。</p>"
        f'<p>可选浪级：{names}。浪型：{"、".join(get_args(Pattern))}。<a href="labels-template.json">填写模板</a></p>'
        + "".join(sections)
        + "</html>\n",
    )
    atomic_write(
        path / "index.json",
        canonical_json({"version": BLIND_VERSION, "packet_id": packet_id, "cases": cases}) + "\n",
    )
    atomic_write(
        path / "labels-template.json",
        json.dumps(
            {
                "version": BLIND_VERSION,
                "packet_id": packet_id,
                "reviewer": "",
                "cases": [
                    dict(case_id=row["case_id"], status="", counts=[], uncertainty="")
                    for row in cases
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
    )


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export_review_packet(
    protocol: TheoryGridProtocol,
    grid: dict,
    root: Path,
    output: Path,
    *,
    development: tuple[str, ...] = (),
    day_use: tuple[str, ...] = (),
    candidate_seal: dict | None = None,
) -> dict:
    scope, slots = select_review_slots(protocol, grid, development, day_use=day_use)
    if (scope == "FROZEN_HOLDOUT") != (candidate_seal is not None):
        raise ValueError("only holdout uses and requires a verified candidate seal")
    if candidate_seal is not None and (
        TheoryCandidateSeal.model_validate(candidate_seal).grid_digest != grid["grid_digest"]
    ):
        raise ValueError("blind candidate seal does not match the grid")
    if output.exists():
        raise ValueError("blind packet directory already exists")
    private, cases, charts, phases = {}, [], {}, {}
    nonce = token_hex(16)
    packet_id = digest(
        [BLIND_VERSION, grid["grid_digest"], scope, nonce, [slot.key for slot in slots]]
    )
    for sample in protocol.samples:
        batch = [slot for slot in slots if slot.sample == sample.key]
        if not batch:
            continue
        bundle = SnapshotStore(root / sample.root).load(sample.snapshot_id)
        source = grid["samples"][sample.key]
        if (
            not sample.matches(bundle)
            or bundle.provenance.price_coordinate_id != source["price_coordinate_id"]
            or bundle.provenance.calendar_version != source["calendar_version"]
        ):
            raise ValueError(f"blind sample identity differs for {sample.key}")
        if sample.session_scope is not None:
            windows = protocol.decision_windows[
                "intraday" if sample.timeframe.endswith("m") else "daily"
            ]
            calendar = load_calendar(bundle.instrument, windows.development[0], windows.holdout[1])
            if calendar.version != sample.session_scope.calendar_version:
                raise ValueError(f"blind sample calendar differs for {sample.key}")
        for slot in batch:
            if slot.session_scope is not None:
                scoped = _scoped_review_prefix(bundle, slot, protocol.baseline.lookback_bars)
                pairs, phase_trace = zip(*scoped, strict=True)
            else:
                pairs = review_prefix(bundle, slot, protocol.baseline.lookback_bars)
                phase_trace = ()
            case = digest([nonce, slot.key])[:24]
            bars, raws = zip(*pairs, strict=True)
            private[case] = {
                "slot": slot.key,
                "sample": slot.sample,
                "snapshot_id": sample.snapshot_id,
                "raw_bar_ids": [bar.bar_id for bar in raws],
                "ohlc_sha256": hashlib.sha256(_bars_csv(bars, phase_trace).encode()).hexdigest(),
            }
            if slot.session_scope is not None:
                private[case].update(
                    session_scope=slot.session_scope.model_dump(mode="json"),
                    signal_phase=slot.phase,
                    timeframe=slot.timeframe,
                    split=slot.split,
                    decision_date=slot.session.isoformat(),
                    symbol=sample.symbol,
                    asset_type=sample.asset_type,
                    feed=sample.feed,
                    adjustment=sample.adjustment,
                    partition_key=digest([sample.symbol, slot.timeframe, slot.start, slot.end]),
                    frozen_case_key=digest(
                        [
                            sample.symbol,
                            sample.feed,
                            sample.adjustment,
                            slot.session_scope.profile,
                            slot.session_scope.instrument_id,
                            slot.session_scope.nominal_delay_minutes,
                            slot.timeframe,
                            slot.start,
                            slot.end,
                        ]
                    ),
                )
                phases[case] = phase_trace
            cases.append(
                {
                    "case_id": case,
                    "timeframe": slot.timeframe,
                    "tick_size": bundle.instrument.tick_size,
                    "bars": len(bars),
                }
            )
            charts[case] = bars
    if len(private) != len(slots):
        raise ValueError("an unexpected blind slot was omitted or duplicated")
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".blind-", dir=output.parent))
    try:
        cases.sort(key=lambda row: row["case_id"])
        _write_review(stage / "review", packet_id, cases, charts, phases)
        hashes = {
            str(p.relative_to(stage / "review")): _file_hash(p)
            for p in (stage / "review").rglob("*")
            if p.is_file()
        }
        receipt = dict(
            version=BLIND_VERSION,
            packet_id=packet_id,
            scope=scope,
            grid_digest=grid["grid_digest"],
            candidate_seal=candidate_seal,
            cases=private,
            reviewer_files=hashes,
        )
        receipt["receipt_digest"] = digest(receipt)
        atomic_write(stage / "receipt.private.json", canonical_json(receipt) + "\n")
        stage.rename(output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return receipt


def validate_review_submission(packet: Path, labels: Path) -> dict:
    receipt = json.loads((packet / "receipt.private.json").read_text())
    expected = receipt.pop("receipt_digest")
    if receipt["version"] != BLIND_VERSION or digest(receipt) != expected:
        raise ValueError("blind packet receipt identity differs")
    scope = receipt["scope"]
    candidate = receipt["candidate_seal"]
    if scope not in get_args(Scope) or ((candidate is not None) != (scope == "FROZEN_HOLDOUT")):
        raise ValueError("blind packet scope and candidate seal differ")
    seal = TheoryCandidateSeal.model_validate(candidate) if candidate is not None else None
    if seal is not None and seal.grid_digest != receipt["grid_digest"]:
        raise ValueError("blind packet grid differs from the candidate seal")
    reviewers = packet / "review"
    allowed_files = {"index.html", "index.json", "labels-template.json"}
    for case in receipt["cases"]:
        if not re.fullmatch(r"[a-f0-9]{24}", case):
            raise ValueError("unexpected case identity in blind receipt")
        allowed_files.update((f"charts/{case}.svg", f"data/{case}.csv"))
    actual_files = {
        str(path.relative_to(reviewers)) for path in reviewers.rglob("*") if path.is_file()
    }
    if allowed_files != receipt["reviewer_files"].keys() or allowed_files != actual_files:
        raise ValueError("blind reviewer file set differs")
    for name, sha in receipt["reviewer_files"].items():
        path = reviewers / name
        if (
            path.is_symlink()
            or not path.resolve().is_relative_to(reviewers.resolve())
            or _file_hash(path) != sha
        ):
            raise ValueError(f"blind reviewer file differs: {name}")
    submission = ReviewSubmission.model_validate_json(labels.read_bytes())
    case_ids = [row.case_id for row in submission.cases]
    if (
        submission.packet_id != receipt["packet_id"]
        or len(case_ids) != len(set(case_ids))
        or (set(case_ids) != receipt["cases"].keys())
    ):
        raise ValueError("submission must cover each frozen case exactly once")
    totals = Counter()
    witnesses = []
    scoped_results = []
    for label in submission.cases:
        case = receipt["cases"][label.case_id]
        source = case["raw_bar_ids"]
        if case["ohlc_sha256"] != receipt["reviewer_files"][f"data/{label.case_id}.csv"]:
            raise ValueError("blind case prices do not match the reviewer artifact")
        totals[case["sample"], label.status] += 1
        if case.get("session_scope"):
            scoped_results.append(
                {
                    "case_id": label.case_id,
                    "status": label.status,
                    **{
                        key: case[key]
                        for key in (
                            "frozen_case_key",
                            "partition_key",
                            "signal_phase",
                            "timeframe",
                            "split",
                            "decision_date",
                            "asset_type",
                            "symbol",
                            "feed",
                            "adjustment",
                            "session_scope",
                            "ohlc_sha256",
                        )
                    },
                    "observed_bar_count": len(source),
                }
            )
        for count in label.counts:
            if count.endpoints[-1].bar > len(source):
                raise ValueError(f"endpoint lies beyond cutoff for {label.case_id}")
            witnesses.append(
                dict(
                    case_id=label.case_id,
                    slot=case["slot"],
                    count=count.model_dump(mode="json"),
                    raw_bar_ids=[source[p.bar - 1] for p in count.endpoints],
                    **(
                        {"frozen_case_key": case["frozen_case_key"]}
                        if case.get("session_scope")
                        else {}
                    ),
                )
            )
    return {
        "state": "LABELS_RECORDED_NOT_SCORED",
        "scope": scope,
        "grid_digest": receipt["grid_digest"],
        "candidate_seal_digest": seal.seal_digest if seal else None,
        "packet_id": submission.packet_id,
        "receipt_digest": expected,
        "reviewer": submission.reviewer,
        "submission_digest": digest(submission.model_dump(mode="json")),
        "samples": [
            dict(sample=sample, status=status, cases=n)
            for (sample, status), n in sorted(totals.items())
        ],
        "witnesses": witnesses,
        **({"case_results": scoped_results} if scoped_results else {}),
    }


def import_scoped_reviews(reviews: Iterable[tuple[Path, Path]], output: Path) -> dict:
    """Join verified private packet results on their non-random frozen case identity."""
    if output.exists():
        raise ValueError("use a fresh path for the private scoped label dataset")
    cases = {}
    ratings = {}
    partitions = {}
    evidence = {}
    splits = {"development": "train", "calibration": "calibration", "holdout": "test"}
    for packet, labels in reviews:
        if output.resolve().is_relative_to(packet.resolve()):
            raise ValueError("keep the private label dataset outside the blind packet")
        checked = validate_review_submission(packet, labels)
        if not checked.get("case_results") or sum(
            row["cases"] for row in checked["samples"]
        ) != len(checked["case_results"]):
            raise ValueError("scoped label import requires fully scoped review packets")
        by_case = defaultdict(list)
        for witness in checked["witnesses"]:
            by_case[witness["case_id"]].append(witness)
        evidence[checked["packet_id"], checked["submission_digest"]] = {
            key: checked[key]
            for key in (
                "packet_id",
                "receipt_digest",
                "submission_digest",
                "candidate_seal_digest",
                "grid_digest",
                "scope",
            )
        }
        for row in checked["case_results"]:
            case_id = row["frozen_case_key"]
            split = splits[row["split"]]
            if partitions.setdefault(row["partition_key"], split) != split:
                raise ValueError("one market interval spans multiple recognition splits")
            case = {
                key: row[key]
                for key in (
                    "partition_key",
                    "signal_phase",
                    "timeframe",
                    "decision_date",
                    "asset_type",
                    "symbol",
                    "feed",
                    "adjustment",
                    "session_scope",
                    "ohlc_sha256",
                    "observed_bar_count",
                )
            }
            case.update(case_id=case_id, split=split, bars_available=True)
            # Inputs to the recognition model come from the identical blinded price artifact,
            # never from an annotator's chosen endpoints or the engine's preferred count.
            with (packet / "review" / "data" / f"{row['case_id']}.csv").open(newline="") as stream:
                prices = list(csv.DictReader(stream))
            closes = [float(item["close"]) for item in prices]
            highs = [float(item["high"]) for item in prices]
            lows = [float(item["low"]) for item in prices]
            if (
                len(closes) != row["observed_bar_count"]
                or not closes
                or not all(math.isfinite(value) and value > 0 for value in (*closes, *highs, *lows))
                or any(
                    not lo <= close <= hi for lo, close, hi in zip(lows, closes, highs, strict=True)
                )
            ):
                raise ValueError("recognition inputs do not match the observed price denominator")
            path = sum(abs(b - a) for a, b in pairwise(closes))
            case["blind_price_features"] = {
                "return": (closes[-1] - closes[0]) / closes[0],
                "range": (max(highs) - min(lows)) / closes[0],
                "path_efficiency": (closes[-1] - closes[0]) / path if path else 0.0,
            }
            if cases.setdefault(case_id, case) != case:
                raise ValueError("repeated recognition case has conflicting evidence or split")
            annotator = checked["reviewer"]
            witnesses = by_case[row["case_id"]]
            patterns = {item["count"]["pattern"] for item in witnesses}
            record = {
                "case_id": case_id,
                "annotator_id": annotator,
                "split": split,
                "selected_patterns": sorted(
                    "OTHER" if pattern == "WXYXZ" else pattern for pattern in patterns
                ),
                "abstain": row["status"] == "ABSTAIN",
                "direction": "ABSTAIN",
                "raw_endpoint_witnesses": [
                    {"count": item["count"], "raw_bar_ids": item["raw_bar_ids"]}
                    for item in witnesses
                ],
            }
            identity = case_id, annotator
            if ratings.setdefault(identity, record) != record:
                raise ValueError("repeated independent reviewer supplied conflicting labels")
    if not cases:
        raise ValueError("no scoped review cases were supplied")
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".scoped-recognition-", dir=output.parent))
    try:
        atomic_write(
            stage / "cases.json",
            canonical_json({"cases": [cases[key] for key in sorted(cases)]}) + "\n",
        )
        atomic_write(
            stage / "labels.json",
            canonical_json({"labels": [ratings[key] for key in sorted(ratings)]}) + "\n",
        )
        manifest = {
            "schema_version": "scoped-recognition-v1",
            "state": "LABELS_RECORDED_NOT_SCORED",
            "case_count": len(cases),
            "rating_count": len(ratings),
            "receipts": [evidence[key] for key in sorted(evidence)],
            "files": {name: _file_hash(stage / name) for name in ("cases.json", "labels.json")},
        }
        manifest["dataset_digest"] = digest(manifest)
        atomic_write(stage / "manifest.json", canonical_json(manifest) + "\n")
        stage.rename(output)
        return manifest
    finally:
        if stage.exists():
            shutil.rmtree(stage)
