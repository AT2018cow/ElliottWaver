from datetime import date, datetime, timedelta
from io import StringIO
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from rich.console import Console

from elliottwaver.brief import build_brief
from elliottwaver.brief_reading import market_reading
from elliottwaver.cli.console_render import render_brief_summary
from elliottwaver.config import Settings
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly, intraday_windows
from elliottwaver.schemas.brief import Brief, BriefCrossTimeframe, BriefPeriod, BriefPrevious
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.service import AnalysisService
from elliottwaver.util import digest
from elliottwaver.visualization.brief_formatter import (
    brief_markdown,
    publish_brief,
    read_brief_report,
)
from elliottwaver.visualization.brief_text import history_reading, opening_reading


@pytest.fixture(scope="module")
def exchange_fixture():
    return _exchange_daily("000688.SH")


def _exchange_daily(symbol):
    source = demo_bundle(symbol)
    start = date(2024, 1, 2)
    calendar = load_calendar(source.instrument, start, date(2025, 11, 1))
    sessions = tuple(s for s in calendar.sessions if s.date >= start)
    rows = []
    for bar, session in zip(source.bars, sessions[: len(source.bars)], strict=True):
        opened, ended, available = bar_window(session, source.instrument.market)
        rows.append(
            bar.model_copy(
                update={
                    "start_at": opened,
                    "end_at": ended,
                    "available_at": available,
                    "session_date": session.date,
                    "observed_at": available,
                }
            )
        )
    last = rows[-1]
    return MarketDataBundle.model_validate(
        source.model_copy(
            update={
                "bars": tuple(rows),
                "raw_bars": tuple(rows),
                "as_of": last.usable_at,
                "sessions": tuple(s.date for s in sessions),
                "provenance": source.provenance.model_copy(
                    update={
                        "calendar_version": calendar.version,
                        "basis_date": last.session_date,
                        "requested_start": rows[0].session_date,
                        "requested_end": last.session_date,
                        "fetched_at": last.observed_at,
                    }
                ),
            }
        )
    )


def _settings(*, candidates=6000):
    return Settings(
        analysis={"engine_profile": "classical_v1", "top_k": 8},
        search={"classical_max_candidates": candidates},
    )


def _request(source, *, live=False):
    return AnalysisRequest(
        symbol=source.instrument.canonical_symbol,
        timeframe=source.timeframe,
        as_of=source.as_of,
        mode="LIVE" if live else "FROZEN_DATA_REPLAY",
        evidence_as_of=source.as_of if live else None,
    )


@pytest.fixture(scope="module")
def known_brief(exchange_fixture):
    return build_brief(
        _request(exchange_fixture),
        exchange_fixture,
        _settings(),
        include_weekly=False,
        check_windows=False,
    )


def test_freeze_summary_is_not_a_plan_and_all_formats_share_its_reading(known_brief, tmp_path):
    brief = known_brief.brief
    assert brief.reading.market.state == "CHECKED"
    assert brief.reading.observation_references
    for ref in brief.reading.observation_references:
        assert ref.condition.side in {"HIGH", "LOW"}
        raw = next(
            bar for bar in known_brief.prepared.raw_bars if bar.bar_id == ref.extreme_raw_bar_id
        )
        confirming = next(
            bar
            for bar in known_brief.prepared.raw_bars
            if bar.bar_id == ref.confirmation_raw_bar_id
        )
        assert raw.end_at < confirming.end_at <= ref.known_at <= brief.as_of
        assert ref.condition.price in (raw.high, raw.low)
        assert ref.condition.coordinate_id == brief.price_coordinate_id
    assert not any(track.plan is not None for track in brief.index_guidance.tracks)

    output = StringIO()
    render_brief_summary(brief, is_index=True, console=Console(file=output, width=260))
    path = publish_brief(known_brief, tmp_path, formats=("html", "md"))
    assert read_brief_report(path)[0].reading == brief.reading
    texts = (
        output.getvalue(),
        (path / "report.md").read_text(),
        (path / "index.html").read_text().split("</header>")[0],
    )
    for text in texts:
        assert "最新可见" in text and "与应见时段核对一致" in text
        assert "仅观察，非正式预案" in text
        assert "必要结构待证" in text or "必要结构已证" in text
    assert "追价上限" not in opening_reading(brief)[-1]
    assert "首目标" not in opening_reading(brief)[-1]


def test_reference_cannot_be_rebound_to_another_confirmation_or_cutoff(known_brief):
    body = known_brief.brief.model_dump(mode="json")
    body["reading"]["observation_references"][0]["confirmation_raw_bar_id"] = "other-bar"
    with pytest.raises(ValidationError, match="static observation"):
        Brief.model_validate(body)
    body = known_brief.brief.model_dump(mode="json")
    body["reading"]["market"]["expected_end_at"] = (
        known_brief.brief.as_of + timedelta(days=1)
    ).isoformat()
    with pytest.raises(ValidationError, match="checked market"):
        Brief.model_validate(body)


def test_search_truncation_does_not_claim_missing_market_input(exchange_fixture):
    run = build_brief(
        _request(exchange_fixture),
        exchange_fixture,
        _settings(candidates=3),
        include_weekly=False,
        check_windows=False,
    )
    assert run.brief.reading.market.state == "CHECKED"
    assert run.brief.reading.search.state == "TRUNCATED"
    assert "CANDIDATE_RETENTION_LIMIT" in run.brief.reading.search.reasons
    assert "候选保留" in opening_reading(run.brief)[1]
    assert not any(track.plan for track in run.brief.index_guidance.tracks)


def test_late_receipt_and_missing_calendar_slot_suppress_static_prices(exchange_fixture):
    source = exchange_fixture
    last = source.raw_bars[-1].model_copy(
        update={"observed_at": source.as_of + timedelta(seconds=10)}
    )
    delayed = source.model_copy(
        update={"bars": (*source.bars[:-1], last), "raw_bars": (*source.raw_bars[:-1], last)}
    )
    run = build_brief(
        _request(source, live=True), delayed, _settings(), include_weekly=False, check_windows=False
    )
    assert run.brief.cards  # The old outline still exists.
    assert run.brief.reading.market.state == "LATE"
    assert run.brief.last_bar_end_at == source.raw_bars[-2].end_at
    assert not run.brief.reading.observation_references
    assert "未在证据截止前收到" in opening_reading(run.brief)[0]
    prefix = source.model_copy(
        update={
            "bars": source.bars[:-1],
            "raw_bars": source.raw_bars[:-1],
            "provenance": source.provenance.model_copy(
                update={"basis_date": source.bars[-2].session_date}
            ),
        }
    )
    clipped = build_brief(
        _request(source, live=True), prefix, _settings(), include_weekly=False, check_windows=False
    )
    assert clipped.brief.reading.market == run.brief.reading.market

    rows = (*source.bars[:-5], *source.bars[-4:])
    missing = source.model_copy(update={"bars": rows, "raw_bars": rows})
    gap = build_brief(
        _request(source), missing, _settings(), include_weekly=False, check_windows=False
    )
    assert gap.brief.reading.market.state == "GAPS"
    assert not gap.brief.reading.observation_references
    assert "分析窗口有缺栏" in opening_reading(gap.brief)[0]


def _shorten_start(source, index=-1):
    def shortened(series):
        rows = list(series)
        moved = rows[index].start_at + timedelta(minutes=5)
        rows[index] = rows[index].model_copy(update={"start_at": moved})
        return tuple(rows)

    bars, raw = shortened(source.bars), shortened(source.raw_bars)
    expected = source.expected_bar_starts
    if expected:
        expected = (*expected[:-1], bars[-1].start_at)
    return MarketDataBundle.model_validate(
        source.model_copy(
            update={"bars": bars, "raw_bars": raw, "expected_bar_starts": expected}
        ).model_dump()
    )


def test_partial_daily_tail_cannot_publish_a_checked_static_reference(
    known_brief, exchange_fixture
):
    source = _shorten_start(exchange_fixture)
    run = build_brief(
        _request(source), source, _settings(), include_weekly=False, check_windows=False
    )
    market = run.brief.reading.market
    assert known_brief.brief.reading.observation_references
    assert market.expected_end_at == market.last_end_at
    assert market.state == "UNKNOWN" and market.limitations == ("INCOMPLETE_INTERVAL",)
    assert not run.brief.reading.observation_references
    assert "行情栏未覆盖完整时段" in opening_reading(run.brief)[0]


@pytest.mark.parametrize("witness", ["extreme_raw_bar_id", "confirmation_raw_bar_id"])
def test_static_observation_requires_full_historical_witnesses(
    known_brief, exchange_fixture, witness
):
    original = known_brief.brief.reading.observation_references
    assert len(original) == 1
    raw_id = getattr(original[0], witness)
    index = next(i for i, bar in enumerate(exchange_fixture.raw_bars) if bar.bar_id == raw_id)
    assert index < len(exchange_fixture.bars) - 1
    partial = _shorten_start(exchange_fixture, index)
    run = build_brief(
        _request(partial), partial, _settings(), include_weekly=False, check_windows=False
    )
    assert run.brief.reading.market.state == "CHECKED"
    assert not run.brief.reading.observation_references


def test_us_native_daily_uses_calendar_date_labels():
    source = _exchange_daily("SPX")
    request = _request(source)
    run = build_brief(request, source, _settings(), include_weekly=False, check_windows=False)
    assert source.bars[-1].start_at.hour in (4, 5)
    assert run.brief.reading.market.state == "CHECKED"
    partial = _shorten_start(source)
    assert market_reading(request, run.result, partial, source, 20).limitations == (
        "INCOMPLETE_INTERVAL",
    )


def test_weekly_coverage_checks_first_session_and_available_daily_components(exchange_fixture):
    daily = exchange_fixture
    source = as_weekly(daily)
    request = _request(source)
    result = AnalysisService(_settings()).analyze_bundle(request, source)
    assert market_reading(request, result, source, source, 20).state == "CHECKED"

    # An unchanged weekly start and end are not enough when a component was truncated.
    partial = as_weekly(_shorten_start(daily, -3))
    assert partial.bars[-1].start_at == source.bars[-1].start_at
    assert partial.bars[-1].end_at == source.bars[-1].end_at
    assert market_reading(request, result, partial, source, 20).limitations == (
        "INCOMPLETE_INTERVAL",
    )

    # Removing both child series cannot promote the same known derived week.
    assert partial.provenance.source_timeframe == "1d"
    stripped = partial.model_copy(update={"daily_context": (), "raw_daily_context": ()})
    assert market_reading(request, result, stripped, stripped, 20).limitations == (
        "INCOMPLETE_INTERVAL",
    )

    # A native weekly snapshot uses the exchange week's own endpoints.
    native = stripped.model_copy(
        update={"provenance": stripped.provenance.model_copy(update={"source_timeframe": "1w"})}
    )
    assert market_reading(request, result, native, native, 20).state == "CHECKED"
    partial_week = _shorten_start(native)
    assert market_reading(request, result, partial_week, native, 20).limitations == (
        "INCOMPLETE_INTERVAL",
    )


@pytest.mark.parametrize(
    "symbol,timeframe,day,hour,minute",
    [
        ("000688.SH", "15m", date(2024, 4, 15), 13, 15),
        ("SPX", "60m", date(2024, 11, 29), 13, 0),
    ],
)
def test_intraday_coverage_at_lunch_and_us_early_close(symbol, timeframe, day, hour, minute):
    template = demo_bundle(symbol, timeframe=timeframe)
    end = datetime(
        day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo(template.instrument.timezone)
    )
    calendar = load_calendar(template.instrument, day - timedelta(days=90), day)
    duration = int(timeframe[:-1])
    windows = [
        (session.date, start, close)
        for session in calendar.sessions
        for start, close in intraday_windows(session, duration)
        if close <= end
    ][-len(template.bars) :]
    delay = timedelta(minutes=20 if template.instrument.market == "US" else 0)
    bars = tuple(
        row.model_copy(
            update={
                "session_date": session,
                "start_at": opened,
                "end_at": closed,
                "available_at": closed + delay,
                "observed_at": closed + delay,
            }
        )
        for row, (session, opened, closed) in zip(template.bars, windows, strict=True)
    )
    source = MarketDataBundle.model_validate(
        template.model_copy(
            update={
                "bars": bars,
                "raw_bars": bars,
                "as_of": end + delay,
                "sessions": calendar.dates,
                "expected_bar_starts": tuple(row.start_at for row in bars),
                "provenance": template.provenance.model_copy(
                    update={"calendar_version": calendar.version, "basis_date": day}
                ),
            }
        )
    )
    request = _request(source)
    result = AnalysisService(_settings()).analyze_bundle(request, source)
    assert bars[-1].end_at == end
    assert bars[-1].end_at - bars[-1].start_at == timedelta(
        minutes=(15 if timeframe == "15m" else 30)
    )
    assert market_reading(request, result, source, source, 20).state == "CHECKED"
    partial = _shorten_start(source)
    assert market_reading(request, result, partial, source, 20).limitations == (
        "INCOMPLETE_INTERVAL",
    )


@pytest.mark.parametrize(
    "profile,has_invalidation", [("classical_v1", True), ("classic_v4", False)]
)
def test_equity_keeps_its_own_terminal_and_archive_summary(profile, has_invalidation, tmp_path):
    template = demo_bundle("AAPL")
    bars = template.bars[:275]
    source = template.model_copy(
        update={"bars": bars, "raw_bars": bars, "as_of": bars[-1].usable_at}
    )
    run = build_brief(
        _request(source),
        source,
        Settings(analysis={"engine_profile": profile}),
        include_weekly=False,
        check_windows=False,
    )
    assert run.brief.reading is None and not opening_reading(run.brief)
    output = StringIO()
    render_brief_summary(run.brief, is_index=False, console=Console(file=output, width=260))
    text = output.getvalue()
    assert "最近完整 K 线" in text
    assert ("主选失效条件" in text) is has_invalidation
    assert "观察目标区" in text
    assert "静态观察证据未记录" not in text

    report = publish_brief(run, tmp_path, formats=("html", "md"))
    markdown = brief_markdown(run.brief)
    assert markdown.index("### 主选") < markdown.index("核对依据")
    html = (report / "index.html").read_text()
    assert "静态观察证据未记录" not in html
    assert "<summary>候选条件与目标参考</summary>" not in html


def test_opposing_pending_background_is_shown_without_deciding_direction(known_brief):
    brief = known_brief.brief
    card = brief.cards[0]
    pending = card.model_copy(
        update={
            "next_leg_bias": "UP",
            "structure": card.structure.model_copy(update={"status": "PENDING"}),
        }
    )
    other = pending.model_copy(update={"next_leg_bias": "DOWN"})
    weekly = BriefPeriod(
        timeframe="1w",
        status="OK",
        market_asof=brief.market_asof,
        input_snapshot_id="weekly",
        result_digest="weekly-result",
        price_coordinate_id=brief.price_coordinate_id,
        window=brief.window,
        cards=(other,),
    )
    cross = BriefCrossTimeframe(
        state="CONFLICT",
        primary_bias="UP",
        weekly_bias="DOWN",
        primary_market_asof=brief.market_asof,
        weekly_market_asof=brief.market_asof,
        reason="candidate directions differ",
    )
    text = opening_reading(
        brief.model_copy(update={"cards": (pending,), "weekly": weekly, "cross_timeframe": cross})
    )[1]
    assert "下一段偏上行" in text and "周线候选下一段偏下行" in text
    assert "必要结构待证" in text and "跨周期关系待核" in text
    assert "结构已完成" not in text and "必要结构已证" not in text


def test_comparison_states_are_separate_and_legacy_reading_is_unknown(known_brief, tmp_path):
    brief = known_brief.brief
    previous = BriefPrevious(
        change="CONFIG_CHANGED",
        input_change="CONFIG_CHANGED",
        reason="both changed",
        data_revision="REVISED",
        revision_count=1,
    )
    view = history_reading(brief.model_copy(update={"previous": previous}))
    assert "配置或规则版本有变化" in view and "历史行情有修订" in view
    assert "不能单独归因于新行情" in view
    previous = previous.model_copy(update={"input_change": "NOT_COMPARABLE"})
    assert "不可归因" in history_reading(brief.model_copy(update={"previous": previous}))

    legacy = brief.model_copy(update={"reading": None})
    legacy = legacy.model_copy(
        update={
            "brief_digest": digest(
                legacy.model_dump(
                    mode="json",
                    exclude={"brief_digest", "generated_at"},
                )
            )
        }
    )
    from dataclasses import replace

    path = publish_brief(replace(known_brief, brief=legacy), tmp_path, formats=())
    saved, _ = read_brief_report(path)
    assert saved.brief_digest == legacy.brief_digest and saved.reading is None
    assert "未记录" in opening_reading(saved)[0]
    assert "未记录" in opening_reading(saved)[2]
