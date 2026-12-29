"""Stable browser entry points for immutable report directories."""

import fcntl
import html
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from elliottwaver.data.us_index_series import US_INDEX_SERIES
from elliottwaver.errors import DataError
from elliottwaver.util import atomic_write
from elliottwaver.visualization.brief_text import (
    feed_text,
    market_time_text,
    mode_text,
    status_text,
    timeframe_text,
)

if TYPE_CHECKING:
    from elliottwaver.schemas.brief import Brief


REPORT_KINDS = ("brief", "analysis")
ISSUANCE_PENDING = ".issuance-pending"
ISSUANCE_FILE = "issuance.json"


def report_entry(output: Path) -> Path:
    """Return the short browser entry point, also accepting existing archive paths."""
    if output.parent.name in REPORT_KINDS and output.parent.parent.name == "archive":
        index = output.parents[2] / "index.html"
        if index.is_file():
            return index
    return output


def catalog_metadata(
    *,
    timeframe: str,
    feed: str,
    mode: str,
    status: str,
    market_asof: date,
    bar_end: datetime,
    as_of: datetime,
    retrospective: bool = False,
    continuous: bool = False,
    us_equity_calendar: str | None = None,
    us_native_index_calendar: str | None = None,
    us_archive_profile: str | None = None,
) -> dict:
    return {
        "timeframe": timeframe,
        "feed": feed,
        "mode": mode,
        "status": status,
        "market_asof": market_asof,
        "bar_end": bar_end,
        "as_of": as_of,
        "retrospective": retrospective,
        **({"continuous": True} if continuous else {}),
        **({"us_equity_calendar": us_equity_calendar} if us_equity_calendar else {}),
        **({"us_archive_profile": us_archive_profile} if us_archive_profile else {}),
        **(
            {"us_native_index_calendar": us_native_index_calendar}
            if us_native_index_calendar
            else {}
        ),
    }


@dataclass(frozen=True)
class ReportLink:
    kind: str
    timeframe: str
    feed: str
    mode: str
    status: str
    market_asof: date
    bar_end: datetime
    as_of: datetime
    retrospective: bool
    file: Path
    business_id: str
    checksum: str
    continuous: bool = False
    us_equity_calendar: str | None = None
    us_native_index_calendar: str | None = None
    us_archive_profile: str | None = None

    @property
    def scope(self) -> str | None:
        return self.us_equity_calendar or self.us_native_index_calendar or self.us_archive_profile

    @property
    def scope_label(self) -> str:
        if self.us_archive_profile:
            fields = self.us_archive_profile.split(":")
            return f"历史场所 {fields[2]}" if len(fields) == 4 else "历史场所"
        if self.us_native_index_calendar:
            return "原生 VIX 发布时段"
        return "23 小时" if self.us_equity_calendar else ""

    @property
    def operational(self) -> bool:
        return self.mode == "LIVE" and not self.retrospective and self.feed != "synthetic"

    @property
    def label(self) -> str:
        if self.feed == "synthetic":
            return "合成演示"
        if self.retrospective:
            return "模型回顾性重算"
        return mode_text(self.mode)


def _read_link(directory: Path, kind: str) -> ReportLink | None:
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        info = manifest["catalog"]
        business_id = manifest["brief_digest" if kind == "brief" else "result_digest"]
        files = manifest["files"]
        if (
            not all(isinstance(info[key], str) for key in ("timeframe", "feed", "mode", "status"))
            or not isinstance(info["retrospective"], bool)
            or not isinstance(info.get("continuous", False), bool)
            or not isinstance(business_id, str)
            or not isinstance(files, dict)
        ):
            return None
        if kind == "brief" and info["mode"] == "LIVE":
            if (directory / ISSUANCE_PENDING).exists() or not (directory / ISSUANCE_FILE).is_file():
                return None
        choices = (
            ("index.html", "report.md", "brief.json")
            if kind == "brief"
            else ("chart.html", "report.md", "chart.png", "analysis.json")
        )
        file = next(
            (
                directory / name
                for name in choices
                if name in files and (directory / name).is_file()
            ),
            None,
        )
        if file is None:
            return None
        bar_end = datetime.fromisoformat(info["bar_end"])
        as_of = datetime.fromisoformat(info["as_of"])
        if bar_end.tzinfo is None or as_of.tzinfo is None:
            return None
        return ReportLink(
            kind,
            info["timeframe"],
            info["feed"],
            info["mode"],
            info["status"],
            date.fromisoformat(info["market_asof"]),
            bar_end,
            as_of,
            info["retrospective"],
            file,
            business_id,
            files[file.name],
            info.get("continuous", False),
            info.get("us_equity_calendar"),
            info.get("us_native_index_calendar"),
            info.get("us_archive_profile"),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _daily_entry(entry: ReportLink, brief: "Brief", symbol_dir: Path) -> str:
    from elliottwaver.visualization.brief_text import (
        equity_intraday_watch_text,
        history_reading,
        price_text,
        us_equity_desk_text,
        us_index_desk_text,
    )
    from elliottwaver.visualization.decision_text import (
        decision_reading,
        intraday_update,
        watch_history,
    )

    daily = brief.timeframe == "1d"
    lines = list(decision_reading(brief) if daily else intraday_update(brief))
    lines[:0] = (
        us_equity_desk_text(brief) + us_index_desk_text(brief) + equity_intraday_watch_text(brief)
    )
    if daily:
        if previous := history_reading(brief):
            lines.append("与上次相比 · " + previous)
        if prior := watch_history(brief):
            lines.append("上次的观察 · " + prior[0])
    heading = "最近日线判断" if daily else "最近盘中观察"
    if entry.scope_label:
        heading = f"{entry.scope_label} · {heading}"
    if not entry.operational:
        heading = f"{entry.label} · {heading}"
    rows = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    href = quote(entry.file.relative_to(symbol_dir).as_posix())
    links = [f'<a href="{href}">阅读原报告</a>']
    if desk := brief.us_equity_desk:
        for report_link in dict.fromkeys(p.report_link for p in desk.periods if p.report_link):
            path = symbol_dir / report_link
            if path.is_file():
                links.append(f'<a href="{quote(report_link)}">引用的独立原报告</a>')
    if (entry.file.parent / "daily.html").is_file():
        chart = quote((entry.file.parent / "daily.html").relative_to(symbol_dir).as_posix())
        links.append(f'<a href="{chart}">看波浪图</a>')
    if entry.file.suffix == ".html" and brief.index_decision:
        links.extend(
            (f'<a href="{href}#evidence">核对依据</a>', f'<a href="{href}#history">与上次相比</a>')
        )
    else:
        data = quote((entry.file.parent / "brief.json").relative_to(symbol_dir).as_posix())
        links.append(f'<a href="{data}">查历史与证据字段</a>')
    price = (
        f"分析价 {price_text(brief.latest_price)} 美元"
        if brief.us_equity_calendar
        else f"指数 {price_text(brief.latest_price)} 点"
    )
    return (
        f"<section><h2>{heading}</h2><p>{brief.market_asof} · {html.escape(feed_text(brief.feed))} · {price}</p>"
        + f"<ul>{rows}</ul><p>{' · '.join(links)}</p></section>"
    )


def _verified_link(
    entry: ReportLink,
    symbol: str,
    feature: dict[tuple[str, str | None], str] | None = None,
    *,
    independent_tool: bool = False,
) -> bool:
    if entry.kind == "brief":
        # The formatter imports the shared layout metadata above.
        from elliottwaver.visualization.brief_formatter import read_brief_report_components

        try:
            brief, result, _ = read_brief_report_components(
                entry.file.parent, expected_digest=entry.business_id, catalog=True
            )
        except DataError:
            return False
        valid = (
            brief.symbol == symbol
            and brief.mode == entry.mode
            and brief.retrospective == entry.retrospective
            and brief.timeframe == entry.timeframe
            and brief.feed == entry.feed
            and brief.status == entry.status
            and brief.market_asof == entry.market_asof
            and brief.last_bar_end_at == entry.bar_end
            and brief.as_of == entry.as_of
            and (result.instrument.continuous_calendar is not None) == entry.continuous
            and brief.us_equity_calendar == entry.us_equity_calendar
            and brief.us_native_index_calendar == entry.us_native_index_calendar
            and brief.us_archive_profile == entry.us_archive_profile
            and (
                not independent_tool
                or (
                    result.instrument.asset_type == "EQUITY"
                    and result.instrument.identity_verified
                    and result.instrument.currency == "USD"
                )
            )
        )
        if (
            valid
            and feature is not None
            and (result.instrument.asset_type == "INDEX" or brief.us_equity_calendar)
            and entry.timeframe in {"1d", "15m"}
        ):
            key = (entry.timeframe, entry.scope)
            feature[key] = _daily_entry(entry, brief, entry.file.parents[3])
        return valid
    from elliottwaver.visualization.report_formatter import read_analysis_archive

    try:
        result, bar_end = read_analysis_archive(entry.file.parent)
        return (
            result.instrument.canonical_symbol == symbol
            and result.result_digest == entry.business_id
            and result.mode == entry.mode
            and result.timeframe == entry.timeframe
            and result.feed == entry.feed
            and result.status == entry.status
            and result.market_asof == entry.market_asof
            and result.as_of == entry.as_of
            and bar_end == entry.bar_end
            and (result.instrument.continuous_calendar is not None) == entry.continuous
            and result.instrument.us_equity_calendar == entry.us_equity_calendar
            and result.instrument.us_native_index_calendar == entry.us_native_index_calendar
            and (
                result.instrument.us_session_profile
                if result.instrument.us_archive_calendar
                else None
            )
            == entry.us_archive_profile
        )
    except DataError:
        return False


def _table(entries: list[ReportLink], symbol_dir: Path) -> str:
    rows = []
    for entry in entries:
        kind = "简报" if entry.kind == "brief" else "详细分析"
        period = timeframe_text(entry.timeframe)
        href = quote(entry.file.relative_to(symbol_dir).as_posix())
        data_at = (
            entry.bar_end.astimezone(UTC).strftime("%Y-%m-%d %H:%M %Z")
            if entry.timeframe.endswith("m") and entry.continuous
            else market_time_text(entry.bar_end, symbol_dir.name)
            if entry.timeframe.endswith("m")
            else entry.market_asof.isoformat()
        )
        fields = (
            f"{period}{kind}" + (f" · {entry.scope_label}" if entry.scope_label else ""),
            data_at,
            entry.label,
            feed_text(entry.feed),
            status_text(entry.status),
        )
        cells = "".join(f"<td>{html.escape(value)}</td>" for value in fields)
        rows.append(f'<tr>{cells}<td><a href="{href}">打开报告</a></td></tr>')
    return (
        "<table><thead><tr><th>报告</th><th>行情截止</th><th>模式</th>"
        "<th>来源</th><th>状态</th><th>查看</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _night_reference_section(symbol_dir: Path, tool: str) -> str:
    series = US_INDEX_SERIES.get(symbol_dir.name)
    if series is None or tool != series.reference_etf:
        return ""
    peer = symbol_dir.with_name(tool)
    found: dict[str, ReportLink] = {}
    candidates = (
        _read_link(directory, "brief") for directory in (peer / "archive" / "brief").glob("[0-9]*")
    )
    for entry in sorted(
        (
            row
            for row in candidates
            if row
            and row.operational
            and row.us_equity_calendar == "nyse-arca-23h-v1"
            and row.feed == "sip"
            and row.timeframe in {"1d", "15m"}
            and row.status not in {"STALE_DATA", "INSUFFICIENT_DATA"}
        ),
        key=lambda row: (row.bar_end, row.as_of, row.file.suffix == ".html", row.file.as_posix()),
        reverse=True,
    ):
        if entry.timeframe not in found and _verified_link(entry, tool, independent_tool=True):
            found[entry.timeframe] = entry
            if len(found) == 2:
                break
    rows = []
    for frame in ("1d", "15m"):
        if entry := found.get(frame):
            href = quote("../" + entry.file.relative_to(symbol_dir.parent).as_posix())
            at = market_time_text(entry.bar_end, tool)
            rows.append(
                f'<li><a href="{href}">打开 {tool} {timeframe_text(frame)}报告</a>'
                f" · 最后完整栏 {html.escape(at)} · {html.escape(feed_text(entry.feed))}</li>"
            )
    role = "波动率期货 ETF" if series.reference_role == "VOLATILITY_FUTURES" else "跟踪指数的 ETF"
    reports = "<ul>" + "".join(rows) + "</ul>" if rows else "<p>暂无可核验的全时段实时报表。</p>"
    history = f"<code>elliottwaver history {tool} --session exchange-23h</code>"
    return (
        f"<section><h2>独立夜盘参考 · {tool}</h2><p>{role}。价格、预案和结果只属于 {tool}，"
        f"不替代 {symbol_dir.name} 点位。</p>{reports}<p>{history}</p></section>"
    )


def _feature_order(key: tuple[str, str | None]) -> tuple[bool, bool, str]:
    return key[1] is not None, key[0] != "1d", key[1] or ""


def write_report_index(
    symbol_dir: Path,
    *,
    current_report: Path | None = None,
    night_reference: str | None = None,
    recap: tuple[str, ...] = (),
) -> Path:
    archive = symbol_dir / "archive"
    with (archive / ".index.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = []
        for kind in REPORT_KINDS:
            for directory in (archive / kind).glob("[0-9]*"):
                if entry := _read_link(directory, kind):
                    entries.append(entry)
        entries.sort(
            key=lambda row: (
                row.bar_end,
                row.as_of,
                row.file.suffix == ".html",
                row.file.as_posix(),
            ),
            reverse=True,
        )
        feature = {}
        replay_feature = {}
        live = {}
        other = {}
        seen = set()
        older = []
        current = None
        current_report = current_report.resolve() if current_report is not None else None
        for entry in entries:
            key = (entry.kind, entry.timeframe)
            if entry.continuous:
                key = (*key, entry.feed)
            if entry.scope:
                key = (*key, entry.scope)
            featured, featured_key = (
                (live, key) if entry.operational else (other, (*key, entry.label))
            )
            recent_key = (entry.kind, entry.label, entry.feed, entry.business_id)
            is_featured = featured_key not in featured
            is_current = (
                entry.continuous
                and current_report is not None
                and entry.file.parent.resolve() == current_report
            )
            # Check every displayed link, but skip the older archives beyond the recent list.
            seen_before = recent_key in seen
            if not is_current and (seen_before or (not is_featured and len(older) == 20)):
                continue
            spotlight = None
            if is_featured:
                if entry.operational:
                    spotlight = feature
                elif (
                    entry.mode == "FROZEN_DATA_REPLAY"
                    and not entry.retrospective
                    and entry.feed != "synthetic"
                ):
                    spotlight = replay_feature
            if not _verified_link(entry, symbol_dir.name, spotlight):
                continue
            if is_current:
                current = entry
            if seen_before:
                continue
            seen.add(recent_key)
            if is_featured:
                featured[featured_key] = entry
            elif len(older) < 20:
                older.append(entry)
        sections = ["<h2>本次报告</h2>" + _table([current], symbol_dir)] if current else []
        sections.extend(feature[key] for key in sorted(feature, key=_feature_order))
        if recap:
            sections.append(
                "<h2>最近分时复盘</h2><p>" + "<br>".join(map(html.escape, recap)) + "</p>"
            )
        if night_reference:
            sections.append(_night_reference_section(symbol_dir, night_reference))
        if live:
            sections.append("<h2>最新实时报告</h2>" + _table(list(live.values()), symbol_dir))
        if other:
            sections.append(
                "<h2>回放和演示</h2>"
                + "".join(
                    replay_feature[key]
                    for key in sorted(replay_feature, key=_feature_order)
                    if key not in feature
                )
                + _table(list(other.values()), symbol_dir)
            )
        if older:
            sections.append(
                "<details><summary>最近归档</summary>" + _table(older, symbol_dir) + "</details>"
            )
        symbol = html.escape(symbol_dir.name)
        index = symbol_dir / "index.html"
        atomic_write(
            index,
            f"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{symbol} · ElliottWaver 报告</title>
<style>
  body {{ font-family: Inter, system-ui, sans-serif; margin: 2rem auto; padding: 0 1rem; max-width: 70rem; }}
  main {{ overflow-x: auto; }}
  table {{ border-collapse: collapse; width: 100%; margin-bottom: 1.5rem; }}
  th, td {{ text-align: left; padding: .6rem; border-bottom: 1px solid #cbd5e1; }}
  summary {{ cursor: pointer; margin: 1rem 0; }}
</style>
<main><h1>{symbol} 报告</h1>{"".join(sections)}</main>
</html>""",
        )
    return index
