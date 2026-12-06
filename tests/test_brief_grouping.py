"""An independent price path where 152 is both a motive tip and a flat B."""

import json
from datetime import timedelta
from io import StringIO

import pytest
from rich.console import Console
from typer.testing import CliRunner

from elliottwaver.brief import attach_previous, build_brief, compare_decisions
from elliottwaver.cli.console_render import render_outlook
from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report


@pytest.fixture(scope="module")
def grouping_path():
    segment = (
        108,
        100,
        120,
        110,
        150,
        144,
        147,
        140,
        147,
        144,
        152,
        148,
        154,
        156,
    )
    settings = Settings(
        analysis=dict(
            engine_profile="classical_v1", scales=(0.2, 2.0), top_k=20, min_anchor_bars=6
        ),
        search=dict(max_subwave_depth=1, max_expansions=30000),
        scoring=dict(min_quality=0, min_coverage=0),
    )
    base = demo_bundle("SPX")
    prices = [107.0] * 105 + list(segment)
    rows = tuple(
        bar.model_copy(
            update=dict(
                open=p, high=p, low=p, close=p, amount=bar.volume * p, observed_at=bar.end_at
            )
        )
        for bar, p in zip(base.bars[: len(prices)], prices, strict=True)
    )

    def source(bars):
        return base.model_copy(
            update=dict(
                bars=bars,
                raw_bars=bars,
                as_of=bars[-1].usable_at,
                provenance=base.provenance.model_copy(update={"basis_date": bars[-1].session_date}),
            )
        )

    def run(step, *, bars=rows):
        request = AnalysisRequest(
            symbol="SPX",
            as_of=rows[105 + step].usable_at,
            mode="FROZEN_DATA_REPLAY",
        )
        return build_brief(
            request, source(bars), settings, include_weekly=False, check_windows=False
        )

    return rows, source, run


def test_shared_extreme_survives_ranking_and_archives_without_future_confirmation(
    grouping_path, tmp_path
):
    rows, _, run = grouping_path
    before = run(10)
    issued = run(11, bars=rows[:117])
    with_future = run(11)
    (pair,) = issued.brief.grouping_alternatives
    assert pair == with_future.brief.grouping_alternatives[0]
    assert issued.brief.result_digest == with_future.brief.result_digest
    assert before.brief.as_of < pair.flat.shared_point.confirmed_at <= issued.brief.as_of
    assert all(pair.bar_id != item.bar_id for item in before.brief.grouping_alternatives)
    assert pair.bar_id == rows[115].bar_id
    assert pair.flat.shared_point.price == pair.extension.shared_point.price == 152
    assert [wave.pivot.price for wave in pair.flat.fixed_waves] == [150, 140, 152]
    assert [wave.pivot.price for wave in pair.extension.fixed_waves] == [100, 120, 110]
    assert pair.flat.original_rank is None
    assert pair.flat.scenario_id not in {item.scenario_id for item in issued.result.scenarios}
    assert pair.flat.scenario_id not in {item.scenario_id for item in issued.brief.outlook.cases}
    assert pair.flat.proof_status == "PENDING"
    assert pair.extension.proof_status == "PENDING"

    path = publish_brief(issued, tmp_path, formats=("md", "html"), renderer="svg")
    archived, result = read_brief_report(path)
    assert archived.grouping_alternatives == (pair,)
    assert result.scenarios == issued.result.scenarios
    stream = StringIO()
    render_outlook(archived, console=Console(file=stream, width=240))
    for rendered in (
        (path / "report.md").read_text(),
        (path / "index.html").read_text(),
        stream.getvalue(),
    ):
        assert "同一极值的两种数法" in rendered
        assert "150 → 140 → 152" in rendered
        assert "平台形 B 已确认，C 仍形成" in rendered


def test_only_the_branch_with_a_crossed_invalidation_is_invalidated(grouping_path, tmp_path):
    rows, _, run = grouping_path
    issued = run(11)
    latest = run(12)
    (pair,) = issued.brief.grouping_alternatives
    updated = attach_previous(
        latest,
        issued.brief,
        previous_source=issued.source,
        current_source=latest.source,
        previous_result=issued.result,
    )
    checks = updated.brief.previous.grouping_followups
    assert [(item.scenario_id, item.status) for item in checks] == [
        (pair.extension.scenario_id, "NO_HIT"),
        (pair.flat.scenario_id, "INVALIDATED"),
    ]
    assert not checks[0].hits
    (hit,) = checks[1].hits
    assert (hit.condition.kind, hit.condition.side, hit.condition.price) == (
        "INVALIDATION",
        "HIGH",
        152,
    )
    assert (hit.bar_id, hit.observed, hit.observable_at) == (
        rows[117].bar_id,
        154,
        rows[117].usable_at,
    )
    assert updated.brief.previous.change != "HARD_INVALIDATED"
    assert not updated.brief.previous.triggered_conditions
    path = publish_brief(updated, tmp_path, formats=("md",))
    assert read_brief_report(path)[0].previous.grouping_followups == checks
    assert "上次并列数法分别核对" in (path / "report.md").read_text()
    store = HistoryStore(tmp_path / "cache")
    store.register(issued.brief, publish_brief(issued, tmp_path, formats=()))
    store.register(updated.brief, path)
    config = tmp_path / "config.yaml"
    config.write_text(f"cache:\n  directory: {tmp_path / 'cache'}\n")
    command = ["history", "SPX", "--mode", "frozen", "--config", str(config)]
    history = CliRunner().invoke(app, [*command, "--json"])
    assert history.exit_code == 0, history.output
    records = {item["brief_digest"]: item for item in json.loads(history.output)}
    assert [
        item["status"] for item in records[updated.brief.brief_digest]["grouping_followups"]
    ] == ["NO_HIT", "INVALIDATED"]
    assert records[issued.brief.brief_digest]["grouping_alternatives"][0]["bar_id"] == pair.bar_id
    console = CliRunner().invoke(app, command, terminal_width=236)
    assert console.exit_code == 0, console.output
    assert "平台形" in console.output and "已触及本支失效条件" in console.output


def test_missing_or_late_prefix_does_not_backdate_branch_invalidation(grouping_path):
    rows, source, run = grouping_path
    before = run(11)
    after = run(13)
    absent = source((*rows[:117], rows[118]))
    replay = compare_decisions(
        before.brief, after.brief, previous_source=before.source, current_source=absent
    )
    assert [item.status for item in replay.grouping_followups] == ["INCOMPLETE", "INCOMPLETE"]
    (hit,) = replay.grouping_followups[1].hits
    assert hit.after_gap and hit.bar_id == rows[118].bar_id

    # Later receipt of the first crossed bar makes that hit later, not earlier.
    at = rows[118].usable_at
    received_at = at + timedelta(seconds=10)
    late = rows[117].model_copy(update={"observed_at": received_at})
    delayed = source((*rows[:117], late, rows[118]))
    previous_live = before.brief.model_copy(update={"mode": "LIVE"})
    for evidence_at in (at, received_at):
        current_live = after.brief.model_copy(
            update={"mode": "LIVE", "evidence_as_of": evidence_at, "last_bar_observed_at": at}
        )
        comparison = compare_decisions(
            previous_live,
            current_live,
            previous_source=before.source,
            current_source=delayed,
            previous_visible_at=previous_live.as_of,
        )
        unissued = compare_decisions(
            previous_live, current_live, previous_source=before.source, current_source=delayed
        )
        assert all(
            item.status == "NOT_COMPARABLE" and not item.hits
            for item in unissued.grouping_followups
        )
        flat = comparison.grouping_followups[1]
        if evidence_at == at:
            assert flat.status == "INCOMPLETE"
            assert flat.hits[0].after_gap
        else:
            assert flat.status == "INVALIDATED"
            assert (flat.hits[0].bar_id, flat.hits[0].observable_at) == (late.bar_id, received_at)


def test_same_bar_ambiguity_stays_in_its_own_count(grouping_path):
    rows, _, run = grouping_path
    before = run(11)
    wide = rows[117].model_copy(update={"low": 138.0})
    after = run(12, bars=(*rows[:117], wide))
    comparison = compare_decisions(
        before.brief, after.brief, previous_source=before.source, current_source=after.source
    )
    extension, flat = comparison.grouping_followups
    assert extension.status == "NO_HIT"
    assert flat.status == "AMBIGUOUS"
    assert {hit.condition.kind for hit in flat.hits} == {"INVALIDATION", "CONFIRMATION"}
    assert {hit.bar_id for hit in flat.hits} == {wide.bar_id}
