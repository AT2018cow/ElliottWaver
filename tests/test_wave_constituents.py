"""Point-in-time panel checks with independently derived outcomes."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from pydantic import ValidationError
from test_classical_zigzag_issuance import _abc_fixture, _find

from elliottwaver.brief import build_brief
from elliottwaver.cli.index_context import attach_index_context, resolve_index_context
from elliottwaver.config import Settings
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.engine.wave_character import WaveCharacterTape
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.brief import Brief
from elliottwaver.schemas.index_context import (
    IndexContextDataset,
    WaveConstituentBar,
    WaveConstituentEvidence,
    WaveConstituentRoster,
)
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.wave_constituents import _PointInTimePanel, describe_wave_constituents


@pytest.fixture(scope="module")
def run_and_inputs():
    bundle = demo_bundle("SPX")
    bars = tuple(b.model_copy(update={"volume": 0.0, "amount": None}) for b in bundle.bars)
    bundle = bundle.model_copy(update={"bars": bars, "raw_bars": bars})
    request = AnalysisRequest(symbol="SPX", as_of=bundle.as_of, mode="FROZEN_DATA_REPLAY")
    return bundle, request


def _config(path=None, *, disabled=()):
    return Settings(
        analysis={"engine_profile": "classical_v1", "top_k": 2},
        search={"max_expansions": 400, "beam_width": 32},
        scoring={"min_quality": 0, "min_coverage": 0, "unclear_below": 0},
        classical_guidance={"disabled": disabled},
        index_guidance=dict(
            event_context=False,
            intraday_tracking=False,
            context_files={"SPX": path} if path is not None else {},
        ),
    )


@pytest.fixture(scope="module")
def normal(run_and_inputs):
    bundle, request = run_and_inputs
    return build_brief(request, bundle, _config(), include_weekly=False, check_windows=False)


def _roster(bars, *, index=0, sources=(("A", 0.7), ("B", 0.3)), stamp=None, revision=1):
    a, end = bars[index], bars[-1]
    known = stamp or a.start_at - timedelta(days=2)
    return WaveConstituentRoster(
        source="official-roster",
        revision=revision,
        announced_at=known,
        received_at=known,
        effective_from=a.session_date,
        effective_through=end.session_date,
        members=tuple({"symbol": s, "weight": v} for s, v in sources),
    )


def _bars(bars, timeframe="1d"):
    rows = []
    for i, row in enumerate(bars):
        for symbol, close, size in (
            ("A", 100 + i, 100 if i < 190 else 130),
            ("B", 700 - i, 200 if i < 190 else 100),
        ):
            rows.append(
                WaveConstituentBar(
                    symbol=symbol,
                    source="component-tape",
                    revision=1,
                    timeframe=timeframe,
                    session=row.session_date,
                    start_at=row.start_at,
                    end_at=row.end_at,
                    available_at=row.end_at,
                    received_at=row.end_at,
                    basis="split-stable-v1",
                    close=close,
                    volume=size,
                    volume_unit="shares",
                )
            )
    return tuple(rows)


@pytest.fixture(scope="module")
def dataset(normal):
    bars = normal.prepared.raw_bars
    return IndexContextDataset(symbol="SPX", wave_rosters=(_roster(bars),), wave_bars=_bars(bars))


def _metric(rows, scenario_id, method, label=None):
    (row,) = (
        row
        for row in rows
        if row.scenario_id == scenario_id
        and row.method == method
        and (label is None or row.label == label)
    )
    return row


def _main(run):
    return run.brief.cards[0].scenario_id


def _compute(run, data, minimum=0.7):
    identity = sha256(data.model_dump_json().encode()).hexdigest()
    return describe_wave_constituents(run.brief, run.result, run.prepared, data, identity, minimum)


def test_frozen_provider_file_reaches_normal_report_and_reads_back(
    run_and_inputs, normal, dataset, tmp_path
):
    _, request = run_and_inputs
    path = tmp_path / "context.json"
    text = dataset.model_dump_json()
    path.write_text(text)
    file_sha = sha256(text.encode()).hexdigest()
    settings = _config(path)
    store = SnapshotStore(tmp_path / "snapshots")
    inputs = resolve_index_context(
        normal, request, settings, HistoryStore(tmp_path / "reports"), store
    )
    run = attach_index_context(normal, inputs, settings)
    assert (store.root / "index-context" / (file_sha + ".json")).read_text() == text
    assert run.result == normal.result and run.brief.outlook == normal.brief.outlook
    actual = run.brief.index_context.wave_constituents
    key = _main(run)
    volume = _metric(actual, key, "VOLUME_PROXY_3_VS_1")
    assert (volume.status, volume.members, volume.coverage, volume.weight_coverage) == (
        "OBSERVED",
        2,
        1,
        1,
    )
    assert (volume.windows[0].trading_minutes, volume.windows[1].trading_minutes) == (1170, 1170)
    assert volume.value == pytest.approx(0.7 * 130 / 100 + 0.3 * 100 / 200)
    assert [m.reference for m in volume.samples] == [100, 200]
    assert [m.compared for m in volume.samples] == [130, 100]
    assert volume.dataset_sha256 == file_sha
    assert _metric(actual, key, "VOLUME_PROXY_5_VS_3").value == 1
    for label, direction in [("3", "UP"), ("4", "DOWN")]:
        breadth = _metric(actual, key, "LEG_BREADTH", label)
        assert breadth.value == 0.5 and breadth.direction == direction
    publication = publish_brief(run, tmp_path / "reports", formats=("md", "html"))
    archived, result = read_brief_report(publication)
    assert archived.index_context.wave_constituents == actual and result == run.result
    for filename in ("report.md", "index.html"):
        body = (publication / filename).read_text()
        assert "按浪成分证据" in body and "1.06 倍" in body and "50.0%" in body
    numeric = volume.model_dump(mode="json")
    numeric["value"] = 3
    with pytest.raises(ValidationError, match="disagrees"):
        WaveConstituentEvidence.model_validate(numeric)
    full = archived.model_dump(mode="json")
    full["index_context"]["wave_constituents"][0]["dataset_sha256"] = "1" * 64
    with pytest.raises(ValidationError, match="outside the issued count scope"):
        Brief.model_validate(full)


def test_frozen_constituent_breadth_follows_abc_not_an_impulse(tmp_path):
    bundle, req, settings, endpoints, _ = _abc_fixture(1, final=139.99)
    run = build_brief(req, bundle, settings, include_weekly=False, check_windows=False)
    (scenario,) = _find(run.result.scenarios, endpoints)
    assert scenario.scenario_id in {card.scenario_id for card in run.brief.cards}
    raw = run.prepared.raw_bars
    data = IndexContextDataset(symbol="SPX", wave_rosters=(_roster(raw),), wave_bars=_bars(raw))
    path = tmp_path / "abc-context.json"
    path.write_text(data.model_dump_json())
    configured = settings.model_copy(update={"index_guidance": _config(path).index_guidance})
    store = SnapshotStore(tmp_path / "snapshots")
    evidence = resolve_index_context(
        run, req, configured, HistoryStore(tmp_path / "reports"), store
    )
    with_breadth = attach_index_context(run, evidence, configured)
    path = publish_brief(with_breadth, tmp_path / "reports", formats=("md", "html"))
    brief, _ = read_brief_report(path)
    relevant = tuple(
        row
        for row in brief.index_context.wave_constituents
        if row.scenario_id == scenario.scenario_id
    )
    assert {row.method for row in relevant} == {"LEG_BREADTH"}
    assert [(row.label, row.direction, row.value) for row in relevant] == [
        ("A", "UP", 0.5),
        ("B", "DOWN", 0.5),
        ("C", "UP", 0.5),
    ]
    for left, right, row in zip(endpoints, endpoints[1:], relevant, strict=False):
        assert [(w.bar_ids, w.end_at) for w in row.windows] == [
            ((raw[i].bar_id,), raw[i].end_at) for i in (left, right)
        ]
    assert "B 浪（逆向回抽）" in (path / "report.md").read_text()
    assert brief.outlook == run.brief.outlook


def test_late_receipt_cannot_overwrite_an_observable_revision(normal, dataset):
    now = normal.brief.as_of
    revised = tuple(
        row.model_copy(
            update={"revision": 2, "volume": 9999, "received_at": now + timedelta(seconds=1)}
        )
        for row in dataset.wave_bars
        if row.symbol == "A"
    )
    data = dataset.model_copy(update={"wave_bars": (*dataset.wave_bars, *revised)})
    before = _compute(normal, data)
    row = _metric(before, _main(normal), "VOLUME_PROXY_3_VS_1")
    assert row.value == pytest.approx(1.06)
    assert all(item.evidence_id not in row.samples[0].input_ids for item in revised)
    assert row.known_at <= now


def test_rebalance_does_not_compare_a_different_universe_or_backfill_a_late_roster(normal, dataset):
    bars = normal.prepared.raw_bars
    incoming = _roster(bars, index=190, sources=(("A", 0.7), ("C", 0.3)))
    changed = dataset.model_copy(update={"wave_rosters": (*dataset.wave_rosters, incoming)})
    row = _metric(_compute(normal, changed), _main(normal), "VOLUME_PROXY_3_VS_1")
    assert row.status == "MEMBERSHIP_CHANGED" and row.value is None
    assert set(row.roster_ids) == {incoming.evidence_id, dataset.wave_rosters[0].evidence_id}
    late = dataset.wave_rosters[0].model_copy(
        update={
            "announced_at": bars[223].end_at,
            "received_at": bars[224].end_at,
        }
    )
    missing = dataset.model_copy(update={"wave_rosters": (late,)})
    row = _metric(_compute(normal, missing), _main(normal), "VOLUME_PROXY_3_VS_1")
    assert row.status == "MISSING_ROSTER" and row.value is None


def test_incomplete_bars_count_as_missing_not_zero(normal, dataset):
    bars = normal.prepared.raw_bars
    first = _compute(normal, dataset)
    volume = _metric(first, _main(normal), "VOLUME_PROXY_3_VS_1")
    partial = next(
        row
        for row in dataset.wave_bars
        if row.symbol == "B" and row.start_at == volume.windows[-1].start_at
    )
    rev = partial.model_copy(update={"revision": 2, "is_final": False, "volume": 100000})
    external = dataset.model_copy(update={"wave_bars": (*dataset.wave_bars, rev)})
    ready = _metric(_compute(normal, external), _main(normal), "VOLUME_PROXY_3_VS_1")
    assert ready.status == "INSUFFICIENT_COVERAGE" and ready.value is None
    assert (ready.coverage, ready.weight_coverage, ready.partial_members) == (0.5, 0.7, 1)
    allowed = _metric(_compute(normal, external, 0.5), _main(normal), "VOLUME_PROXY_3_VS_1")
    assert allowed.value == pytest.approx(1.3)
    assert allowed.samples[0].symbol == "A"
    assert allowed.windows[1].bar_ids[0] == next(
        b.bar_id for b in bars if b.start_at == partial.start_at
    )


def test_a_weight_update_uses_the_same_first_window_basis(normal, dataset):
    bars = normal.prepared.raw_bars
    changed = _roster(bars, index=190, sources=(("A", 0.2), ("B", 0.8)))
    data = dataset.model_copy(update={"wave_rosters": (*dataset.wave_rosters, changed)})
    row = _metric(_compute(normal, data), _main(normal), "VOLUME_PROXY_3_VS_1")
    assert row.status == "OBSERVED" and row.value == pytest.approx(1.06)
    assert [item.weight for item in row.samples] == [0.7, 0.3]
    assert changed.evidence_id in row.roster_ids


def test_feed_unit_and_native_priority_cannot_be_overwritten(normal, dataset):
    split = dataset.model_copy(
        update={
            "wave_bars": tuple(
                row.model_copy(update={"volume_unit": "lots"}) if row.symbol == "B" else row
                for row in dataset.wave_bars
            ),
        }
    )
    row = _metric(_compute(normal, split), _main(normal), "VOLUME_PROXY_3_VS_1")
    assert row.status == "MIXED_SOURCE" and row.value is None
    # Keep the ranking input fixed and vary the preserved raw volume witnesses.
    # A price transform can have a different volume field from its raw input.
    source = normal.prepared.model_copy(
        update={
            "raw_bars": tuple(
                row.model_copy(update={"volume": 1000.0}) for row in normal.prepared.raw_bars
            ),
        }
    )
    req = AnalysisRequest(symbol="SPX", as_of=source.as_of, mode="FROZEN_DATA_REPLAY")
    run = build_brief(req, source, _config(), include_weekly=False, check_windows=False)
    assert any(
        item.clause == "G13" and item.status == "OBSERVED"
        for card in run.brief.cards
        for item in card.classical_guidance.character_comparisons
    )
    assert {row.method for row in _compute(run, dataset)} == {"LEG_BREADTH"}
    suppressed = build_brief(
        req, source, _config(disabled=("G12", "G13")), include_weekly=False, check_windows=False
    )
    assert not _compute(suppressed, dataset)


def test_intraday_context_does_not_use_daily_records_or_late_partial_slots():
    bundle = demo_bundle("SPX", timeframe="15m")
    raw = bundle.raw_bars
    roster = _roster(raw)
    context = IndexContextDataset(
        symbol="SPX", wave_rosters=(roster,), wave_bars=_bars(raw[:8], "1d")
    )
    info = dict(
        scenario_id="count",
        method="VOLUME_PROXY_3_VS_1",
        label="3/1",
        direction=None,
        min_coverage=0.7,
        known_at=raw[7].end_at,
        dataset_sha="a" * 64,
    )

    def read(data, cutoff):
        return _PointInTimePanel(
            data, WaveCharacterTape(bundle), market_at=raw[7].end_at, evidence_at=cutoff, live=False
        ).evaluate((1, 2, 3), (5, 6, 7), **info)

    assert read(context, raw[7].end_at).status == "INSUFFICIENT_COVERAGE"
    exact = _bars(raw[:8], "15m")
    last = next(r for r in exact if r.symbol == "B" and r.end_at == raw[7].end_at)
    delayed = last.model_copy(update={"received_at": last.received_at + timedelta(seconds=3)})
    versions = context.model_copy(
        update={"wave_bars": tuple(delayed if r is last else r for r in exact)}
    )
    assert read(versions, raw[7].end_at).status == "INSUFFICIENT_COVERAGE"
    later = read(versions, delayed.received_at)
    assert later.status == "OBSERVED" and later.value == 1
    assert later.known_at == delayed.received_at and later.windows[1].end_at == raw[7].end_at


def test_intraday_roster_is_selected_at_exchange_open_not_first_retained_bar(monkeypatch):
    from elliottwaver import wave_constituents
    from elliottwaver.errors import DataError

    base = demo_bundle("SPX", timeframe="15m")
    opening = base.bars[0].start_at
    rows = base.bars[4:12]
    bundle = base.model_copy(
        update={
            "bars": rows,
            "raw_bars": rows,
            "expected_bar_starts": tuple(b.start_at for b in rows),
            "provenance": base.provenance.model_copy(update={"basis_date": rows[-1].session_date}),
        }
    )
    assert rows[0].start_at == opening + timedelta(hours=1)

    def read(known_at):
        cutoff = rows[-1].end_at
        dataset = IndexContextDataset(
            symbol="SPX",
            wave_rosters=(_roster(rows, stamp=known_at),),
            wave_bars=_bars(rows, "15m"),
        )
        return _PointInTimePanel(
            dataset,
            WaveCharacterTape(bundle),
            market_at=cutoff,
            evidence_at=cutoff,
            live=False,
        ).evaluate(
            (0,),
            (7,),
            scenario_id="opening-boundary",
            method="LEG_BREADTH",
            label="3",
            direction="UP",
            min_coverage=0.7,
            known_at=cutoff,
            dataset_sha="a" * 64,
        )

    assert read(opening + timedelta(minutes=30)).status == "MISSING_ROSTER"
    assert read(opening).status == "OBSERVED"

    def unavailable(*args, **kwargs):
        raise DataError("calendar unavailable")

    monkeypatch.setattr(wave_constituents, "load_calendar", unavailable)
    assert read(opening - timedelta(minutes=30)).status == "MISSING_ROSTER"


def test_legacy_input_cannot_claim_pit_roster_and_scope(dataset, normal):
    before = datetime(2023, 11, 27, tzinfo=UTC)
    legacy = IndexContextDataset.model_validate(
        {
            "symbol": "SPX",
            "membership": [
                dict(
                    symbol="A",
                    revision=1,
                    announced_at=before,
                    received_at=before,
                    effective_from="2024-01-01",
                    weight=1,
                )
            ],
        }
    )
    assert not _compute(normal, legacy)
    wrong = dataset.model_copy(update={"symbol": "NDX"})
    assert not _compute(normal, wrong)


def test_verified_daily_exchange_windows_can_align_with_a_provider_session_envelope():
    bundle = demo_bundle("SPX")
    start, end = datetime(2024, 11, 25).date(), datetime(2024, 12, 4).date()
    calendar = load_calendar(bundle.instrument, start, end)
    chosen = [s for s in calendar.sessions if start <= s.date <= end]
    raw = []
    component = []
    for b, session in zip(bundle.bars[: len(chosen)], chosen, strict=True):
        opened, closed, nominal = bar_window(session, "US")
        raw.append(
            b.model_copy(
                update={
                    "session_date": session.date,
                    "start_at": opened,
                    "end_at": closed,
                    "available_at": nominal,
                    "observed_at": nominal,
                }
            )
        )
        component.append(
            b.model_copy(
                update={
                    "session_date": session.date,
                    "start_at": session.open_at,
                    "end_at": session.close_at,
                }
            )
        )
    assert len(raw) == 7
    assert raw[0].end_at > component[0].end_at
    scope = bundle.model_copy(
        update={
            "bars": tuple(raw),
            "raw_bars": tuple(raw),
            "sessions": calendar.dates,
            "as_of": raw[-1].usable_at,
            "provenance": bundle.provenance.model_copy(
                update={"basis_date": raw[-1].session_date, "calendar_version": calendar.version}
            ),
        }
    )
    input_rows = _bars(component)
    dataset = IndexContextDataset(symbol="SPX", wave_rosters=(_roster(raw),), wave_bars=input_rows)

    def compare(dataset, left=(0, 1, 2), right=(4, 5, 6)):
        p = _PointInTimePanel(
            dataset,
            WaveCharacterTape(scope),
            market_at=scope.as_of,
            evidence_at=scope.as_of,
            live=False,
        )
        return p.evaluate(
            left,
            right,
            scenario_id="count",
            method="VOLUME_PROXY_3_VS_1",
            label="3/1",
            direction=None,
            min_coverage=0.7,
            known_at=raw[-1].usable_at,
            dataset_sha="a" * 64,
        )

    assert compare(dataset).value == 1
    holiday = compare(dataset, right=(3, 4, 5))
    assert (holiday.windows[0].trading_minutes, holiday.windows[1].trading_minutes) == (1170, 990)
    assert holiday.status == "UNMATCHED_DURATION"
    conflicting = _bars(raw[:1])[0]
    conflict = dataset.model_copy(update={"wave_bars": (*input_rows, conflicting)})
    assert compare(conflict).status == "INSUFFICIENT_COVERAGE"
