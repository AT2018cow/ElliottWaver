"""Optional local research reference, kept outside briefs and issuance history."""

import json
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, Field

from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.market import Contract, USEquityCalendar, USNativeIndexCalendar
from elliottwaver.util import digest, package_source_digest


class BudgetRank(Contract):
    rank: int = Field(ge=1, le=3)
    before: Literal["UP", "DOWN", "UNKNOWN"] | None
    after: Literal["UP", "DOWN", "UNKNOWN"] | None
    changed: bool


class BudgetSessionScope(Contract):
    profile: USEquityCalendar | USNativeIndexCalendar
    instrument_id: str = Field(min_length=1)
    nominal_delay_minutes: int = Field(ge=0, le=120)


class BudgetReference(Contract):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    case_id: str
    symbol: str
    feed: str
    adjustment: str
    timeframe: Literal["1d"] = "1d"
    entrypoint: Literal["analyze", "brief"]
    mode: Literal["FROZEN_DATA_REPLAY", "LIVE_CLOCK_SIMULATION"]
    last_end_at: AwareDatetime
    market_session: date
    market_cutoff: AwareDatetime
    evidence_cutoff: AwareDatetime
    recorded_at: AwareDatetime
    source_hash: str
    baseline_identity: str | None = None
    old_limit: int = Field(gt=0)
    new_limit: Literal[8000]
    repeated: bool
    ranks: tuple[BudgetRank, ...] = Field(max_length=3)
    unexamined_ranks: tuple[int, ...] = Field(max_length=3)
    finding: Literal[
        "CHANGED", "UNCHANGED_IN_PAIR", "PARTIAL_RANK_COVERAGE", "NO_RANKED_CANDIDATES"
    ]
    session_scope: BudgetSessionScope | None = Field(None, exclude_if=lambda value: value is None)


def _brief_session_scope(brief: Brief) -> BudgetSessionScope | None:
    profile = brief.us_equity_calendar or brief.us_native_index_calendar
    evidence = brief.forecast_market
    if profile is None or evidence is None:
        return None
    return BudgetSessionScope(
        profile=profile,
        instrument_id=evidence.instrument_id,
        nominal_delay_minutes=evidence.nominal_delay_minutes,
    )


def budget_baseline_identity(brief: Brief) -> str:
    """Stable analytical basis only, with both cutoffs and optional analysis context."""
    return digest(
        (
            "brief-budget-basis-v1",
            brief.symbol,
            brief.timeframe,
            brief.feed,
            brief.adjustment,
            brief.mode,
            brief.as_of,
            brief.evidence_as_of,
            brief.source_snapshot_id,
            brief.input_snapshot_id,
            brief.result_digest,
            brief.config_hash,
            brief.engine_version,
            brief.price_coordinate_id,
            brief.weekly.result_digest if brief.weekly else None,
            brief.weekly_state,
            brief.background.result_digest if brief.background else None,
            brief.background_state,
            brief.window_comparison,
            brief.cards,
            brief.wave_relations,
        )
    )


def budget_cache_path(
    root: Path,
    symbol: str,
    feed: str,
    adjustment: str,
    *,
    baseline_identity: str | None = None,
    session_scope: BudgetSessionScope | None = None,
) -> Path:
    identity = (symbol, "1d", feed, adjustment)
    if session_scope is not None:
        identity += (session_scope,)
    series = root / "search-budget" / digest(identity)
    if baseline_identity is not None:
        return series / (digest(baseline_identity) + ".json")
    return series.with_suffix(".json")


def read_budget_reference(path: Path) -> BudgetReference | None:
    try:
        with path.open("rb") as stream:
            data = stream.read(8193)
        if len(data) > 8192:
            return None
        row = json.loads(data)
        if not isinstance(row, dict) or set(row) != {"reference", "digest"}:
            return None
        reference = BudgetReference.model_validate(row["reference"])
        if digest(reference) == row["digest"]:
            return reference
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _in_scope(row: BudgetReference, brief: Brief) -> bool:
    return (
        (row.symbol, row.feed, row.adjustment, row.timeframe)
        == (brief.symbol, brief.feed, brief.adjustment, brief.timeframe)
        and row.session_scope == _brief_session_scope(brief)
        and brief.last_bar_end_at is not None
        and row.last_end_at <= row.market_cutoff <= row.evidence_cutoff
        and row.last_end_at <= brief.last_bar_end_at
        and row.market_session <= brief.market_asof
        and row.market_cutoff <= brief.as_of
        and row.evidence_cutoff <= (brief.evidence_as_of or brief.as_of)
    )


def _exact_clock(row: BudgetReference, brief: Brief) -> bool:
    return (
        _in_scope(row, brief)
        and row.entrypoint == "brief"
        and (brief.mode, row.mode)
        in {("LIVE", "LIVE_CLOCK_SIMULATION"), ("FROZEN_DATA_REPLAY", "FROZEN_DATA_REPLAY")}
        and row.last_end_at == brief.last_bar_end_at
        and row.market_cutoff == brief.as_of
        and row.evidence_cutoff == (brief.evidence_as_of or brief.as_of)
    )


def _select_reference(brief: Brief, cache_root: Path) -> tuple[BudgetReference, str] | None:
    series = (brief.symbol, brief.feed, brief.adjustment)
    scope_binding = _brief_session_scope(brief)
    if scope_binding is None and (brief.us_equity_calendar or brief.us_native_index_calendar):
        return None
    fallback_path = budget_cache_path(cache_root, *series, session_scope=scope_binding)
    frozen = read_budget_reference(fallback_path)
    if frozen is not None and (frozen.mode != "FROZEN_DATA_REPLAY" or not _in_scope(frozen, brief)):
        frozen = None
    # Old frozen brief exports may only have a fallback file. Prefer the
    # separately keyed match, which cannot be displaced by a different cutoff.
    try:
        if fallback_path.with_suffix("").is_dir() or (frozen and _exact_clock(frozen, brief)):
            identity = budget_baseline_identity(brief)
            exact = read_budget_reference(
                budget_cache_path(
                    cache_root, *series, baseline_identity=identity, session_scope=scope_binding
                )
            )
            for row in (exact, frozen):
                if (
                    row is not None
                    and _exact_clock(row, brief)
                    and row.baseline_identity == identity
                    and row.source_hash == package_source_digest()
                ):
                    scope = (
                        "同输入离线时钟模拟，非实时验收"
                        if row.mode == "LIVE_CLOCK_SIMULATION"
                        else "同输入冻结对照"
                    )
                    return row, scope
    except OSError:
        pass
    if brief.mode == "LIVE" and frozen is not None:
        return frozen, f"历史冻结参考，非本次简报 · {frozen.entrypoint}"
    return None


def budget_reading(brief: Brief, cache_root: Path) -> str | None:
    if brief.timeframe != "1d" or brief.reading is None or brief.last_bar_end_at is None:
        return None
    selected = _select_reference(brief, cache_root)
    if selected is None:
        return None
    row, scope = selected
    parts = []
    biases = {"UP": "偏上", "DOWN": "偏下", "UNKNOWN": "未定", None: "无候选"}
    for item in row.ranks:
        if item.before != item.after:
            parts.append(f"排名 {item.rank} {biases[item.before]}→{biases[item.after]}")
        elif item.changed:
            parts.append(f"排名 {item.rank} 其他证据或条件变化")
        elif item.rank == 1 and item.before:
            parts.append("首位已比较项未变")
    if row.finding == "CHANGED" and not any(item.changed for item in row.ranks):
        parts.append("方向代表或其他诊断项有变化")
    elif row.finding == "NO_RANKED_CANDIDATES":
        parts.append("两侧均无可比较候选")
    if row.unexamined_ranks:
        parts.append("未检查排名 " + "/".join(map(str, row.unexamined_ranks)))
    if not parts:
        parts.append("已比较项未见变化")
    return (
        f"预算对照 · {scope} · {row.market_session} · "
        f"候选上限 {row.old_limit:,}→{row.new_limit:,} · "
        f"{'；'.join(parts)} · {'复跑一致' if row.repeated else '单次，未复跑'}"
    )
