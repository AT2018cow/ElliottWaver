"""Stable browser entry points for immutable report directories."""

import fcntl
import html
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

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
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _daily_entry(entry: ReportLink, brief: "Brief", symbol_dir: Path) -> str:
    from elliottwaver.visualization.brief_text import history_reading, price_text
    from elliottwaver.visualization.decision_text import (
        decision_reading,
        intraday_update,
        watch_history,
    )

    daily = brief.timeframe == "1d"
    lines = list(decision_reading(brief) if daily else intraday_update(brief))
    if daily:
        if previous := history_reading(brief):
            lines.append("与上次相比 · " + previous)
        if prior := watch_history(brief):
            lines.append("上次的观察 · " + prior[0])
    heading = "最近日线判断" if daily else "最近盘中观察"
    if not entry.operational:
        heading = f"{entry.label} · {heading}"
    rows = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    href = quote(entry.file.relative_to(symbol_dir).as_posix())
    links = [f'<a href="{href}">阅读原报告</a>']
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
    return (
        f"<section><h2>{heading}</h2><p>{brief.market_asof} · {html.escape(feed_text(brief.feed))} · 指数 {price_text(brief.latest_price)} 点</p>"
        + f"<ul>{rows}</ul><p>{' · '.join(links)}</p></section>"
    )


def _verified_link(entry: ReportLink, symbol: str, feature: dict[str, str] | None = None) -> bool:
    if entry.kind == "brief":
        # The formatter imports the shared layout metadata above.
        from elliottwaver.visualization.brief_formatter import read_brief_report

        try:
            brief, result = read_brief_report(entry.file.parent, expected_digest=entry.business_id)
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
        )
        if (
            valid
            and feature is not None
            and result.instrument.asset_type == "INDEX"
            and entry.timeframe in {"1d", "15m"}
        ):
            feature[entry.timeframe] = _daily_entry(entry, brief, entry.file.parents[3])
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
            f"{period}{kind}",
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


def write_report_index(symbol_dir: Path, *, current_report: Path | None = None) -> Path:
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
        sections.extend(feature[period] for period in ("1d", "15m") if period in feature)
        if live:
            sections.append("<h2>最新实时报告</h2>" + _table(list(live.values()), symbol_dir))
        if other:
            sections.append(
                "<h2>回放和演示</h2>"
                + "".join(
                    replay_feature[period]
                    for period in ("1d", "15m")
                    if period in replay_feature and period not in feature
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
