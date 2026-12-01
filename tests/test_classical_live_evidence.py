"""LIVE evidence must not be dated at a provider's earlier requested market cutoff."""

from datetime import datetime, timedelta

import pytest
from conftest import make_bar
from pydantic import ValidationError

from elliottwaver import brief as brief_module
from elliottwaver.cli import main as cli
from elliottwaver.config import Settings
from elliottwaver.data.demo import demo_bundle
from elliottwaver.engine.matcher import SearchBudget
from elliottwaver.engine.zigzag import extract
from elliottwaver.errors import DataError, ExportError
from elliottwaver.index_guidance import confirmation_evidence
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.schemas.wave import WaveLabel, WaveScenario
from elliottwaver.service import AnalysisService, prepare_bundle
from elliottwaver.visualization import brief_formatter as reports


def _intraday_input():
    base = demo_bundle("AAPL", timeframe="15m")
    bars = tuple(row.model_copy(update={"observed_at": row.end_at}) for row in base.bars)
    cutoff = bars[-2].end_at
    capture = bars[-1].end_at + timedelta(seconds=10)
    raw = (
        *bars[:-3],
        *(
            bar.model_copy(update={"observed_at": capture - timedelta(seconds=offset)})
            for bar, offset in zip(bars[-3:-1], (1, 2), strict=True)
        ),
        bars[-1],
    )
    full = base.model_copy(update={"bars": bars, "raw_bars": raw})
    return full, cutoff, capture


def _settings(tmp_path):
    return Settings(
        analysis={"engine_profile": "classical_v1", "scales": [2.0], "max_analysis_bars": 160},
        search={"max_expansions": 3500, "max_subwave_depth": 0},
        cache={"directory": tmp_path / "cache"},
        output={"directory": tmp_path / "reports", "formats": ["md"]},
    )


def test_market_slot_is_fixed_while_live_receipts_mature(tmp_path):
    source, cutoff, capture = _intraday_input()
    request = AnalysisRequest(symbol="AAPL", timeframe="15m", as_of=cutoff, evidence_as_of=capture)
    prepared = prepare_bundle(request, source)
    assert prepared.bars[-1] == source.bars[-2]
    assert prepared.raw_bars[-1].observed_at > prepared.as_of
    assert prepared.expected_bar_starts[-1] == source.bars[-2].start_at
    assert (
        source.raw_bars[-1].observed_at < capture
    )  # A newer available market bar is not eligible.

    missing = prepare_bundle(request.model_copy(update={"evidence_as_of": cutoff}), source)
    assert missing.bars[-1] == source.bars[-4]
    assert "STALE_SNAPSHOT" in missing.provenance.warnings
    with pytest.raises(DataError, match="frozen market or receipt cutoff"):
        AnalysisService(_settings(tmp_path)).analyze_prepared(request, source)

    with pytest.raises(ValidationError, match="receipt cutoff is LIVE-only"):
        AnalysisRequest(**{**request.model_dump(), "mode": "FROZEN_DATA_REPLAY"})
    frozen = request.model_copy(update={"evidence_as_of": None, "mode": "FROZEN_DATA_REPLAY"})
    assert prepare_bundle(frozen, source).snapshot_id == prepared.snapshot_id
    assert (
        AnalysisService(_settings(tmp_path)).analyze_bundle(frozen, source).evidence_as_of is None
    )


def test_pivot_uses_late_raw_prefix_without_changing_its_confirmation_bar():
    bars = tuple(
        bar.model_copy(update={"observed_at": bar.end_at})
        for bar in (make_bar(i, p) for i, p in enumerate([100, 110, 120, 108, 106, 119]))
    )
    late = bars[3].end_at + timedelta(seconds=30)
    raw = (bars[0], bars[1].model_copy(update={"observed_at": late}), *bars[2:])
    historical = extract(bars, (1.0,) * 6, 4.0, prefix_availability=True).confirmed[1]
    live = extract(bars, (1.0,) * 6, 4.0, receipt_bars=raw).confirmed[1]
    assert historical.kind == live.kind == "HIGH" and live.price == 120
    assert historical.confirmed_at == bars[3].end_at and live.confirmed_at == late
    assert live.confirmed_bar_id == historical.confirmed_bar_id == raw[3].bar_id
    assert live.pivot_id == historical.pivot_id
    budget = SearchBudget(100, live_evidence=True)
    witness = budget.prefix_witnesses(bars, raw, "test", late, ())
    assert witness.observable(live, budget.bar_id, budget.bar_position)
    assert not witness.observable(historical, budget.bar_id, budget.bar_position)
    assert budget.price_extents(bars, raw).range(0, 3).available_at == late

    base = demo_bundle("SPX")
    source = base.model_copy(
        update={"bars": bars[:4], "raw_bars": raw[:4], "as_of": bars[3].end_at}
    )
    scenario = WaveScenario.model_construct(completed_waves=(WaveLabel(label="1", pivot=live),))
    assert confirmation_evidence(scenario, source, (1.0,) * 6) is None
    confirmation = confirmation_evidence(scenario, source, (1.0,) * 6, evidence_as_of=late)
    assert confirmation.confirmed_at == late and confirmation.confirmation_price == 108
    assert confirmation.confirmation_bar_id == raw[3].bar_id


def test_live_brief_freezes_fetch_clock_and_retry_keeps_original_receipt(tmp_path, monkeypatch):
    full, cutoff, capture = _intraday_input()
    settings = _settings(tmp_path)
    actual = cutoff

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return actual.astimezone(tz)

    def fetch(request, _settings, **_kwargs):
        nonlocal actual
        assert request.as_of == cutoff and request.evidence_as_of is None
        actual = capture if actual == cutoff else capture + timedelta(seconds=6)
        return full

    def publish(*args):
        return reports.publish_brief(*args, clock=lambda: actual + timedelta(seconds=2))

    monkeypatch.setattr(cli, "datetime", Clock)
    monkeypatch.setattr(brief_module, "datetime", Clock)
    monkeypatch.setattr(cli, "parse_as_of", lambda *args: cutoff)
    monkeypatch.setattr(cli, "fetch_bundle", fetch)
    monkeypatch.setattr(cli, "publish_brief", publish)
    options = dict(settings=settings, timeframe="15m", weekly=False, window_check=False)
    run, path = cli._run_brief_core("AAPL", **options)
    brief, result = reports.read_brief_report(path)
    assert brief.as_of == result.as_of == cutoff
    assert brief.evidence_as_of == result.evidence_as_of == capture
    assert brief.last_bar_available_at == cutoff < brief.last_bar_observed_at < capture
    assert brief.last_bar_id == full.bars[-2].bar_id
    assert reports.read_issuance(path, brief) == capture + timedelta(seconds=2)
    assert "实时证据截止" in (path / "report.md").read_text()
    with pytest.raises(ExportError, match="no incomplete brief was published"):
        reports.publish_brief(run, tmp_path / "premature", ("md",), clock=lambda: cutoff)
    assert not list((tmp_path / "premature").rglob("issuance.json"))

    retry, same_path = cli._run_brief_core("AAPL", **options)
    assert same_path == path and retry.brief.brief_digest == brief.brief_digest
    assert retry.brief.evidence_as_of == capture


def test_nominal_buffer_does_not_mark_the_latest_eligible_bar_as_stale():
    bundle = demo_bundle("AAPL", timeframe="15m")
    last = bundle.bars[-1]
    ready = last.end_at + timedelta(minutes=20)
    raw = (*bundle.raw_bars[:-1], bundle.raw_bars[-1].model_copy(update={"available_at": ready}))
    source = bundle.model_copy(update={"as_of": ready, "raw_bars": raw})
    request = AnalysisRequest(
        symbol="AAPL",
        timeframe="15m",
        mode="FROZEN_DATA_REPLAY",
        as_of=last.end_at + timedelta(minutes=5),
    )
    at_buffer = prepare_bundle(request, source)
    assert at_buffer.raw_bars[-1] == raw[-2]
    assert "STALE_SNAPSHOT" not in at_buffer.provenance.warnings
    mature = prepare_bundle(request.model_copy(update={"as_of": ready}), source)
    assert mature.raw_bars[-1] == raw[-1]
