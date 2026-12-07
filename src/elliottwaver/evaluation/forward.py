"""Verified live report receipts and the precommitted portion of a holdout protocol."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from elliottwaver.errors import InputError
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.wave import AnalysisResult
from elliottwaver.util import digest
from elliottwaver.visualization.brief_formatter import (
    read_brief_report_components,
    read_issuance,
)


@dataclass(frozen=True)
class LiveReport:
    brief: Brief
    readable_at: datetime
    analysis: AnalysisResult
    weekly_analysis: AnalysisResult | None


def matches_issued_analysis(current: AnalysisResult, archived: AnalysisResult) -> bool:
    """Compare against an analysis already authenticated by its archive."""
    if current.mode != archived.mode:
        return False
    if current.result_digest == archived.result_digest:
        return True
    payload = current.model_dump(
        mode="json", exclude={"run_id", "result_digest", "analyzed_at", "mode"}
    )
    if archived.last_bar_end_at is None:
        # Earlier catalogs did not bind this additive field.
        payload.pop("last_bar_end_at", None)
    if current.engine_version != archived.engine_version:
        # This is receipt verification, not model compatibility. Permit the
        # known predecessor only if every business field still hashes identically.
        predecessor = current.engine_version.replace("/projection-v6/", "/projection-v5/", 1)
        if predecessor != archived.engine_version:
            return False
        payload["engine_version"] = predecessor
    return digest(payload) == archived.result_digest


def holdout_plan(protocol: dict) -> dict:
    """Freeze the cohort and rules before the identities of future snapshots are known."""
    return {
        **{key: value for key, value in protocol.items() if key not in {"samples", "data_status"}},
        "samples": [
            {key: value for key, value in sample.items() if key != "snapshot_id"}
            for sample in protocol["samples"]
        ],
    }


def live_receipt_key(
    symbol: str,
    timeframe: str,
    session: date | str,
    bar_end: datetime | str | None = None,
    *,
    session_scope: dict | None = None,
) -> tuple[str, ...]:
    if timeframe.endswith("m"):
        end = datetime.fromisoformat(bar_end) if isinstance(bar_end, str) else bar_end
        if end is None or end.utcoffset() is None:
            raise InputError("Intraday live receipt requires a timezone-aware bar end")
        key = (symbol, timeframe, end.astimezone(UTC).isoformat())
    else:
        key = (symbol, timeframe, str(session))
    if session_scope is None:
        return key
    return (
        *key,
        *(session_scope[name] for name in ("profile", "instrument_id", "feed", "adjustment")),
    )


def live_reports(root: Path, *, allow_empty: bool = False) -> dict[tuple[str, ...], LiveReport]:
    receipts = {}
    found = False
    for body in sorted(root.rglob("brief.json")):
        if any(part.startswith(".") for part in body.relative_to(root).parts[:-1]):
            continue
        found = True
        brief, result, weekly = read_brief_report_components(body.parent)
        if brief.mode != "LIVE" or result.mode != "LIVE" or brief.retrospective:
            continue
        readable_at = read_issuance(body.parent, brief)
        if readable_at is None:
            continue
        profile = result.instrument.scoped_us_calendar
        key = live_receipt_key(
            brief.symbol,
            brief.timeframe,
            brief.market_asof,
            brief.last_bar_end_at,
            session_scope=(
                {
                    "profile": profile,
                    "instrument_id": result.instrument.instrument_id,
                    "feed": brief.feed,
                    "adjustment": brief.adjustment,
                }
                if profile
                else None
            ),
        )
        previous = receipts.get(key)
        if previous is not None and previous.brief.brief_digest != brief.brief_digest:
            raise InputError(f"Multiple live decisions for {key}; select the issued reports")
        if previous is None or readable_at < previous.readable_at:
            receipts[key] = LiveReport(brief, readable_at, result, weekly)
    if not receipts and (found or not allow_empty):
        raise InputError(f"No verified live decision reports in {root}")
    return receipts
