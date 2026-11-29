"""Describe a CN index daily slot without promising when its vendor will publish it."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import MarketDataBundle


@dataclass(frozen=True)
class DailyReadiness:
    status: Literal["WAITING_WINDOW", "MISSING_SESSION", "SOURCE_FAILED"]
    feed: str
    expected_session: date
    eligible_at: datetime
    timezone: str
    latest_session: date | None = None
    observed_at: datetime | None = None

    def message(self) -> str:
        zone = ZoneInfo(self.timezone)
        role = "主源" if self.feed == "sina-index" else "候选源"
        reason = {
            "WAITING_WINDOW": "正常等待，尚未到程序核查时点",
            "MISSING_SESSION": f"已到核查时点，{role}响应缺少所需完整日线",
            "SOURCE_FAILED": f"{role}请求失败，本次未取得可核验的日线",
        }[self.status]
        observed = (
            f"{self.observed_at.astimezone(zone):%Y-%m-%d %H:%M:%S %Z}"
            if self.observed_at is not None
            else "未知"
        )
        return (
            f"{reason} · {self.feed} · 应见 {self.expected_session}"
            f" · 实际见到 {self.latest_session or '未知'} · 接收 {observed}"
            f" · 程序核查时点 {self.eligible_at.astimezone(zone):%Y-%m-%d %H:%M %Z}"
            " · 行情源更新时间未知"
        )


class DailyBarUnavailable(DataError):
    def __init__(
        self,
        readiness: DailyReadiness,
        *,
        partial: MarketDataBundle | None = None,
        backup_issue: str | None = None,
    ):
        self.readiness = readiness
        self.partial = partial
        suffix = f" · 未采用备用源 · {backup_issue}" if backup_issue else ""
        super().__init__(f"STALE_DATA: {readiness.message()}{suffix}")


class DailySourceFailed(SourceError):
    def __init__(
        self,
        readiness: DailyReadiness,
        cause: SourceError,
        *,
        retryable: bool,
        backup_issue: str | None = None,
    ):
        self.readiness, self.cause, self.retryable = readiness, cause, retryable
        suffix = f" · 未采用备用源 · {backup_issue}" if backup_issue else ""
        super().__init__(f"{readiness.message()} · {cause}{suffix}")


def waiting_for_cn_index_daily(
    bundle: MarketDataBundle, buffer_minutes: int
) -> DailyReadiness | None:
    instrument = bundle.instrument
    if (
        instrument.market != "CN"
        or instrument.asset_type != "INDEX"
        or bundle.timeframe != "1d"
        or bundle.provenance.feed != "sina-index"
    ):
        return None
    today = bundle.as_of.astimezone(ZoneInfo(instrument.timezone)).date()
    last = bundle.raw_bars[-1]
    if today not in bundle.sessions or last.session_date >= today:
        return None
    calendar = load_calendar(instrument, today, today)
    if today not in calendar.dates:
        return None
    eligible = bar_window(calendar.session(today), instrument.market, buffer_minutes)[2]
    if bundle.as_of >= eligible:
        return None
    return DailyReadiness(
        "WAITING_WINDOW",
        bundle.provenance.feed,
        today,
        eligible,
        instrument.timezone,
        last.session_date,
        last.observed_at,
    )
