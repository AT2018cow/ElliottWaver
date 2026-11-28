import csv
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from elliottwaver.data.demo import demo_bundle
from elliottwaver.evaluation import theory_blind
from elliottwaver.evaluation.theory_grid import TheorySlot, load_theory_grid, read_sealed_grid
from elliottwaver.util import digest
from scripts import wave_theory_blind as cli

PROTOCOLS = Path(__file__).resolve().parents[1] / "docs/protocols"


@pytest.fixture
def protocol():
    return load_theory_grid(PROTOCOLS / "elliott-wave-history-v1.yaml")


def test_formal_selection_uses_the_bound_blind_set_without_reading_holdout_prices(protocol):
    grid = read_sealed_grid(PROTOCOLS / "elliott-wave-history-grid-v1.json", protocol)
    scope, slots = theory_blind.select_review_slots(protocol, grid)
    assert scope == "FROZEN_HOLDOUT"
    assert len(slots) == len(protocol.samples) * protocol.blind_cases_per_sample == 20
    assert [slot.key for slot in slots] == [
        key for sample in protocol.samples for key in grid["selection"][sample.key]["blind"]
    ]
    with pytest.raises(ValueError, match="development slots"):
        theory_blind.select_review_slots(protocol, grid, (slots[0].key,))
    with pytest.raises(ValueError, match="non-holdout"):
        theory_blind.select_review_slots(protocol, grid, day_use=(slots[0].key,))
    sample = protocol.samples[0].key
    grid["selection"][sample]["blind"].reverse()
    with pytest.raises(ValueError, match="blind holdout selection differs"):
        theory_blind.select_review_slots(protocol, grid)


def test_changed_candidate_rejects_formal_export_before_opening_any_snapshot(
    tmp_path, monkeypatch, capsys
):
    grid = PROTOCOLS / "elliott-wave-history-grid-v1.json"
    policy = PROTOCOLS / "elliott-wave-history-v1.yaml"
    candidate = tmp_path / "candidate.yaml"
    candidate.write_text("analysis:\n  engine_profile: classical_v1\n")
    seal = tmp_path / "seal.json"
    loaded = read_sealed_grid(grid, load_theory_grid(policy))
    seal.write_text(json.dumps(cli.candidate_seal(loaded, candidate)))
    before = cli.candidate_seal(loaded, candidate)
    candidate.write_text(
        "analysis:\n  engine_profile: classical_v1\nsearch:\n  max_expansions: 100000\n"
    )
    assert before != cli.candidate_seal(loaded, candidate)
    output = tmp_path / "must-not-write"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "blind",
            "export",
            "--protocol",
            str(policy),
            "--grid",
            str(grid),
            "--out",
            str(output),
            "--seal",
            str(seal),
            "--candidate-config",
            str(candidate),
        ],
    )

    def must_not_open(*args, **kwargs):
        pytest.fail("holdout opened before verifying candidate source and configuration")

    monkeypatch.setattr(cli, "export_review_packet", must_not_open)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2 and not output.exists()
    assert "differs from the seal" in capsys.readouterr().err


def _slot(bars, pos, *, timeframe="15m", count=3, sample="us_intraday"):
    bar = bars[pos]
    return TheorySlot(
        sample=sample,
        timeframe=timeframe,
        split="development",
        session=bar.session_date,
        slot="open_2" if timeframe == "15m" else "session_close",
        status="PRESENT",
        start=bar.start_at,
        end=bar.end_at,
        cutoff=bar.usable_at,
        signal_bar_id=bar.bar_id,
        available_bars=count,
    )


def test_review_prefix_pins_signal_even_when_next_minutes_share_cutoff():
    demo = demo_bundle("SPX", timeframe="15m")
    bars = list(demo.bars[:7])
    bars[3] = bars[3].model_copy(update={"available_at": bars[4].end_at})
    source = demo.model_copy(update={"bars": tuple(bars), "raw_bars": tuple(bars)})
    slot = _slot(bars, 3)
    prefix = theory_blind.review_prefix(source, slot, 3)
    assert [x for x, _ in prefix] == bars[1:4]
    assert bars[4].usable_at == slot.cutoff and bars[3].observed_at > slot.cutoff
    assert prefix[-1][1].bar_id == slot.signal_bar_id
    # Raw evidence after the registered clock is not silently treated as a complete case.
    raw = bars.copy()
    raw[2] = raw[2].model_copy(update={"available_at": slot.cutoff + timedelta(seconds=1)})
    with pytest.raises(ValueError, match="unavailable expected bar"):
        theory_blind.review_prefix(source.model_copy(update={"raw_bars": tuple(raw)}), slot, 3)
    missing = (*bars[:2], *bars[3:])
    with pytest.raises(ValueError, match="missing or unavailable expected bar"):
        theory_blind.review_prefix(
            source.model_copy(update={"bars": missing, "raw_bars": missing}), slot, 3
        )
    with pytest.raises(ValueError, match="registered signal"):
        theory_blind.review_prefix(
            source, slot.model_copy(update={"signal_bar_id": bars[4].bar_id}), 3
        )


@pytest.fixture
def packet(request, protocol, tmp_path, monkeypatch):
    day_use = getattr(request, "param", "DEVELOPMENT_ONLY") == "DAY_USE_REVIEW"
    source = demo_bundle("SPX")
    cases = (
        _slot(source.bars, 140, timeframe="1d", count=3, sample="us_daily"),
        _slot(source.bars, 141, timeframe="1d", count=3, sample="us_daily").model_copy(
            update={"split": "calibration"} if day_use else {}
        ),
    )
    sample = next(s for s in protocol.samples if s.key == "us_daily").model_copy(
        update={
            "feed": source.provenance.feed,
            "adjustment": source.provenance.adjustment,
            "snapshot_id": source.snapshot_id,
        }
    )
    protocol = protocol.model_copy(
        update={
            "samples": (sample,),
            "baseline": protocol.baseline.model_copy(update={"lookback_bars": 3}),
            "performance": (
                protocol.performance
                if day_use
                else protocol.performance.model_copy(update={"min_prefix_bars": 2})
            ),
        }
    )
    grid = {
        "grid_digest": "test-grid",
        "slots": [dict(key=slot.key, **slot.model_dump(mode="json")) for slot in cases],
        "samples": {sample.key: source.provenance.model_dump(mode="json")},
    }

    class Store:
        def __init__(self, root):
            pass

        def load(self, snapshot_id):
            assert snapshot_id == source.snapshot_id
            return source

    monkeypatch.setattr(theory_blind, "SnapshotStore", Store)
    output = tmp_path / "blind"
    keys = tuple(slot.key for slot in cases)
    if day_use:
        with pytest.raises(ValueError, match="development slots"):
            theory_blind.select_review_slots(protocol, grid, (keys[0],))
        with pytest.raises(ValueError, match="distinct"):
            theory_blind.select_review_slots(protocol, grid, day_use=(keys[0], keys[0]))
        with pytest.raises(ValueError, match="either"):
            theory_blind.select_review_slots(protocol, grid, (keys[0],), day_use=(keys[1],))
    receipt = theory_blind.export_review_packet(
        protocol,
        grid,
        tmp_path,
        output,
        development=() if day_use else keys,
        day_use=keys if day_use else (),
    )
    return output, receipt, source, cases


@pytest.mark.parametrize("packet", ["DEVELOPMENT_ONLY", "DAY_USE_REVIEW"], indirect=True)
def test_price_only_packet_is_anonymous_and_reviewed_endpoints_round_trip(packet, tmp_path):
    output, receipt, source, cases = packet
    assert receipt["scope"] == (
        "DAY_USE_REVIEW" if cases[1].split == "calibration" else "DEVELOPMENT_ONLY"
    )
    assert len(receipt["cases"]) == 2
    public = output / "review"
    for file in public.rglob("*"):
        if file.is_file():
            text = file.read_text()
            assert "SPX" not in text and "snapshot_id" not in text
            assert "quality_score" not in text and "rank" not in text
            assert all(case.session.isoformat() not in text for case in cases)
    case, metadata = next(iter(receipt["cases"].items()))
    slot = next(slot for slot in cases if slot.key == metadata["slot"])
    bars = theory_blind.review_prefix(source, slot, 3)
    records = list(csv.DictReader((public / f"data/{case}.csv").read_text().splitlines()))
    assert [float(r["high"]) for r in records] == [a.high for a, _ in bars]
    document = _label_document(output)
    label = next(row for row in document["cases"] if row["case_id"] == case)
    label.update(
        status="REVIEWED", uncertainty="could have a smaller degree", counts=[_sample_count()]
    )
    path = tmp_path / "review.json"
    path.write_text(json.dumps(document))
    checked = theory_blind.validate_review_submission(output, path)
    assert checked["state"] == "LABELS_RECORDED_NOT_SCORED"
    assert checked["scope"] == receipt["scope"]
    assert checked["grid_digest"] == receipt["grid_digest"]
    assert checked["candidate_seal_digest"] is None
    assert {row["status"] for row in checked["samples"]} == {"ABSTAIN", "REVIEWED"}
    (witness,) = checked["witnesses"]
    assert witness["raw_bar_ids"] == [bars[0][1].bar_id, bars[-1][1].bar_id]


def _label_document(output):
    doc = json.loads((output / "review/labels-template.json").read_text())
    doc["reviewer"] = "reviewer-A"
    for row in doc["cases"]:
        row.update(status="ABSTAIN", uncertainty="insufficient structure")
    return doc


def test_label_validation_keeps_candidate_and_grid_linked_even_with_valid_packet_digest(
    packet, tmp_path
):
    packet_path, receipt, _, _ = packet
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps(_label_document(packet_path)))
    private = dict(receipt, scope="FROZEN_HOLDOUT")
    private.pop("receipt_digest")
    private["receipt_digest"] = digest(private)
    (packet_path / "receipt.private.json").write_text(json.dumps(private))
    with pytest.raises(ValueError, match="scope and candidate seal differ"):
        theory_blind.validate_review_submission(packet_path, labels)


def _sample_count(last=3):
    return {
        "role": "PRIMARY",
        "pattern": "IMPULSE",
        "degree": "UNKNOWN",
        "stage": "DEVELOPING",
        "endpoints": [
            {"bar": 1, "side": "LOW", "label": "0"},
            {"bar": last, "side": "HIGH", "label": "1"},
        ],
    }


@pytest.mark.parametrize("fault", ["missing", "duplicate", "future", "tamper", "extra"])
def test_dirty_chart_or_incomplete_review_cannot_enter_the_ledger(packet, tmp_path, fault):
    output, _, _, _ = packet
    document = _label_document(output)
    expected = "each frozen case"
    if fault == "missing":
        document["cases"].pop()
    elif fault == "duplicate":
        document["cases"].append(document["cases"][0])
    elif fault == "future":
        document["cases"][0].update(status="REVIEWED", counts=[_sample_count(last=4)])
        expected = "beyond cutoff"
    elif fault == "tamper":
        (output / "review/index.html").write_text("rewritten chart")
        expected = "reviewer file differs"
    else:
        (output / "review/candidate-result.json").write_text("{}")
        expected = "file set differs"
    path = tmp_path / "returned.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match=expected):
        theory_blind.validate_review_submission(output, path)
