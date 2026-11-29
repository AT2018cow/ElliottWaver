"""Capture two independent daily responses without changing operational routing."""

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from elliottwaver.config import DataConfig
from elliottwaver.data.calendar import bar_window, latest_analyzable, load_calendar
from elliottwaver.data.daily_readiness import DailyBarUnavailable, DailySourceFailed
from elliottwaver.data.eastmoney_daily import FEED, EastmoneyDailyProvider
from elliottwaver.data.index_daily_evidence import (
    CAPTURE_CALENDAR_LOOKBACK_DAYS,
    MIN_COMPARISON_SESSIONS,
    POLICY,
    PRIMARY_FEED,
    REPRESENTATIVES,
    compare_daily_basis,
)
from elliottwaver.data.router import route_symbol
from elliottwaver.data.sina_provider import SinaProvider
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import ElliottWaverError
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest


def _capture(instrument, start, target, cutoff, store, source):
    started = datetime.now(UTC)
    try:
        bundle = source.fetch(instrument, start, target, cutoff)
    except (ElliottWaverError, ValueError, KeyError, TypeError) as exc:
        readiness = (
            exc.readiness if isinstance(exc, (DailyBarUnavailable, DailySourceFailed)) else None
        )
        partial = exc.partial if isinstance(exc, DailyBarUnavailable) else None
        return None, {
            "state": "MISSING_SESSION" if isinstance(exc, DailyBarUnavailable) else "FAILED",
            "error": str(exc) if isinstance(exc, ElliottWaverError) else type(exc).__name__,
            "started_at": started,
            "finished_at": datetime.now(UTC),
            "observed_at": readiness.observed_at if readiness else None,
            "latest_session": readiness.latest_session if readiness else None,
            "partial_snapshot_id": store.save(partial) if partial is not None else None,
            "last_bar_id": partial.raw_bars[-1].bar_id if partial is not None else None,
        }
    saved = store.save(bundle)
    return bundle, {
        "state": "RECEIVED",
        "started_at": started,
        "finished_at": datetime.now(UTC),
        "observed_at": bundle.provenance.fetched_at,
        "latest_session": bundle.raw_bars[-1].session_date,
        "last_bar_id": bundle.raw_bars[-1].bar_id,
        "snapshot_id": saved,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", choices=REPRESENTATIVES)
    parser.add_argument("--out", type=Path, required=True, help="fresh evidence directory")
    args = parser.parse_args()
    config = DataConfig(total_fetch_deadline_seconds=25)
    instrument = route_symbol(args.symbol)
    cutoff = datetime.now(UTC)
    zone = ZoneInfo(instrument.timezone)
    today = cutoff.astimezone(zone).date()
    calendar = load_calendar(
        instrument, today - timedelta(days=CAPTURE_CALENDAR_LOOKBACK_DAYS), today
    )
    buffer = config.delayed_access_buffer_minutes
    target = latest_analyzable(calendar, instrument, cutoff, buffer, through=today)
    eligible = bar_window(calendar.session(target), instrument.market, buffer)[2]
    history = tuple(day for day in calendar.dates if day <= target)
    start = history[-(MIN_COMPARISON_SESSIONS + 2)]
    args.out.mkdir(parents=True, exist_ok=False)
    store = SnapshotStore(args.out / "source")
    primary, first = _capture(instrument, start, target, cutoff, store, SinaProvider(config))
    candidate, second = _capture(
        instrument, start, target, cutoff, store, EastmoneyDailyProvider(config)
    )
    finished = datetime.now(UTC)
    state = "INCOMPLETE_PAIR"
    comparison = None
    issue = None
    if primary is not None and candidate is not None:
        try:
            match = compare_daily_basis(
                primary,
                candidate,
                instrument,
                start=start,
                end=target,
                receipt_cutoff=finished,
                buffer_minutes=buffer,
            )
        except ElliottWaverError as exc:
            state, issue = "PAIR_REJECTED", str(exc)
        else:
            same_session_receipts = all(
                eligible
                <= outcome["started_at"]
                <= outcome["observed_at"]
                <= outcome["finished_at"]
                and outcome["observed_at"].astimezone(zone).date() == target
                for outcome in (first, second)
            )
            state = "OBSERVED_NORMAL_PAIR" if same_session_receipts else "HISTORICAL_OVERLAP"
            comparison = {"sessions": match.sessions, "max_delta": str(match.max_delta)}
    record = {
        "schema_version": "1.0",
        "policy": POLICY,
        "source_sha256": package_source_digest(),
        "state": state,
        "symbol": instrument.canonical_symbol,
        "exchange": instrument.exchange,
        "timezone": instrument.timezone,
        "start": start,
        "target": target,
        "calendar_version": calendar.version,
        "buffer_minutes": buffer,
        "eligible_at": eligible,
        "market_cutoff": cutoff,
        "evidence_cutoff": finished,
        "responses": {PRIMARY_FEED: first, FEED: second},
        "comparison": comparison,
        "issue": issue,
    }
    receipt = args.out / "capture.json"
    atomic_write(receipt, canonical_json({**record, "receipt_sha256": digest(record)}))
    print(f"{state} · {receipt}")
    return 0 if comparison is not None else 3


if __name__ == "__main__":
    raise SystemExit(main())
