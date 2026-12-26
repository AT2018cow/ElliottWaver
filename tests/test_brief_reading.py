from datetime import date, datetime, timedelta
from io import StringIO
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from rich.console import Console

from elliottwaver.brief import build_brief
from elliottwaver.brief_reading import market_reading, observation_references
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

    legacy = brief.model_copy(
        update={
            "reading": None,
            "index_decision": None,
            "wave_evidence": None,
            "leg_review": None,
            "evolution": None,
        }
    )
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
    references = observation_references(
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


@pytest.mark.parametrize(
    "hidden_direction,expected",
    [("DOWN", "NEAR_TIE"), ("UNKNOWN", "COMPETING_DIRECTION_UNRESOLVED")],
)
def test_hidden_near_score_competitor_at_inclusive_boundary(
    known_brief, hidden_direction, expected
):
    from elliottwaver.config import IndexGuidanceConfig
    from elliottwaver.index_guidance import _market_gate, compare_qualified_counts

    source = known_brief.qualified[0]
    policy = IndexGuidanceConfig()

    def row(rank, direction, score, coverage):
        return source.model_copy(
            update={
                "scenario_id": str(rank),
                "next_leg_bias": direction,
                "score": source.score.model_copy(
                    update={"quality_score": score, "coverage": coverage}
                ),
            }
        )

    pool = (
        row(1, "UP", 60, 0.85),
        row(2, "UP", 59, 0.9),
        row(3, hidden_direction, 58, 0.699),
        row(4, hidden_direction, 57, 0.7),
        row(5, hidden_direction, 56.99, 0.9),
    )
    c = compare_qualified_counts(pool, known_brief.prepared, policy)
    witness = c.opposing if hidden_direction == "DOWN" else c.unresolved
    assert (c.qualified_count, witness.rank, witness.scenario_id) == (5, 4, "4")
    assert set(witness.raw_pivot_ids) <= {bar.bar_id for bar in known_brief.prepared.raw_bars}
    brief = known_brief.brief.model_copy(
        update={
            "status": "OK",
            "issues": (),
            "weekly_state": "NOT_REQUESTED",
            "window_comparison": None,
            "cross_timeframe": None,
            "cards": (known_brief.brief.cards[0].model_copy(update={"structure": None}),),
        }
    )
    assert _market_gate(brief, policy, c) == expected


def test_display_limit_never_changes_frozen_cli_decisions_or_next_day_attribution(
    exchange_fixture, tmp_path
):
    import json

    from typer.testing import CliRunner

    from elliottwaver.cli.main import app
    from elliottwaver.data.snapshots import SnapshotStore

    views = []
    for k in (1, 3, 10):
        root = tmp_path / str(k)
        cache = root / "cache"
        sid = SnapshotStore(cache).save(exchange_fixture)
        config = root / "policy.yaml"
        config.write_text(
            f"analysis:\n  engine_profile: classical_v1\n  top_k: {k}\ncache:\n  directory: {cache}\noutput:\n  directory: {root / 'reports'}\n  formats: [md]\n"
        )
        pair = []
        for bar in exchange_fixture.bars[-2:]:
            run = CliRunner().invoke(
                app,
                [
                    "brief",
                    "科创50",
                    "--snapshot",
                    sid,
                    "--config",
                    str(config),
                    "--as-of",
                    bar.usable_at.isoformat(),
                    "--timeframe",
                    "1d",
                    "--json",
                ],
            )
            assert run.exit_code == 0, (run.output, run.exception)
            payload = json.loads(run.stdout)
            previous = payload["previous"]
            pair.append(
                (
                    payload["config_hash"],
                    payload["index_decision"],
                    payload["index_guidance"],
                    previous.get("input_change"),
                    previous["change"],
                    previous.get("structure_change"),
                )
            )
        views.append(pair)
    assert views[0] == views[1] == views[2]


def _tracked_days(run, watch, quotes, *, live=False):
    from elliottwaver.schemas.market import Bar

    # Prices only exercise the already frozen operators. Each future row covers the
    # whole exchange session, and availability and actual receipt can be varied independently.
    rows = []
    for period, quote in zip(watch.terms.periods, quotes, strict=False):
        if quote is None:
            continue
        low, high, close, delay = quote
        ready = period.end_at + timedelta(minutes=20)
        rows.append(
            Bar(
                start_at=period.start_at,
                end_at=period.end_at,
                session_date=period.end_session,
                open=close,
                close=close,
                high=high,
                low=low,
                volume=100,
                is_final=True,
                available_at=ready,
                observed_at=ready + delay,
            )
        )
    cutoff = watch.terms.periods[len(quotes) - 1].end_at + timedelta(minutes=20)
    source = run.prepared.model_copy(
        update={
            "as_of": cutoff,
            "bars": (*run.prepared.bars, *rows),
            "raw_bars": (*run.prepared.raw_bars, *rows),
        }
    )
    brief = run.brief.model_copy(
        update={
            "as_of": cutoff,
            "evidence_as_of": cutoff if live else None,
            "mode": "LIVE" if live else "FROZEN_DATA_REPLAY",
            "market_asof": watch.terms.periods[len(quotes) - 1].end_session,
            "input_snapshot_id": source.snapshot_id,
        }
    )
    return brief, source


def test_original_watch_handles_strict_levels_short_expiry_and_late_gap(known_brief):
    from elliottwaver.index_observations import observe_watch
    from elliottwaver.schemas.brief import HypothesisWatch

    watch = known_brief.brief.index_decision.watches[0]
    ref = watch.terms.count.references[0]
    level = ref.condition.model_copy(update={"kind": "STAGE_EXIT", "side": "LOW", "op": "<"})
    ref = ref.model_copy(update={"condition": level, "advances_stage": None})
    count = watch.terms.count.model_copy(update={"references": (ref,)})
    terms = watch.terms.model_copy(update={"count": count, "mode": "LIVE", "short_sessions": 2})
    watch = HypothesisWatch(watch_id=digest(terms), terms=terms)
    p = level.price
    zero = timedelta()
    equal = (p, p + 2, p + 1, zero)
    below = (p - 1, p + 2, p, zero)
    brief, source = _tracked_days(known_brief, watch, [equal, equal, below], live=True)
    seen = observe_watch(watch, brief, source, terms.issued_at)
    assert (seen.state, seen.short_state) == ("TOUCHED", "EXPIRED")
    assert seen.touches[0].raw_bar_id == source.raw_bars[-1].bar_id
    assert seen.touches[0].observable_at == source.raw_bars[-1].observed_at
    assert observe_watch(watch, brief, source, None).state == "NOT_COMPARABLE"
    brief, source = _tracked_days(known_brief, watch, [None, below], live=True)
    missing = observe_watch(watch, brief, source, terms.issued_at)
    assert missing.state == "INCOMPLETE" and missing.touches and missing.checked_through is None
    delayed = (p, p + 2, p + 1, timedelta(days=5))
    brief, source = _tracked_days(known_brief, watch, [delayed, below], live=True)
    assert observe_watch(watch, brief, source, terms.issued_at).state == "INCOMPLETE"
    receipt = source.raw_bars[-2].observed_at
    later = brief.model_copy(update={"evidence_as_of": receipt})
    replayed = observe_watch(missing, later, source, terms.issued_at)
    assert replayed.state == "TOUCHED" and replayed.touches[0].observable_at == receipt


def test_observation_consequences_preserve_each_owner_and_same_bar_uncertainty(known_brief):
    from elliottwaver.index_observations import _events, observe_watch
    from elliottwaver.schemas.brief import HypothesisWatch
    from scripts.verify_index_decision_usability import audit_watch_rows, reading_signature

    w = known_brief.brief.index_decision.watches[0]
    base = w.terms.count.references[0]

    def anchored(owner, role, side, op, price, advance=False):
        c = base.condition.model_copy(update={"kind": role, "side": side, "op": op, "price": price})
        return base.model_copy(
            update={
                "scenario_id": owner,
                "condition": c,
                "advances_stage": True if advance else None,
            }
        )

    a = w.terms.count.model_copy(
        update={
            "scenario_id": "a",
            "rank": 1,
            "references": (
                anchored("a", "CONFIRMATION", "HIGH", ">", 110, True),
                anchored("a", "INVALIDATION", "LOW", "<", 90),
            ),
        }
    )
    b = a.model_copy(
        update={
            "scenario_id": "b",
            "rank": 2,
            "references": (anchored("b", "STAGE_EXIT", "HIGH", ">=", 110),),
        }
    )
    events = _events((a, b), 100)
    assert events[0].implications == (("a", 0), ("b", 0))
    assert next(e for e in events if e.owner == "b").implications == (("b", 0),)
    terms = w.terms.model_copy(update={"count": a})
    watch = HypothesisWatch(watch_id=digest(terms), terms=terms)
    brief, source = _tracked_days(known_brief, watch, [(89, 111, 100, timedelta())])
    result = observe_watch(watch, brief, source, None)
    assert result.state == "AMBIGUOUS" and {x.reference_index for x in result.touches} == {0, 1}
    pairs = {b.session_date: (b, r) for b, r in zip(source.bars, source.raw_bars, strict=True)}

    def reading(watched):
        decision = brief.index_decision.model_copy(update={"watches": (watched,)})
        return brief.model_copy(update={"index_decision": decision})

    assert audit_watch_rows(reading(result), source, pairs) == {"AMBIGUOUS": 1}
    wrong_short = result.model_copy(update={"short_state": "EXPIRED"})
    assert reading_signature(reading(wrong_short)) != reading_signature(reading(result))
    for bad in (
        wrong_short,
        result.model_copy(update={"state": "EXPIRED"}),
        result.model_copy(update={"touches": result.touches[:1]}),
    ):
        with pytest.raises(ValueError, match="watch: expected AMBIGUOUS"):
            audit_watch_rows(reading(bad), source, pairs)


def test_offscreen_watch_and_policy_revision_attribution(known_brief):
    from elliottwaver.index_observations import reconcile_watches

    brief = known_brief.brief
    before = brief.index_decision
    w = before.watches[0]
    future, source = _tracked_days(
        known_brief, w, [(brief.latest_price, brief.latest_price, brief.latest_price, timedelta())]
    )
    current = future.model_copy(
        update={
            "index_decision": before.model_copy(update={"counts": (), "events": (), "watches": ()})
        }
    )

    def check(change, revision):
        return reconcile_watches(
            current, brief, source, None, input_change=change, data_revision=revision
        )

    for change, rev, expected in (
        ("CONFIG_CHANGED", "NONE", "POLICY_CHANGED"),
        ("NONE", "REVISED", "REVISED"),
        ("SCOPE", "NOT_COMPARABLE", "NOT_COMPARABLE"),
    ):
        found = check(change, rev).watches[0]
        assert found.state == expected and found.terms == w.terms and found.watch_id == w.watch_id
    result = check("NONE", "NONE")
    assert {x.watch_id for x in result.watches} == {x.watch_id for x in before.watches}
    assert result == check("NONE", "NONE")


def test_repeated_unmet_condition_keeps_original_clock_and_witness(known_brief):
    from elliottwaver.index_observations import reconcile_watches
    from elliottwaver.schemas.brief import HypothesisWatch

    b = known_brief.brief
    old = b.index_decision.watches[0]
    p = b.latest_price
    later, source = _tracked_days(known_brief, old, [(p, p, p, timedelta())])
    # The projector dates the renewed statement at each new decision cutoff.
    refs = tuple(
        r.model_copy(
            update={"condition": r.condition.model_copy(update={"active_from": later.as_of})}
        )
        for r in old.terms.count.references
    )
    renewed = old.terms.count.model_copy(update={"references": refs})
    terms = old.terms.model_copy(
        update={
            "issued_at": later.as_of,
            "origin_session": later.market_asof,
            "periods": old.terms.periods[1:],
            "count": renewed,
        }
    )
    new = HypothesisWatch(watch_id=digest(terms), terms=terms)
    current = later.model_copy(
        update={"index_decision": b.index_decision.model_copy(update={"watches": (new,)})}
    )
    result = reconcile_watches(current, b, source, None, input_change="NONE", data_revision="NONE")
    assert new.watch_id != old.watch_id
    assert old.watch_id in {w.watch_id for w in result.watches}
    assert new.watch_id not in {w.watch_id for w in result.watches}
    assert (
        renewed.model_copy(update={"root_witnesses": (("other", "other-confirm"),)}).continuity_key
        != renewed.continuity_key
    )


def test_frozen_landing_separates_mode_and_links_to_evidence_and_chart(exchange_fixture, tmp_path):
    import re
    from urllib.parse import unquote

    from elliottwaver.visualization.report_index import write_report_index

    source = exchange_fixture.model_copy(
        update={"provenance": exchange_fixture.provenance.model_copy(update={"feed": "sina-index"})}
    )
    run = build_brief(
        _request(source), source, _settings(), include_weekly=False, check_windows=False
    )
    path = publish_brief(run, tmp_path, formats=("html",))
    entry = write_report_index(tmp_path / run.brief.symbol)
    page = entry.read_text()
    assert page.index("回放和演示") < page.index("最近日线判断") and "最新实时报告" not in page
    assert "下一观察" in page and "核对依据" in page and "与上次相比" in page
    for href in re.findall(r'href="([^"]+)"', page):
        link, _, anchor = unquote(href).partition("#")
        artifact = entry.parent / link
        assert artifact.exists()
        assert not anchor or f'id="{anchor}"' in artifact.read_text()
    (path / "daily.html").write_text("tampered")
    assert "最近日线判断" not in write_report_index(entry.parent).read_text()


def test_same_bar_changed_start_registers_the_current_pool(known_brief, exchange_fixture, tmp_path):
    from elliottwaver.brief import attach_previous
    from elliottwaver.history import HistoryStore

    request = _request(exchange_fixture).model_copy(
        update={"start": exchange_fixture.bars[-25].session_date}
    )
    run = build_brief(
        request, exchange_fixture, _settings(), include_weekly=False, check_windows=False
    )
    old = known_brief.brief
    assert run.brief.input_snapshot_id == old.input_snapshot_id
    assert run.brief.config_hash == old.config_hash
    assert run.brief.index_guidance.competition != old.index_guidance.competition
    updated = attach_previous(run, old)
    assert Brief.model_validate_json(updated.brief.model_dump_json()) == updated.brief
    assert updated.brief.index_guidance.competition == run.brief.index_decision.competition
    path = publish_brief(updated, tmp_path / "reports", formats=())
    HistoryStore(tmp_path / "history").register(updated.brief, path)


def test_decision_tracks_distinct_alternates_outside_display_cutoff(known_brief):
    from types import SimpleNamespace

    from elliottwaver.brief import _decision_counts, _past_alternate, _select_cards
    from elliottwaver.index_guidance import compare_qualified_counts

    run = known_brief
    primary = run.qualified[0]
    common = {"next_leg_bias": "UP", "score": primary.score, "classical_guidance": None}
    pool = (
        primary.model_copy(update=common),
        primary.model_copy(update={**common, "scenario_id": "duplicate-structure"}),
        primary.model_copy(update={**common, "scenario_id": "stage-a", "stage": "W3_DEVELOPING"}),
        primary.model_copy(update={**common, "scenario_id": "stage-b", "stage": "W5_DEVELOPING"}),
    )
    displayed = _select_cards(run.result.model_copy(update={"scenarios": pool}), run.prepared)
    assert tuple(c.original_rank for c in displayed) == (1, 3, 4)
    pool_state = compare_qualified_counts(pool, run.prepared, _settings().index_guidance)
    counts = _decision_counts(
        _request(run.source),
        SimpleNamespace(qualified=pool, result=run.result, projections={}),
        run.prepared,
        run.source,
        run.brief,
        20,
        pool_state,
    )
    assert tuple(c.rank for c in counts) == (1, 3, 4)
    old = run.brief.model_copy(
        update={
            "index_decision": run.brief.index_decision.model_copy(update={"counts": counts}),
            "cards": displayed[:1],
        }
    )
    assert _past_alternate(old, displayed[-1], ()) == ("CARD", displayed[-1].scenario_id)


@pytest.mark.parametrize("symbol,buffer", [("000688.SH", 35), ("SPX", 20)])
def test_watch_only_checks_a_missing_bar_once_nominally_due(known_brief, symbol, buffer):
    from elliottwaver.index_observations import observe_watch
    from elliottwaver.schemas.brief import HypothesisWatch

    prepared = known_brief.prepared
    old = known_brief.brief.index_decision.watches[0]
    calendar_source = _exchange_daily(symbol)
    market = calendar_source.instrument.market
    session = next(
        s
        for s in load_calendar(
            calendar_source.instrument,
            old.terms.origin_session,
            old.terms.origin_session + timedelta(days=10),
        ).sessions
        if s.date > old.terms.origin_session
    )
    period = old.terms.periods[0].model_copy(
        update={
            "start_at": session.open_at,
            "end_at": session.close_at,
            "end_session": session.date,
            "sessions": (session.date,),
        }
    )
    terms = old.terms.model_copy(
        update={
            "mode": "LIVE",
            "daily_buffer_minutes": buffer,
            "periods": (period,),
            "short_sessions": 1,
        }
    )
    watch = HypothesisWatch(watch_id=digest(terms), terms=terms)
    prepared = prepared.model_copy(update={"instrument": calendar_source.instrument})
    _, expected_end, due = bar_window(session, market, buffer)
    assert session.close_at + timedelta(minutes=1) < due
    pre_due = known_brief.brief.model_copy(
        update={
            "mode": "LIVE",
            "as_of": due - timedelta(microseconds=1),
            "evidence_as_of": due - timedelta(microseconds=1),
        }
    )
    result = observe_watch(watch, pre_due, prepared, terms.issued_at)
    assert result.state == result.short_state == "WAITING" and result.first_gap_reason is None
    at_due = pre_due.model_copy(update={"as_of": due, "evidence_as_of": due})
    result = observe_watch(watch, at_due, prepared, terms.issued_at)
    assert result.state == result.short_state == "INCOMPLETE"
    assert result.first_gap_reason == "SESSION_MISSING"
    market_reading = at_due.reading.market.model_copy(
        update={
            "state": "LATE",
            "expected_session": session.date,
            "expected_end_at": expected_end,
            "limitations": ("RECEIPT_NOT_AVAILABLE",),
        }
    )
    at_due = at_due.model_copy(
        update={"reading": at_due.reading.model_copy(update={"market": market_reading})}
    )
    result = observe_watch(watch, at_due, prepared, terms.issued_at)
    assert result.first_gap_reason == "RECEIPT_NOT_AVAILABLE"


def test_incomplete_watch_retains_backfill_and_allows_nonoverlapping_renewal(known_brief):
    from elliottwaver.index_observations import reconcile_watches
    from elliottwaver.schemas.brief import HypothesisWatch

    brief = known_brief.brief
    decision = brief.index_decision
    old = decision.watches[0]
    terms = old.terms.model_copy(update={"periods": old.terms.periods[:2], "short_sessions": 1})
    old = HypothesisWatch(watch_id=digest(terms), terms=terms)
    previous = brief.model_copy(
        update={"index_decision": decision.model_copy(update={"watches": (old,)})}
    )
    current, source = _tracked_days(known_brief, old, [None, None])

    def renew(periods):
        new_terms = terms.model_copy(update={"periods": periods, "issued_at": current.as_of})
        return HypothesisWatch(watch_id=digest(new_terms), terms=new_terms)

    renewed = renew(decision.periods[2:4])
    # Inject the earlier overlap as a candidate before the old window's last close.
    early, early_source = _tracked_days(known_brief, old, [None])
    overlap_terms = terms.model_copy(
        update={"periods": decision.periods[1:3], "issued_at": early.as_of}
    )
    overlapping = HypothesisWatch(watch_id=digest(overlap_terms), terms=overlap_terms)
    early = early.model_copy(
        update={"index_decision": decision.model_copy(update={"watches": (overlapping,)})}
    )
    current = current.model_copy(
        update={"index_decision": decision.model_copy(update={"watches": (renewed,)})}
    )
    before_end = reconcile_watches(
        early, previous, early_source, None, input_change="NONE", data_revision="NONE"
    )
    assert [w.watch_id for w in before_end.watches] == [old.watch_id]
    result = reconcile_watches(
        current, previous, source, None, input_change="NONE", data_revision="NONE"
    )
    assert [(w.watch_id, w.state) for w in result.watches] == [
        (old.watch_id, "INCOMPLETE"),
        (renewed.watch_id, "WAITING"),
    ]


def test_live_sina_refresh_keeps_the_original_watch_receipt(known_brief, tmp_path, monkeypatch):
    from dataclasses import replace

    from elliottwaver.brief import attach_previous
    from elliottwaver.data.sina_provider import SinaProvider

    base = known_brief
    watch = base.brief.index_decision.watches[0]
    price = base.brief.latest_price
    _, next_source = _tracked_days(base, watch, [(price, price, price, timedelta())])

    def mock_fetch(self, instrument, start, end, as_of, timeframe="1d"):
        source = base.source if end == base.brief.market_asof else next_source
        stamp = tuple(row.model_copy(update={"observed_at": as_of}) for row in source.raw_bars)
        provenance = source.provenance.model_copy(
            update={
                "feed": "sina-index",
                "provider": "sina",
                "fetched_at": as_of,
                "requested_end": end,
            }
        )
        return source.model_copy(
            update={"as_of": as_of, "bars": stamp, "raw_bars": stamp, "provenance": provenance}
        )

    monkeypatch.setattr(SinaProvider, "fetch", mock_fetch)
    provider = SinaProvider(_settings().data)
    dataset = []
    for source in (base.source, next_source):
        clock = source.as_of
        symbol = source.instrument
        data = provider.fetch(
            symbol, source.bars[0].session_date, source.bars[-1].session_date, clock
        )
        dataset.append(
            build_brief(
                _request(data, live=True),
                data,
                _settings(),
                include_weekly=False,
                check_windows=False,
                outlook_issued_at=clock,
            )
        )
    first, next_day = dataset
    assert first.brief.market_asof < next_day.brief.market_asof
    new_by_key = {w.terms.count.continuity_key: w for w in next_day.brief.index_decision.watches}
    match = next(
        w for w in first.brief.index_decision.watches if w.terms.count.continuity_key in new_by_key
    )
    new = new_by_key[match.terms.count.continuity_key]
    assert match.terms.count.references[0].known_at < new.terms.count.references[0].known_at
    # The injected observation clocks are historical. Simulate the process clock too.
    first = replace(first, brief=first.brief.model_copy(update={"generated_at": first.brief.as_of}))
    folder = publish_brief(first, tmp_path, formats=(), clock=lambda: first.brief.as_of)
    updated = attach_previous(
        next_day,
        first.brief,
        str(folder),
        previous_source=first.source,
        current_source=next_day.source,
    )
    matches = [
        w
        for w in updated.brief.index_decision.watches
        if w.terms.count.continuity_key == match.terms.count.continuity_key
    ]
    assert len(matches) == 1
    assert matches[0].state == "WAITING" and matches[0].terms == match.terms
    assert matches[0].origin_readable_at == first.brief.as_of


def test_automatic_intraday_judgment_stays_visible_without_daily_plan(known_brief):
    from elliottwaver.schemas.index_context import (
        IndexContext,
        IndexIntraday,
        IntradayTrack,
        IntradayVolume,
    )

    b = known_brief.brief
    context = IndexIntraday(
        selected_method="CLOSE",
        policy_hash=digest("test"),
        volume=IntradayVolume(status="NO_VOLUME"),
        tracks=(
            IntradayTrack(horizon="SHORT", status="NO_DAILY_PLAN"),
            IntradayTrack(horizon="SWING", status="NO_DAILY_PLAN"),
        ),
    )
    brief = b.model_copy(
        update={
            "timeframe": "15m",
            "index_decision": None,
            "index_guidance": None,
            "index_context": IndexContext(
                as_of=b.as_of, main_snapshot_id=b.input_snapshot_id, intraday=context
            ),
        }
    )
    output = StringIO()
    render_brief_summary(
        brief, is_index=True, automatic=True, console=Console(file=output, width=260)
    )
    assert "盘中主选" in output.getvalue()
    assert "偏" in output.getvalue().split("盘中主选")[1].splitlines()[0]
    assert (
        "搜索" in output.getvalue().split("盘中主选")[1].splitlines()[0]
        or "本次未报截断" in output.getvalue()
    )


def test_detailed_terminal_retains_offscreen_witness_and_watch_history(known_brief, capsys):
    from elliottwaver.cli.console_render import render_brief
    from elliottwaver.schemas.index_plan import RankedCountWitness

    run = known_brief
    old = run.brief.index_decision
    w = old.watches[0].model_copy(update={"checked_snapshot": run.brief.input_snapshot_id})
    witness = RankedCountWitness(
        scenario_id="offscreen",
        rank=4,
        direction="UNKNOWN",
        score=80,
        coverage=0.8,
        raw_pivot_ids=("hidden-witness-bar",),
    )
    brief = run.brief.model_copy(
        update={
            "index_decision": old.model_copy(
                update={
                    "competition": old.competition.model_copy(update={"unresolved": witness}),
                    "watches": (w,),
                }
            ),
            "cards": run.brief.cards[:1],
        }
    )
    render_brief(brief, run.result)
    reading = capsys.readouterr().out
    assert "第 4 名" in reading and "hidden-witness-bar" in reading
    assert "上次的观察" in reading and "仍在等待" in reading


def test_frozen_wave_evidence_matches_every_rank_and_original_terms(known_brief):
    run = known_brief
    b = run.brief
    ev = b.wave_evidence
    assert ev and ev.pool == len(run.assessments) == len(run.ranked_before_display) > 0
    assert ev.omitted + len(ev.counts) == ev.pool == sum(ev.tiers.values())
    assert ev.pool == b.index_guidance.competition.qualified_count
    for rank, (row, original) in enumerate(
        zip(run.assessments, run.ranked_before_display, strict=True), 1
    ):
        assert (row.rank, row.scenario_id, row.weight) == (
            rank,
            original.scenario_id,
            original.relative_weight,
        )
        if row.endpoint:
            raw = {r.bar_id: r for r in run.prepared.raw_bars}
            assert raw[row.endpoint.extreme].end_at == row.endpoint.extreme_end
            assert raw[row.endpoint.confirmation].end_at == row.endpoint.confirmation_end
    original = b.model_dump(mode="json")
    for key, value in [
        ("version", "bad"),
        ("pool", 0),
        ("snapshot", "wrong"),
        ("coordinate", "wrong"),
    ]:
        payload = original | {"wave_evidence": original["wave_evidence"] | {key: value}}
        with pytest.raises(ValidationError):
            Brief.model_validate(payload)
    counts = original["wave_evidence"]["counts"]
    with pytest.raises(ValidationError):
        Brief.model_validate(
            original
            | {"wave_evidence": original["wave_evidence"] | {"counts": [*counts, counts[0]]}}
        )
    item = next(item for row in counts for item in row["levels"])
    item["condition"]["price"] += 1
    with pytest.raises(ValidationError, match="threshold"):
        Brief.model_validate(original)


def test_wave_pool_depth_does_not_change_the_two_horizon_reading(exchange_fixture):
    samples = []
    for k in [1, 3, 10]:
        run = build_brief(
            _request(exchange_fixture).model_copy(update={"top_k": k}),
            exchange_fixture,
            _settings(),
            include_weekly=False,
            check_windows=False,
        )
        samples.append((run.brief.wave_evidence, run.assessments))
    assert samples[0] == samples[1] == samples[2]


def test_interpretation_time_does_not_reset_at_the_display_boundary(known_brief):
    from elliottwaver.wave_history import same_structure

    row = known_brief.assessments[0]
    other = row.model_copy(update={"rank": 6, "weight": 0.001})
    assert same_structure(row, other) == "CONTINUES"
    assert same_structure(other, row) == "PROMOTED"
    prior = other.model_copy(update={"parent_slots": (("tree", 1),)})
    assert same_structure(prior, other) == "THINNER"
    assert same_structure(other, prior) == "SUPPORTED"
    assert (
        same_structure(prior, other.model_copy(update={"parent_slots": (("different", 1),)}))
        == "CONFLICT"
    )
    assert (
        same_structure(
            other, other.model_copy(update={"sequence": row.sequence + (("5", "x", "y"),)})
        )
        is None
    )


def test_hidden_terms_do_not_double_count_original_references(known_brief):
    from elliottwaver.wave_history import bound_watches, settle_wave_history

    b = known_brief.brief
    issued = {w.watch_id for w in b.index_decision.watches}
    assert issued
    assert all(w.watch_id not in issued for w in b.evolution.additional)
    all_rows = settle_wave_history(b, known_brief.prepared)
    assert all_rows and len({r["watch_id"] for r in all_rows}) == len(all_rows)
    assert all(r["short_state"] == r["swing_state"] == "WAITING" for r in all_rows)
    assert {r["watch_id"] for r in all_rows} <= bound_watches(b).keys()


def test_unfinished_wave_terms_visible_beyond_default_history(known_brief, tmp_path):
    import sqlite3

    from elliottwaver.history import HistoryStore
    from elliottwaver.visualization.brief_formatter import publish_brief

    b = known_brief.brief
    path = publish_brief(known_brief, tmp_path / "reports", formats=())
    store = HistoryStore(tmp_path / "cache")
    store.register(b, path)
    store.register(b, path)
    # Fill just the SQL display window with more recent unrelated rows.
    with sqlite3.connect(store.path) as db:
        db.row_factory = sqlite3.Row
        row = dict(db.execute("SELECT * FROM briefs").fetchone())
        for i in range(50):
            row.update(brief_digest=digest(i), last_bar_end_at="2030-02-20T00:00:00+00:00")
            db.execute(
                "INSERT INTO briefs VALUES (" + ",".join("?" for _ in row) + ")",
                tuple(row.values()),
            )
    assert len(store.query(b.symbol)) == 50
    extra = store.query(b.symbol, include_pending=True)
    assert len(extra) == 51 and store.load(extra[-1]) == b
    with sqlite3.connect(store.path) as db:
        db.execute(
            "INSERT INTO wave_watch_reports SELECT ?,watch_id,0 FROM wave_watch_reports",
            (digest(0),),
        )
    assert len(store.query(b.symbol, include_pending=True)) == 50


def test_condition_settlement_distinguishes_close_and_missing_wick(known_brief):
    from elliottwaver.schemas.brief import HypothesisWatch
    from elliottwaver.settlement import settle_wave_conditions

    b = known_brief.brief
    orig = b.index_decision.watches[0]
    base = orig.terms.count.references[0]
    refs = tuple(
        base.model_copy(
            update={
                "condition": base.condition.model_copy(
                    update={"side": side, "price": 110, "op": ">"}
                )
            }
        )
        for side in ("HIGH", "CLOSE")
    )
    count = orig.terms.count.model_copy(update={"references": refs})
    terms = orig.terms.model_copy(update={"count": count})
    w = HypothesisWatch(watch_id=digest(terms), terms=terms)
    _, source = _tracked_days(known_brief, w, [(111, 111, 111, timedelta())], live=False)
    raw = source.raw_bars[-1].model_copy(update={"range_source": "CLOSE_ONLY"})
    source = source.model_copy(update={"raw_bars": (*source.raw_bars[:-1], raw)})
    change = b.evolution.changes[0].model_copy(update={"watch_id": w.watch_id})
    counter = b.model_copy(
        update={
            "evolution": b.evolution.model_copy(update={"changes": (change,), "additional": (w,)})
        }
    )
    (row,) = settle_wave_conditions(counter, source, None)
    wick, close = row["conditions"]
    assert row["swing_state"] == wick["swing_state"] == "INCOMPLETE"
    assert close["swing_state"] == close["short_state"] == "TOUCHED"
    assert close["touches"][0].reference_index == 1 and close["touches"][0].raw_bar_id == raw.bar_id


def test_interpretation_chain_adds_parent_then_tracks_undisplayed_first_touch(known_brief):
    """A synthetic reranking does not change a real endpoint or the old observation."""
    from elliottwaver.wave_history import bound_watches, update_history

    b = known_brief.brief
    w = next(
        x
        for x in b.index_decision.watches
        if any(r.condition.side == "HIGH" for r in x.terms.count.references)
    )
    chosen = next(r for r in known_brief.assessments if r.scenario_id == w.terms.count.scenario_id)
    threshold = next(
        r.condition.price for r in w.terms.count.references if r.condition.side == "HIGH"
    )
    prev_data = b.wave_evidence.model_copy(update={"sides": (), "contrasts": ()})
    other = [r for r in known_brief.assessments if r.scenario_id != chosen.scenario_id][:3]
    clean = b.index_decision.model_copy(update={"counts": (), "events": (), "watches": (w,)})
    original = chosen.model_copy(update={"rank": 2, "parent_slots": ()})
    first = b.model_copy(update={"wave_evidence": prev_data, "index_decision": clean})
    first = update_history(first, known_brief.prepared, [other[0], original], 20)
    start = next(c for c in first.evolution.changes if c.watch_id == w.watch_id)
    past = first
    steps = []
    prices = []
    for day, rank in enumerate([2, 4, 1]):
        prices.append(
            (
                b.latest_price,
                threshold + 1 if day == 2 else b.latest_price,
                b.latest_price,
                timedelta(),
            )
        )
        view, source = _tracked_days(known_brief, w, prices)
        previous = BriefPrevious(
            change="SAME_COUNT", reason="fixture", previous_digest=past.brief_digest
        )
        current = view.model_copy(
            update={
                "previous": previous,
                "brief_digest": digest(day),
                "wave_evidence": prev_data.model_copy(update={"counts": ()}),
                "index_decision": clean.model_copy(update={"watches": ()}),
            }
        )
        candidate = chosen.model_copy(update={"rank": rank, "parent_slots": (("impulse", 2),)})
        order = other.copy()
        order.insert(rank - 1, candidate)
        today = update_history(current, source, order, 20, past)
        item = next(c for c in today.evolution.changes if c.lineage == start.lineage)
        assert (
            item.watch_id == w.watch_id
            and item.first_rank == 2
            and item.first_session == b.market_asof
        )
        assert item.rank == rank and item.origin == b.brief_digest
        steps.append((item.kind, item.swing_state))
        past = today
    assert steps == [("SUPPORTED", "WAITING"), ("CONTINUES", "WAITING"), ("PROMOTED", "TOUCHED")]
    actual = bound_watches(past)[w.watch_id]
    assert actual.touches[0].raw_bar_id == source.raw_bars[-1].bar_id
    assert actual.terms == w.terms


def test_hidden_watch_leaves_pending_history_when_scope_becomes_incomparable(known_brief, tmp_path):
    import sqlite3
    from dataclasses import replace

    from elliottwaver.history import HistoryStore
    from elliottwaver.wave_history import settle_wave_history, update_history

    b = known_brief.brief
    store = HistoryStore(tmp_path / "cache")

    def save(brief):
        key = digest(brief.model_dump(mode="json", exclude={"brief_digest", "generated_at"}))
        brief = brief.model_copy(update={"brief_digest": key})
        path = publish_brief(replace(known_brief, brief=brief), tmp_path / "reports", formats=())
        store.register(brief, path)
        return store.load(store.by_digest(key))

    w = b.index_decision.watches[0]
    old_change = next(c for c in b.evolution.changes if c.watch_id == w.watch_id)
    decision = b.index_decision.model_copy(update={"watches": ()})
    old = save(
        b.model_copy(
            update={
                "index_decision": decision,
                "evolution": b.evolution.model_copy(
                    update={"changes": (old_change,), "additional": (w,)}
                ),
            }
        )
    )
    previous = BriefPrevious(
        change="NOT_COMPARABLE",
        input_change="SCOPE",
        reason="changed scope",
        previous_digest=old.brief_digest,
    )
    now = b.model_copy(
        update={"index_decision": decision.model_copy(update={"periods": ()}), "previous": previous}
    )
    rows = known_brief.assessments
    current = save(update_history(now, known_brief.prepared, rows, 20, old))
    change = next(c for c in current.evolution.changes if c.watch_id == w.watch_id)
    assert change.kind == change.short_state == change.swing_state == "NOT_COMPARABLE"
    assert not current.evolution.additional
    assert not settle_wave_history(current, known_brief.prepared)
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE briefs SET last_bar_end_at=? WHERE brief_digest=?",
            ("2030-02-20T00:00:00+00:00", current.brief_digest),
        )
    assert len(store.query(b.symbol, limit=1, include_pending=True)) == 1


@pytest.mark.parametrize("state", ["EXPIRED", "INCOMPLETE"])
def test_renewed_observation_settles_first_touch_without_another_brief(known_brief, state):
    from elliottwaver.schemas.brief import HypothesisWatch
    from elliottwaver.wave_history import settle_wave_history, update_history

    b = known_brief.brief
    d = b.index_decision
    w = next(
        x for x in d.watches if any(r.condition.side == "HIGH" for r in x.terms.count.references)
    )
    row = next(r for r in known_brief.assessments if r.scenario_id == w.terms.count.scenario_id)
    high = next(r.condition.price for r in w.terms.count.references if r.condition.side == "HIGH")
    terms = w.terms.model_copy(update={"periods": d.periods[:2], "short_sessions": 1})
    old = HypothesisWatch(watch_id=digest(terms), terms=terms)
    prev = b.model_copy(update={"index_decision": d.model_copy(update={"watches": (old,)})})
    prev = update_history(prev, known_brief.prepared, [row], 20)
    regular = (b.latest_price, b.latest_price, b.latest_price, timedelta())
    quotes = [regular if state == "EXPIRED" else None, regular]
    view, source = _tracked_days(known_brief, w, quotes)
    fresh = terms.model_copy(
        update={
            "periods": d.periods[2:4],
            "issued_at": view.as_of,
            "origin_session": view.market_asof,
            "signal_raw_bar_id": source.raw_bars[-1].bar_id,
            "origin_snapshot": source.snapshot_id,
        }
    )
    new = HypothesisWatch(watch_id=digest(fresh), terms=fresh)
    prior = BriefPrevious(change="SAME_COUNT", reason="fixture", previous_digest=prev.brief_digest)
    ended = old.model_copy(update={"state": state, "short_state": state})
    current = view.model_copy(
        update={
            "previous": prior,
            "source_snapshot_id": source.snapshot_id,
            "index_decision": d.model_copy(
                update={"periods": fresh.periods, "watches": (ended, new)}
            ),
        }
    )
    today = update_history(current, source, [row], 20, prev)
    assert [c.watch_id for c in today.evolution.changes] == [old.watch_id, new.watch_id]
    _, future = _tracked_days(
        known_brief, w, [*quotes, (b.latest_price, high + 1, b.latest_price, timedelta())]
    )
    results = {t["watch_id"]: t for t in settle_wave_history(today, future)}
    assert results[old.watch_id]["swing_state"] == state
    assert results[new.watch_id]["short_state"] == "TOUCHED"
    assert results[new.watch_id]["touches"][0].raw_bar_id == future.raw_bars[-1].bar_id
