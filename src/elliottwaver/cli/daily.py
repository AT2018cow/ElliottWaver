"""Local setup and defaults for the single-index CLI."""

import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import yaml

from elliottwaver.config import Settings, read_settings_values, settings_from_values
from elliottwaver.data.calendar import intraday_delay, load_calendar, session_date_at
from elliottwaver.data.periods import intraday_windows, target_session
from elliottwaver.data.router import configured_instrument
from elliottwaver.data.us_equity_calendar import ARCA_23H_FIRST_SESSION
from elliottwaver.errors import InputError
from elliottwaver.schemas.market import Instrument
from elliottwaver.util import atomic_write
from elliottwaver.visualization.brief_text import feed_text

LOCAL_CONFIG = Path("config.local.yaml")
# A staged wheel can enable this after setting up the final day-use checks.
# Keep library and explicit replay configurations independent of that cutover.
DAILY_INDEX_ENGINE_PROFILE: Literal["classical_v1"] | None = "classical_v1"
LEGACY_INDEX_ENGINE_NOTICE = (
    "日用指数分析采用当前经典规则。配置中的旧引擎仅用于显式历史回放。"
    "行情源、缓存和报告设置保持不变。"
)
INDEX_NAMES = {
    "000001.SH": "上证指数",
    "000016.SH": "上证50",
    "000300.SH": "沪深300",
    "000688.SH": "科创50",
    "000698.SH": "科创100",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "899050.BJ": "北证50",
    "SPX": "标普500",
    "NDX": "纳斯达克100",
    "DJI": "道琼斯工业平均指数",
    "RUT": "罗素2000",
    "VIX": "标普500波动率指数",
}
DAILY_HELP = (
    "输入指数简称或代码，例如 elliottwaver 科创50、elliottwaver 000688.SH。\n"
    "自动查看日线，交易中加入可用的盘中判断，并提示与上次的变化。"
)
INDEX_FEEDS = {
    "CN": ("cn_index_intraday_feed", "tencent-cn-index"),
    "US": ("us_index_feed", "yahoo-index"),
}


def daily_config_path(config: str | Path | None) -> Path | None:
    if config is not None:
        return Path(config)
    return next((path for path in (LOCAL_CONFIG, Path("config.yaml")) if path.exists()), None)


def daily_instrument(
    symbol: str | None,
    default_index: str | None = None,
    *,
    index_only: bool = False,
    settings: Settings | None = None,
) -> Instrument:
    selected = symbol if symbol is not None else default_index
    if selected is None:
        raise InputError("请先运行 elliottwaver init 000688.SH，或在命令后指定指数代码。")
    text = "".join(selected.split())
    names = {name: code for code, name in INDEX_NAMES.items()}
    names.update({"上证综指": "000001.SH", "沪指": "000001.SH", "纳指100": "NDX", "道指": "DJI"})
    code = names.get(text, text)
    if len(code) == 6 and code.isascii() and code.isdigit() and code.startswith("000"):
        sh, sz = f"{code}.SH", f"{code}.SZ"
        choices = f"{INDEX_NAMES.get(sh, '沪市指数')}（上海 {sh}）、深市股票（深圳 {sz}）"
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise InputError(f"请用完整代码选择标的 · {choices}")
        print(f"请选择标的 · {choices}")
        selected_code = input(f"输入 1 选择 {sh}，输入 2 选择 {sz}：").strip()
        if selected_code not in {"1", "2"}:
            raise InputError(f"请用完整代码选择标的 · {choices}")
        code = sh if selected_code == "1" else sz
    instrument = configured_instrument(code, settings.continuous_instruments if settings else {})
    if (index_only or symbol is None) and instrument.asset_type != "INDEX":
        raise InputError(
            f"{instrument.canonical_symbol} 不是已支持的指数。沪市指数请带 .SH，例如 000688.SH。"
        )
    return instrument


def with_index_feed_defaults(settings: Settings, instrument: Instrument) -> Settings:
    if instrument.asset_type == "INDEX":
        key, default = INDEX_FEEDS[instrument.market]
        if not getattr(settings.data, key):
            settings = settings.model_copy(
                update={"data": settings.data.model_copy(update={key: default})}
            )
    return settings


def daily_index_rules(
    settings: Settings, instrument: Instrument, *, frozen: bool = False
) -> tuple[Settings, bool]:
    """Return the effective policy and whether an explicit old profile was superseded."""
    profile = DAILY_INDEX_ENGINE_PROFILE
    extended_equity = instrument.us_equity_calendar is not None
    if (
        profile is None
        or (instrument.asset_type not in {"INDEX", "CONTINUOUS"} and not extended_equity)
        or (frozen and instrument.asset_type == "INDEX")
        or (extended_equity and "engine_profile" in settings.analysis.model_fields_set)
        or settings.analysis.engine_profile == profile
    ):
        return settings, False
    explicit = "engine_profile" in settings.analysis.model_fields_set
    return settings.model_copy(
        update={"analysis": settings.analysis.model_copy(update={"engine_profile": profile})}
    ), explicit and instrument.asset_type == "INDEX"


def intraday_availability(
    instrument: Instrument, now: datetime, buffer_minutes: int, *, minutes: int = 15
) -> Literal["CLOSED", "AWAITING_BAR", "AVAILABLE"]:
    day = session_date_at(instrument, now)
    if instrument.us_equity_calendar is not None and day < ARCA_23H_FIRST_SESSION:
        return "CLOSED"
    calendar = load_calendar(instrument, day, day)
    if day in calendar.unverified_sessions:
        calendar.session(day)  # Report unknown publication hours, not a closed market.
    session = next((item for item in calendar.sessions if item.date == day), None)
    if session is None or not session.open_at <= now < session.close_at:
        return "CLOSED"
    if instrument.scoped_us_calendar is not None:
        if calendar.session_at(now) is None:
            return "CLOSED"
        delay = intraday_delay(instrument, buffer_minutes)
        if any(closed + delay <= now for _, closed in intraday_windows(session, minutes)):
            return "AVAILABLE"
        return "AWAITING_BAR"
    if policy := instrument.continuous_calendar:
        if not (policy.planned_halts or policy.recurring_halts or policy.closed_dates):
            return "AVAILABLE"
        segment = next(
            ((start, end) for start, end in session.trading_segments if start <= now < end),
            None,
        )
        if segment is None:
            return "CLOSED"
        if segment[0] == session.open_at:
            yesterday = day - timedelta(days=1)
            if any(
                row.date == yesterday and row.trading_segments[-1][1] == session.open_at
                for row in calendar.sessions
            ):
                return "AVAILABLE"
        delay = intraday_delay(instrument, buffer_minutes)
        if not any(
            opened >= segment[0] and closed + delay <= now
            for opened, closed in intraday_windows(session, 15)
        ):
            return "AWAITING_BAR"
        return "AVAILABLE"
    if (
        session.break_start is not None
        and session.break_end is not None
        and session.break_start <= now < session.break_end
    ):
        return "CLOSED"
    if target_session(calendar, instrument, now, "15m", day, buffer_minutes) != day:
        return "AWAITING_BAR"
    return "AVAILABLE"


def init_index(symbol: str, *, config: str | Path | None = None, yes: bool = False) -> None:
    instrument = daily_instrument(symbol, index_only=True)
    base = daily_config_path(config)
    values = read_settings_values(base)
    canonical = instrument.canonical_symbol
    values["default_index"] = canonical
    feed_key, default_feed = INDEX_FEEDS[instrument.market]
    data = values.setdefault("data", {})
    if not isinstance(data, dict):
        raise InputError("配置中的 data 必须是键值表。")
    if not data.get(feed_key):
        data[feed_key] = default_feed
    settings = settings_from_values(values)
    intraday_feed = getattr(settings.data, feed_key)
    daily_feed = "sina-index" if instrument.market == "CN" else intraday_feed
    label = f"{INDEX_NAMES[canonical]} · {canonical}" if canonical in INDEX_NAMES else canonical
    print(label)
    print(f"日线 {feed_text(daily_feed)} · 盘中 {feed_text(intraday_feed)}")
    if settings.default_index != canonical:
        print(f"当前环境变量覆盖默认指数 · {settings.default_index}")
    print(f"本地配置 · {LOCAL_CONFIG}")
    print(f"报告目录 · {settings.output.directory}")
    if not yes:
        try:
            confirmed = input("保存这份设置？ [y/N] ").strip().lower() in {"y", "yes"}
        except EOFError as exc:
            raise InputError("无交互输入。确认设置后可在 init 命令加 --yes。") from exc
        if not confirmed:
            print("已取消设置。")
            return
    try:
        atomic_write(LOCAL_CONFIG, yaml.safe_dump(values, allow_unicode=True, sort_keys=False))
    except OSError as exc:
        raise InputError(f"无法保存 {LOCAL_CONFIG} · {exc}") from exc
    print("已保存。下次直接运行 elliottwaver 查看这个指数。")
