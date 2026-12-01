import hashlib
import json
from datetime import datetime, timedelta
from shutil import copytree
from unittest.mock import patch

import pytest
from test_outlook_condition_audit import issued_path  # noqa: F401

from elliottwaver.brief import attach_previous, build_brief, compare_decisions
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.errors import DataError
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest, Bar
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.util import canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.chart_builder import svg_chart
from elliottwaver.visualization.report_formatter import publish_report
from elliottwaver.visualization.report_index import write_report_index


def test_analysis_latest_orders_real_slots_and_isolates_mode(tmp_path):
    demo = demo_bundle("AAPL")
    source = demo.model_copy(
        update={
            "provenance": demo.provenance.model_copy(update={"feed": "sip"}),
            "as_of": demo.as_of + timedelta(minutes=2),
        }
    )
    service = AnalysisService(Settings())

    def publish(mode, minute):
        req = AnalysisRequest(
            symbol="AAPL", mode=mode, as_of=demo.as_of + timedelta(minutes=minute)
        )
        prepared = prepare_bundle(req, source)
        return publish_report(
            service.analyze_bundle(req, prepared), prepared, tmp_path, formats=("md",)
        )

    latest = publish("LIVE", 2)
    pointer = next(latest.parent.glob("latest_*.json"))
    before = pointer.read_bytes()
    older = publish("LIVE", 1)
    frozen = publish("FROZEN_DATA_REPLAY", 0)
    assert len({latest, older, frozen}) == 3
    assert pointer.read_bytes() == before
    assert json.loads(before)["path"] == latest.name
    frozen_pointer = next(latest.parent.glob("latest_*_frozen_data_replay.json"))
    assert json.loads(frozen_pointer.read_bytes())["path"] == frozen.name

    shelf = tmp_path / "isolation" / "AAPL"
    clone = copytree(frozen, shelf / "archive" / "analysis" / frozen.name)
    assert "回放和演示" in write_report_index(shelf).read_text()
    manifest_path = clone / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["catalog"]["mode"] = "LIVE"
    manifest_path.write_text(canonical_json(manifest))
    page = write_report_index(shelf).read_text()
    assert "最新实时报告" not in page and frozen.name not in page


def test_live_receipt_downgrade_never_enters_point_in_time_history(tmp_path):
    source = demo_bundle("AAPL")
    now = source.as_of

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    with patch("elliottwaver.brief.datetime", Clock):
        run = build_brief(
            AnalysisRequest(symbol="AAPL", as_of=now),
            source,
            Settings(),
            include_weekly=False,
            check_windows=False,
        )
    issued = now + timedelta(minutes=3)
    report = publish_brief(run, tmp_path, formats=(), clock=lambda: issued)
    history = HistoryStore(tmp_path / "db")
    history.register(run.brief, report)
    assert history.query("AAPL", mode="LIVE", visible_by=issued)
    assert not history.query("AAPL", mode="LIVE", visible_by=now)

    clone = copytree(report, tmp_path / "legacy-shape")
    (clone / "issuance.json").unlink()
    path = clone / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["schema_version"] = "1.1"
    path.write_text(canonical_json(manifest))
    with pytest.raises(DataError, match="publication receipt"):
        read_brief_report(clone)

    # Archives genuinely predating the marker are still readable, but are
    # not proof of publication at any historical cutoff.
    path = clone / "brief.json"
    body = json.loads(path.read_bytes())
    body.pop("issuance_required")
    body["brief_digest"] = digest(
        {k: v for k, v in body.items() if k not in {"brief_digest", "generated_at"}}
    )
    path.write_text(canonical_json(body))
    manifest["brief_digest"] = body["brief_digest"]
    manifest["files"]["brief.json"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (clone / "manifest.json").write_text(canonical_json(manifest))
    old, _ = read_brief_report(clone)
    legacy = HistoryStore(tmp_path / "legacy-db")
    legacy.register(old, clone)
    assert legacy.query("AAPL", mode="LIVE")
    assert not legacy.query("AAPL", mode="LIVE", visible_by=issued)
    assert legacy.previous(old.model_copy(update={"brief_digest": "next", "as_of": issued})) is None


@pytest.mark.parametrize("filename", ["daily.json", "weekly.json"])
def test_brief_archive_analysis_mode_must_match(tmp_path, filename):
    if filename == "weekly.json":
        weekly = demo_bundle("AAPL", timeframe="1w")
        source = weekly.model_copy(
            update={
                "timeframe": "1d",
                "bars": weekly.daily_context,
                "raw_bars": weekly.raw_daily_context,
                "daily_context": (),
                "raw_daily_context": (),
                "expected_bar_starts": (),
            }
        )
    else:
        source = demo_bundle("AAPL")
    req = AnalysisRequest(symbol="AAPL", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    run = build_brief(req, source, Settings(), check_windows=False)
    report = publish_brief(run, tmp_path, formats=())
    assert read_brief_report(report)[0].mode == "FROZEN_DATA_REPLAY"
    path = report / filename
    body = json.loads(path.read_bytes())
    body["mode"] = "LIVE"
    path.write_text(canonical_json(body))
    path = report / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["files"][filename] = hashlib.sha256((report / filename).read_bytes()).hexdigest()
    path.write_text(canonical_json(manifest))
    with pytest.raises(DataError, match="analysis identity mismatch"):
        read_brief_report(report)


def test_stopped_projection_has_no_active_geometry(issued_path):  # noqa: F811
    _, _, run, _, _ = issued_path
    case = run.brief.outlook.cases[2]
    card = next(c for c in run.brief.cards if c.scenario_id == case.scenario_id)
    index, scenario = next(
        (i, s) for i, s in enumerate(run.result.scenarios) if s.scenario_id == case.scenario_id
    )
    assert (scenario.pattern_type, scenario.stage) == ("DIAGONAL", "COMPLETE")
    assert case.target_mode == "NONE"
    assert all(e.reason == "STOP_ALREADY_HIT" for e in case.events)
    assert not card.target_zones and not scenario.target_zones and not scenario.projected_path
    svg = svg_chart(run.result, run.prepared, index).decode()
    assert "fill: #6ec59c" not in svg and "stroke: #379e78" not in svg
    assert run.brief.outlook.cases[0].target_mode != "NONE"


def test_historical_wick_must_be_verified_on_both_sides(issued_path):  # noqa: F811
    source_for, rows, initial, options, split = issued_path
    base = Bar.model_validate(
        rows[split].model_dump()
        | {
            "open": 120,
            "high": 121,
            "low": 98,
            "close": 120,
        }
    )
    for kind in ("OHLC", "COMPONENT_EXTREMA"):
        raw = base.model_copy(update={"range_source": kind})
        source = source_for((*rows[:split], base)).model_copy(
            update={"raw_bars": (*rows[:split], raw)}
        )
        req = AnalysisRequest(symbol="SPX", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
        current = build_brief(
            req, source, Settings(**options), include_weekly=False, check_windows=False
        )
        compared = compare_decisions(
            initial.brief,
            current.brief,
            previous_result=initial.result,
            current_result=current.result,
            previous_source=initial.source,
            current_source=source,
        )
        assert (compared.change == "HARD_INVALIDATED") == (kind == "OHLC")
        assert any(
            event.get("kind") == "INVALIDATION" and event["status"] == "TRIGGERED"
            for event in compared.events
        ) == (kind == "OHLC")


def test_daily_history_cannot_use_the_bar_before_verified_issuance(issued_path, tmp_path):  # noqa: F811
    source_for, rows, _, options, split = issued_path
    early_source = source_for(rows[:split])
    current_source = source_for(rows[: split + 2])
    late_issue = rows[split].end_at + timedelta(minutes=4)
    now = late_issue

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    def make(source, issuance=None):
        req = AnalysisRequest(symbol="SPX", as_of=source.as_of, evidence_as_of=source.as_of)
        with patch("elliottwaver.brief.datetime", Clock):
            return build_brief(
                req,
                source,
                Settings(**options),
                include_weekly=False,
                check_windows=False,
                outlook_issued_at=issuance,
            )

    prior = make(early_source, late_issue)
    published = publish_brief(prior, tmp_path, formats=(), clock=lambda: late_issue)
    history = HistoryStore(tmp_path / "db")
    history.register(prior.brief, published)
    now = current_source.as_of
    current = make(current_source)
    assert history.previous(current.brief)["brief_digest"] == prior.brief.brief_digest
    attached = attach_previous(
        current,
        prior.brief,
        str(published),
        previous_source=early_source,
        current_source=current_source,
        previous_result=prior.result,
    )
    assert not any(
        event.get("bar_id") == rows[split].bar_id for event in attached.brief.previous.events
    )
