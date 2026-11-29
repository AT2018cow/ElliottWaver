from datetime import date, datetime, timedelta
from io import StringIO
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from rich.console import Console

from elliottwaver.brief import build_brief
from elliottwaver.brief_reading import _observation_references, market_reading
from elliottwaver.budget_reading import (
    BudgetReference,
    budget_baseline_identity,
    budget_cache_path,
    budget_reading,
)
from elliottwaver.cli.console_render import render_brief_summary
from elliottwaver.config import Settings
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.periods import as_weekly, intraday_windows
from elliottwaver.engine.projector import Projection
from elliottwaver.schemas.brief import Brief, BriefCrossTimeframe, BriefPeriod, BriefPrevious
from elliottwaver.schemas.market import AnalysisRequest, MarketDataBundle
from elliottwaver.schemas.outlook import OutlookCondition
from elliottwaver.schemas.wave import RelativeDegree, WaveRelation
from elliottwaver.service import AnalysisService
from elliottwaver.util import canonical_json, digest, package_source_digest
from elliottwaver.visualization.brief_formatter import (
    brief_html,
    brief_markdown,
    publish_brief,
    read_brief_report,
)
from elliottwaver.visualization.brief_text import (
    _reading_groups,
    _scenario_groups,
    history_reading,
    opening_reading,
)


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


@pytest.fixture
def equivalent_readings(known_brief):
    brief = known_brief.brief
    ref = brief.reading.observation_references[0]
    first = next(card for card in brief.cards if card.scenario_id == ref.scenario_id).model_copy(
        update={"role": "PRIMARY"}
    )
    second = first.model_copy(
        update={
            "scenario_id": "same-evidence-alternate",
            "structure_key": "other-structural-count",
            "role": "ALTERNATE",
            "original_rank": 2,
            "relative_weight": 0.02,
        }
    )
    return brief.model_copy(
        update={
            "cards": (first, second),
            "outlook": None,
            "reading": brief.reading.model_copy(
                update={
                    "observation_references": (
                        ref,
                        ref.model_copy(update={"scenario_id": second.scenario_id}),
                    )
                }
            ),
        }
    )


def test_equivalent_readings_fold_only_the_headline(equivalent_readings):
    brief = equivalent_readings
    original = brief.model_dump()
    assert [group.indices for group in _reading_groups(brief)] == [(0, 1)]
    assert "同条件同核验状态" in opening_reading(brief)[1]
    assert "主选/备选 1" in opening_reading(brief)[2]
    screen = StringIO()
    render_brief_summary(brief, is_index=True, console=Console(file=screen, width=400))
    for artifact in (screen.getvalue(), brief_markdown(brief), brief_html(brief)):
        assert "同条件同核验状态" in artifact
    assert "### 备选 1" in brief_markdown(brief)
    assert brief.model_dump() == original


@pytest.mark.parametrize("difference", ["direction", "stage", "condition", "proof", "witness"])
def test_same_headline_cannot_fold_different_evidence_or_terms(equivalent_readings, difference):
    brief = equivalent_readings
    first, other = brief.cards
    reading = brief.reading
    if difference == "direction":
        other = other.model_copy(
            update={"next_leg_bias": "DOWN" if first.next_leg_bias == "UP" else "UP"}
        )
    elif difference == "stage":
        other = other.model_copy(update={"stage": "DIFFERENT_STAGE"})
    elif difference == "condition":
        condition = other.conditions[0]
        other = other.model_copy(
            update={
                "conditions": (
                    condition.model_copy(update={"price": condition.price + 1}),
                    *other.conditions[1:],
                )
            }
        )
    elif difference == "proof":
        other = other.model_copy(
            update={
                "structure": other.structure.model_copy(
                    update={"reasons": (*other.structure.reasons, "UNCONFIRMED_BOUNDARY")}
                )
            }
        )
    else:
        ref, alternate = reading.observation_references
        reading = reading.model_copy(
            update={
                "observation_references": (
                    ref,
                    alternate.model_copy(update={"confirmation_raw_bar_id": "different-witness"}),
                )
            }
        )
    variant = brief.model_copy(update={"cards": (first, other), "reading": reading})
    assert [group.indices for group in _reading_groups(variant)] == [(0,), (1,)]
    assert "同条件同核验状态" not in opening_reading(variant)[1]


def test_headline_names_a_recorded_subdivision_gap(equivalent_readings):
    brief = equivalent_readings
    card = brief.cards[0]
    tree = card.structure
    root = next(node for node in tree.nodes if node.node_id == tree.root_id)
    link = root.child_links[0].model_copy(
        update={"status": "PENDING", "reason_code": "UNCONFIRMED_BOUNDARY"}
    )
    optional = root.child_links[1].model_copy(
        update={"status": "PENDING", "reason_code": "OPTIONAL_DEPTH_DISABLED"}
    )
    updated = root.model_copy(update={"child_links": (link, optional, *root.child_links[2:])})
    tree = tree.model_copy(
        update={
            "status": "PENDING",
            "nodes": tuple(
                updated if item.node_id == tree.root_id else item for item in tree.nodes
            ),
        }
    )
    brief = brief.model_copy(update={"cards": (card.model_copy(update={"structure": tree}),)})
    headline = opening_reading(brief)[1]
    assert f"{link.wave_label} 浪边界拐点尚未确认" in headline
    assert f"（{link.wave_label}、{optional.wave_label}" not in headline


@pytest.mark.parametrize("witness_field", ["bar_id", "raw_confirmation_bar_id"])
def test_pending_proof_keeps_each_confirmed_pivot_witness(equivalent_readings, witness_field):
    brief = equivalent_readings
    cards = tuple(card.model_copy(update={"classical_guidance": None}) for card in brief.cards)
    reading = brief.reading.model_copy(update={"observation_references": ()})
    tree = cards[1].structure
    root = next(node for node in tree.nodes if node.node_id == tree.root_id)
    assert root.status == "PENDING"
    point = next(point for point in root.points if point.pivot.state == "CONFIRMED")
    changed = point.model_copy(update={witness_field: f"different-{witness_field}"})
    new_root = root.model_copy(
        update={
            "points": tuple(
                changed if item.point_id == point.point_id else item for item in root.points
            )
        }
    )
    new_tree = tree.model_copy(
        update={
            "nodes": tuple(
                new_root if item.node_id == tree.root_id else item for item in tree.nodes
            )
        }
    )
    original = Brief.model_validate(brief.model_copy(update={"cards": cards, "reading": reading}))
    altered = Brief.model_validate(
        original.model_copy(
            update={"cards": (cards[0], cards[1].model_copy(update={"structure": new_tree}))}
        )
    )
    assert [group.indices for group in _reading_groups(original)] == [(0, 1)]
    assert [group.indices for group in _reading_groups(altered)] == [(0,), (1,)]
    assert "同条件同核验状态" not in opening_reading(altered)[1]


def test_headline_prioritizes_recorded_unverified_triangle_parent(equivalent_readings):
    brief = equivalent_readings
    card = brief.cards[0].model_copy(
        update={"pattern_type": "TRIANGLE", "classical_guidance": None}
    )
    tree = card.structure
    root = next(node for node in tree.nodes if node.node_id == tree.root_id)
    updated = root.model_copy(
        update={
            "pattern_type": "TRIANGLE",
            "reasons": ("TRIANGLE_SUBDIVISION_UNVERIFIED", "TRIANGLE_PARENT_UNVERIFIED"),
        }
    )
    tree = tree.model_copy(
        update={
            "status": "PENDING",
            "nodes": tuple(
                updated if item.node_id == tree.root_id else item for item in tree.nodes
            ),
        }
    )
    brief = brief.model_copy(update={"cards": (card.model_copy(update={"structure": tree}),)})
    assert "三角形父位未证" in opening_reading(brief)[1]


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
    assert "必要结构待证" in text and "日周倾向不同，关系待核" in text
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


def test_local_advance_preserves_operator_and_never_issues_plan(known_brief):
    run = known_brief
    brief = run.brief
    ref = brief.reading.observation_references[0]
    owner = next(card for card in brief.cards if card.scenario_id == ref.scenario_id)
    root = next(node for node in owner.structure.nodes if node.node_id == owner.structure.root_id)
    anchor = next(p.pivot for p in root.points if p.pivot.pivot_id == ref.pivot_id)
    level = ref.condition.model_copy(update={"kind": "CONFIRMATION"})
    card = owner.model_copy(update={"conditions": (level,)})
    projection = Projection(
        (OutlookCondition(role="ADVANCE", condition=level),),
        (),
        (),
        None,
        "DOWN",
        "UP",
        observation_anchors=((level, anchor),),
    )
    references = _observation_references(
        _request(run.source),
        run.result,
        run.prepared,
        run.source,
        0,
        (card,),
        {card.scenario_id: projection},
    )
    assert len(references) == 1 and references[0].advances_stage
    summary = brief.model_copy(
        update={
            "cards": (card,),
            "outlook": None,
            "reading": brief.reading.model_copy(update={"observation_references": references}),
        }
    )
    text = opening_reading(summary)[-1]
    assert "仅观察，非正式预案" in text and "推进条件 日线" in text
    comparison = {"<": "低于", "<=": "不高于", ">": "高于", ">=": "不低于"}
    assert comparison[level.op] in text
    assert not any(track.plan for track in summary.index_guidance.tracks)


def test_scenario_groups_keep_distinct_counts_and_require_same_conditions(equivalent_readings):
    brief = equivalent_readings
    first, second = brief.cards
    # Distinct count descriptions are not the exact headline-folding case.
    second = second.model_copy(update={"name": "另一个数法"})
    brief = brief.model_copy(update={"cards": (first, second)})
    groups = _reading_groups(brief)
    assert len(groups) == 2
    assert _scenario_groups(brief, groups) == (groups,)
    assert "数法分别保留" in opening_reading(brief)[1]
    for divergent in (
        second.model_copy(update={"parent_wave_label": "4"}),
        second.model_copy(
            update={
                "conditions": (
                    second.conditions[0].model_copy(
                        update={"price": second.conditions[0].price + 0.01}
                    ),
                )
            }
        ),
    ):
        changed = brief.model_copy(update={"cards": (first, divergent)})
        assert len(_scenario_groups(changed, _reading_groups(changed))) == 2
        assert "数法分别保留" not in opening_reading(changed)[1]


@pytest.mark.parametrize("weekly_pending", [False, True])
def test_daily_weekly_text_uses_only_the_exact_visible_parent(known_brief, weekly_pending):
    brief = known_brief.brief
    original = brief.cards[0]
    source_tree = original.structure
    source_node = next(node for node in source_tree.nodes if node.node_id == source_tree.root_id)
    daily = original.model_copy(
        update={
            "pattern_direction": "UP",
            "next_leg_bias": "UP",
            "structure": source_tree.model_copy(update={"status": "VERIFIED"}),
        }
    )
    leg = source_node.child_links[0].model_copy(update={"wave_label": "4"})
    weekly_points = source_node.points
    if weekly_pending:
        unrelated = weekly_points[-1]
        assert unrelated.point_id not in {leg.left_id, leg.right_id}
        weekly_points = (
            *weekly_points[:-1],
            unrelated.model_copy(
                update={
                    "pivot": unrelated.pivot.model_copy(
                        update={"state": "DEVELOPING", "confirmed_at": None}
                    )
                }
            ),
        )
    weekly_root = source_node.model_copy(
        update={
            "timeframe": "1w",
            "child_links": (leg,),
            "points": weekly_points,
            "status": "PENDING" if weekly_pending else "VERIFIED",
            "stage": "W5_DEVELOPING" if weekly_pending else "COMPLETE",
        }
    )
    weekly = daily.model_copy(
        update={
            "scenario_id": "proved-weekly",
            "pattern_direction": "DOWN",
            "next_leg_bias": "DOWN",
            "pattern_type": "IMPULSE",
            "stage": weekly_root.stage,
            "structure": daily.structure.model_copy(
                update={
                    "nodes": (weekly_root,),
                    "status": weekly_root.status,
                }
            ),
        }
    )
    period = BriefPeriod.model_construct(
        timeframe="1w",
        status="OK",
        market_asof=brief.market_asof,
        input_snapshot_id="weekly",
        result_digest="weekly",
        price_coordinate_id=brief.price_coordinate_id,
        window=brief.window,
        cards=(weekly,),
        reading=brief.reading.model_copy(update={"observation_references": ()}),
    )
    points = {p.point_id: p.pivot.extreme_bar_id for p in source_node.points}
    link = WaveRelation.model_construct(
        weekly_scenario_id=weekly.scenario_id,
        daily_scenario_id=daily.scenario_id,
        parent_wave_label="4",
        status="VERIFIED",
        relation="EXACT_LEG",
        weekly_point_ids=(points[leg.left_id], points[leg.right_id]),
        daily_point_ids=tuple(points.values()),
        relative_degree=RelativeDegree(known_at=brief.as_of),
    )
    view = brief.model_copy(update={"cards": (daily,), "weekly": period, "wave_relations": (link,)})
    headline = opening_reading(view)[1]
    assert "已证日线结构对应周线浪 4（已证反弹段）" in headline
    assert "后续倾向仍分别观察" in headline
    for incompatible in (
        link.model_copy(update={"status": "PROVISIONAL"}),
        link.model_copy(update={"weekly_scenario_id": "another-parent"}),
        link.model_copy(update={"weekly_point_ids": ("different-start", link.weekly_point_ids[1])}),
        link.model_copy(
            update={"relative_degree": RelativeDegree(known_at=brief.as_of + timedelta(seconds=1))}
        ),
    ):
        rejected = view.model_copy(update={"wave_relations": (incompatible,)})
        assert "日周倾向不同，关系待核" in opening_reading(rejected)[1]
        assert "已证反弹段" not in opening_reading(rejected)[1]
    open_leg = weekly_root.model_copy(
        update={
            "points": tuple(
                p.model_copy(update={"pivot": p.pivot.model_copy(update={"state": "DEVELOPING"})})
                if p.point_id == leg.right_id
                else p
                for p in weekly_root.points
            )
        }
    )
    unresolved = weekly.model_copy(
        update={
            "structure": weekly.structure.model_copy(
                update={"nodes": (open_leg,), "status": "PENDING"},
            )
        }
    )
    unresolved_view = view.model_copy(
        update={"weekly": period.model_copy(update={"cards": (unresolved,)})}
    )
    assert "日周倾向不同，关系待核" in opening_reading(unresolved_view)[1]


def test_cached_budget_remains_optional_dated_and_outside_the_brief(known_brief, tmp_path):
    brief = known_brief.brief
    original = brief.model_dump()
    assert budget_reading(brief, tmp_path) is None
    base = BudgetReference(
        run_id="budget-test",
        case_id="case",
        symbol=brief.symbol,
        feed=brief.feed,
        adjustment=brief.adjustment,
        entrypoint="brief",
        mode="FROZEN_DATA_REPLAY",
        last_end_at=brief.last_bar_end_at,
        market_session=brief.market_asof,
        market_cutoff=brief.as_of,
        evidence_cutoff=brief.as_of,
        recorded_at=brief.as_of,
        source_hash=package_source_digest(),
        baseline_identity=budget_baseline_identity(brief),
        old_limit=6000,
        new_limit=8000,
        repeated=False,
        finding="CHANGED",
        ranks=(
            {"rank": 1, "before": "UP", "after": "UP", "changed": False},
            {"rank": 2, "before": "UP", "after": "DOWN", "changed": True},
        ),
        unexamined_ranks=(3,),
    )
    path = budget_cache_path(tmp_path, brief.symbol, brief.feed, brief.adjustment)
    path.parent.mkdir()

    def store(row):
        path.write_text(canonical_json({"reference": row, "digest": digest(row)}))

    store(base)
    note = budget_reading(brief, tmp_path)
    assert "同输入冻结对照" in note and "排名 2 偏上→偏下" in note
    assert "未检查排名 3" in note and "单次，未复跑" in note
    terminal = StringIO()
    render_brief_summary(
        brief, is_index=True, console=Console(file=terminal, width=300), budget_note=note
    )
    assert note in terminal.getvalue()
    assert note not in brief_markdown(brief) and brief.model_dump() == original
    assert budget_reading(brief.model_copy(update={"config_hash": "changed"}), tmp_path) is None
    live = brief.model_copy(update={"mode": "LIVE", "evidence_as_of": brief.as_of})
    store(base.model_copy(update={"entrypoint": "analyze"}))
    note = budget_reading(live, tmp_path)
    assert "历史冻结参考，非本次简报" in note and "同输入" not in note
    identity = budget_baseline_identity(live)
    simulated = base.model_copy(
        update={"mode": "LIVE_CLOCK_SIMULATION", "baseline_identity": identity}
    )
    exact_path = budget_cache_path(
        tmp_path,
        brief.symbol,
        brief.feed,
        brief.adjustment,
        baseline_identity=identity,
    )
    exact_path.parent.mkdir()
    exact_path.write_text(canonical_json({"reference": simulated, "digest": digest(simulated)}))
    assert "同输入离线时钟模拟，非实时验收" in budget_reading(live, tmp_path)
    revised = live.model_copy(update={"evidence_as_of": brief.as_of + timedelta(seconds=30)})
    assert budget_reading(revised, tmp_path) == note
    exact_path.write_text("{}")
    assert budget_reading(live, tmp_path) == note
    store(base.model_copy(update={"feed": "wrong"}))
    assert budget_reading(live, tmp_path) is None
    store(base.model_copy(update={"last_end_at": brief.as_of + timedelta(days=1)}))
    assert budget_reading(live, tmp_path) is None
    path.write_text(path.read_text().replace('"after":"DOWN"', '"after":"UP"'))
    assert budget_reading(live, tmp_path) is None


def test_every_equal_price_scenario_has_a_judgment_and_observation(equivalent_readings):
    brief = equivalent_readings
    main, alternate = brief.cards
    main = main.model_copy(update={"next_leg_bias": "UP"})
    alternate = alternate.model_copy(update={"next_leg_bias": "DOWN"})
    third = main.model_copy(
        update={
            "scenario_id": "separate-parent",
            "structure_key": "separate-parent",
            "role": "ALTERNATE",
            "original_rank": 3,
            "parent_wave_label": "4",
        }
    )
    refs = brief.reading.observation_references
    view = brief.model_copy(
        update={
            "cards": (main, alternate, third),
            "reading": brief.reading.model_copy(
                update={
                    "observation_references": (
                        *refs,
                        refs[0].model_copy(update={"scenario_id": third.scenario_id}),
                    )
                }
            ),
        }
    )
    assert len(_scenario_groups(view, _reading_groups(view))) == 3
    _, judgment, observations = opening_reading(view)
    for line in (judgment, observations):
        assert line.index("主选") < line.index("备选 1") < line.index("备选 2")
    assert "备选 2" in brief_markdown(view)
