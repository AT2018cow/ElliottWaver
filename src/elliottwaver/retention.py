"""Expire only registered operational reports after five exchange openings."""

import json
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.data.router import route_symbol
from elliottwaver.decision_records import expired_record, register_expiry
from elliottwaver.errors import ElliottWaverError
from elliottwaver.history import HistoryStore
from elliottwaver.multi_archive import Archive
from elliottwaver.util import digest
from elliottwaver.visualization.brief_charts import chart_root
from elliottwaver.visualization.brief_formatter import read_brief_report, read_issuance
from elliottwaver.visualization.publication_stamp import consume
from elliottwaver.visualization.report_formatter import read_analysis_archive
from elliottwaver.visualization.report_index import write_report_index

ERRORS = (ElliottWaverError, ValueError, OSError, sqlite3.Error, KeyError, TypeError)
REPORT_NAME = r"\d{4}-\d\d-\d\d_[a-f0-9]{64}"


def window_start(instrument, now: datetime):
    if now.utcoffset() is None:
        raise ValueError("缺少发布时区")
    today = session_date_at(instrument, now)
    calendar = load_calendar(instrument, today, today)
    begun = [s for s in calendar.sessions if s.trading_segments and s.first_trade_at <= now]
    if (
        len(begun) < 5
        or today > calendar.verified_through
        or any(begun[-5].date <= d <= today for d in calendar.unverified_sessions)
    ):
        raise ValueError("五日交易日历待核")
    return begun[-5].first_trade_at


def _publication(path, kind):
    if kind == "brief":
        cached = consume(path)
        if cached:
            instrument, stamp = cached
            if stamp is None:
                return None
        else:
            b, result = read_brief_report(path)
            if b.mode != "LIVE" or b.retrospective:
                return None
            stamp = read_issuance(path, b)
            instrument = result.instrument
    else:
        result, _ = read_analysis_archive(path)
        instrument = result.instrument
        if result.mode != "LIVE":
            return None
        published = json.loads((path / "manifest.json").read_bytes()).get("published_at")
        stamp = datetime.fromisoformat(published) if published else result.analyzed_at
    if (
        not stamp
        or stamp.utcoffset() is None
        or instrument.canonical_symbol != path.parents[2].name
    ):
        raise ValueError("无法确定发布时刻或标的")
    return instrument, stamp


def _remove_pointers(folder):
    for pointer in folder.parent.glob("latest_*.json"):
        if json.loads(pointer.read_bytes()).get("path") == folder.name:
            pointer.unlink()


def cleanup(root: Path, settings, now: datetime):
    if not settings.output.retention.enabled or not root.is_dir():
        return []
    root = root.resolve()
    removed = []
    history = None
    starts = {}

    def expired(instrument, stamp):
        key = (
            (instrument.market, instrument.timezone)
            if (instrument.us_session_profile is None and instrument.continuous_calendar is None)
            else digest(instrument)
        )
        if key not in starts:
            starts[key] = window_start(instrument, now)
        return stamp < starts[key]

    def warn(path, error):
        print(f"日用报告清理未完成 · {path} · {error}，下次成功发布时重试", file=sys.stderr)

    def batch_due(batch, stamp):
        try:
            due = []
            for row in batch.rows:
                if row.periods["1d"].state == "INVALID":
                    continue
                instrument = route_symbol(row.symbol)
                scope = row.periods["1d"].scope
                if scope and scope != "regular":
                    instrument = instrument.model_copy(update={"us_native_index_calendar": scope})
                due.append(expired(instrument, stamp))
            return bool(due) and all(due)
        except ERRORS as exc:
            warn(batch.run_id, exc)
            return False

    for archive in root.glob("*/archive"):
        if not archive.is_dir() or archive.resolve() != archive:
            continue
        symbol = archive.parent
        changed = False
        # An interrupted removal is outside the live namespace. Retry only if
        # this history still verifies the decision for the exact original path.
        for pending in (archive / "brief").glob(".expired-*"):
            match = re.fullmatch(rf"\.expired-({REPORT_NAME})-([a-f0-9]{{64}})", pending.name)
            if not match:
                continue
            path = pending.with_name(match[1])
            try:
                if pending.resolve() != pending or not pending.is_dir() or path.is_symlink():
                    continue
                if not expired_record(settings.cache.directory, path, match[2]):
                    continue
                changed = True
                removed.append(path)
                shutil.rmtree(pending)
            except ERRORS as exc:
                warn(pending, exc)
        for kind in ("analysis", "brief"):
            for path in (archive / kind).glob("[0-9]*"):
                if not re.fullmatch(REPORT_NAME, path.name):
                    continue
                try:
                    if path.resolve() != path or not path.is_dir():
                        continue
                    date = _publication(path, kind)
                    if not date or not expired(*date):
                        continue
                    if kind == "analysis":
                        _remove_pointers(path)
                        shutil.rmtree(path)
                        removed.append(path)
                        changed = True
                    else:
                        history = history or HistoryStore(settings.cache.directory)
                        if not os.access(path, os.W_OK | os.X_OK):
                            raise PermissionError(path)
                        identity = register_expiry(history, path)
                        charts = chart_root(path)
                        if charts.exists() and charts.resolve() == charts:
                            shutil.rmtree(charts)
                        # Readers switch to the verified decision at rename,
                        # before even the first report file can disappear.
                        target = path.rename(path.with_name(f".expired-{path.name}-{identity}"))
                        removed.append(path)
                        changed = True
                        shutil.rmtree(target)
                except ERRORS as exc:
                    warn(path, exc)
        if changed:
            try:
                write_report_index(
                    symbol, night_reference=settings.data.us_index_night_tools.get(symbol.name)
                )
            except ERRORS as exc:
                warn(symbol, exc)
    try:
        archive = Archive(root)
        removed.extend(archive.folder(k) for k in archive.expire(batch_due, refresh=bool(removed)))
    except ERRORS as exc:
        warn(root / "multi", exc)
    return removed


def after_publication(root, settings, now):
    try:
        cleanup(root, settings, now)
    except ERRORS as exc:
        print(f"日用报告清理失败 · {exc}，下次成功发布时重试", file=sys.stderr)
