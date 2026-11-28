import json
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from operator import ge, gt, le
from pathlib import Path

from elliottwaver.data.calendar import Session, TradingCalendar
from elliottwaver.data.demo import demo_bundle
from elliottwaver.evaluation import theory_grid
from elliottwaver.evaluation.theory_catalog import load_theory_catalog
from elliottwaver.evaluation.theory_grid import TheorySample, TheoryWindows, load_theory_grid
from elliottwaver.util import digest

ROOT = Path(__file__).resolve().parents[1]
PROTOCOLS = ROOT / "docs" / "protocols"


def test_theory_catalog_covers_every_documented_group_and_names_routes():
    catalog = load_theory_catalog(PROTOCOLS / "elliott-wave-clauses-v1.yaml")
    markdown = (PROTOCOLS / "elliott-wave-theory-coverage.md").read_text()
    groups = re.findall(r"^\| ([FMCGX]\d\d) \|", markdown, re.MULTILINE)
    assert set(groups) == catalog.groups.keys()
    assert len(groups) == len(set(groups)) == 61
    assert catalog.initial_acceptance_state == "NOT_RUN"
    for group in catalog.groups.values():
        assert all((ROOT / "src" / "elliottwaver" / route).is_file() for route in group.routes)
        assert all(all(assertion[2:]) for assertion in group.assertions.values())


def test_theory_signoff_ledger_preserves_every_frozen_assertion_and_count():
    catalog = load_theory_catalog(PROTOCOLS / "elliott-wave-clauses-v1.yaml")
    ledger = ROOT / "docs" / "reviews" / "2026-11-27-wave-theory-assertions.md"
    labels = {
        "hard": "硬规则",
        "form": "结构与位置",
        "guide": "可计算指引",
        "qualitative": "定性指引",
        "engineering": "工程",
    }
    states = ("已验收", "有局部证据", "未登记证据")
    expected = {
        f"{key}.{name}": (group.batch, labels[assertion.strength])
        for key, group in catalog.groups.items()
        for name, assertion in group.assertions.items()
    }
    counts = Counter()
    actual = {}
    totals = {}
    batch = None
    for line in ledger.read_text().splitlines():
        if heading := re.match(r"^## (T\d)\s", line):
            batch = heading[1]
        if row := re.fullmatch(r"\| `([^\s`]+)` \| ([^|]+) \| ([^|]+) \| ([^|]+) \|", line):
            identifier, label, state, note = (item.strip() for item in row.groups())
            assert identifier not in actual and batch is not None
            assert state in states and note
            links = re.findall(r"\]\(([^)]+)\)", note)
            if state != "未登记证据":
                assert links, identifier
            assert all((ledger.parent / link.split("#", maxsplit=1)[0]).is_file() for link in links)
            actual[identifier] = (batch, label)
            counts[label, state] += 1
        if row := re.fullmatch(r"\| ([^|]+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \|", line):
            label = row[1].strip()
            assert label not in totals
            totals[label] = tuple(map(int, row.groups()[1:]))
    assert actual == expected
    assert len(actual) == 120
    assert totals == {
        label: (
            *[counts[label, state] for state in states],
            sum(counts[label, state] for state in states),
        )
        for label in labels.values()
    }


def _hand_values(case):
    p = [Fraction(str(value)) * case["direction"] for value in case["points"]]
    clause = case["clause"]
    if clause == "M01.wave2":
        return p[2], p[0]
    if clause == "M01.wave3":
        return p[3], p[1]
    if clause == "M01.wave4":
        return p[4], p[2]
    if clause == "M01.cash_overlap":
        return p[4], p[1]
    if clause == "M02.cap":
        return p[5], p[4] * p[3] / p[2]
    if clause == "C02.b_floor":
        minimum = Fraction(str(case["low"][1])) if "low" in case else p[2]
        return minimum, p[0]
    if clause == "C03.b_floor":
        return abs(p[1] - p[2]) / abs(p[1] - p[0]), Fraction(9, 10)
    if clause == "C08.leg_e":
        return p[5], p[3]
    leg = ("b_ratio", "c_ratio", "d_ratio").index(clause.rsplit(".", 1)[1]) + 2
    return abs(p[leg] - p[leg - 1]) / abs(p[leg - 1] - p[leg - 2]), Fraction(3, 2)


def test_frozen_boundary_examples_have_independent_exact_expectations():
    catalog = load_theory_catalog(PROTOCOLS / "elliott-wave-clauses-v1.yaml")
    cases = json.loads((PROTOCOLS / "elliott-wave-boundaries-v1.json").read_text())["cases"]
    assert len({case["case"] for case in cases}) == len(cases)
    operations = {">": gt, ">=": ge, "<=": le}
    for case in cases:
        group, assertion = case["clause"].split(".")
        assert catalog.groups[group].assertions[assertion].strength == "hard"
        observed, boundary = _hand_values(case)
        assert (observed, boundary) == (Fraction(case["observed"]), Fraction(case["boundary"]))
        assert operations[case["comparator"]](observed, boundary) == (case["expected"] == "PASS")


def test_history_seal_preserves_gaps_and_preselects_only_present_holdout_slots():
    protocol = load_theory_grid(PROTOCOLS / "elliott-wave-history-v1.yaml")
    sealed = json.loads((PROTOCOLS / "elliott-wave-history-grid-v1.json").read_text())
    assert sealed.pop("grid_digest") == digest(sealed)
    assert sealed["protocol_digest"] == digest(protocol.model_dump(mode="json"))
    assert sealed["mode"] == "FROZEN_DATA_REPLAY"
    slots = {slot["key"]: slot for slot in sealed["slots"]}
    assert len(slots) == len(sealed["slots"]) == sum(row["slots"] for row in sealed["coverage"])
    for sample, selection in sealed["selection"].items():
        assert len(selection["performance"]) == protocol.performance.min_cases
        assert len(selection["blind"]) == protocol.blind_cases_per_sample
        for key in selection["performance"] + selection["blind"]:
            assert slots[key]["split"] == "holdout"
            assert slots[key]["sample"] == sample
            assert slots[key]["status"] == "PRESENT"
    missing = [
        row["slots"]
        for row in sealed["coverage"]
        if row["cell"] == ["us_intraday", "15m", "holdout", "GAPPED"]
    ]
    assert missing == [19]


def test_intraday_grid_uses_calendar_for_missing_tail_and_exact_open_bar(monkeypatch):
    bundle = demo_bundle("SPX", timeframe="15m")
    first_day = bundle.bars[0].session_date
    start = datetime(2024, 1, 2, 14, 30, tzinfo=UTC)
    end = start + timedelta(minutes=90)
    assert bundle.bars[0].start_at == start
    # The morning signal and a later bar become available at the same instant.
    # The closing slot is still missing even though only the first three bars were archived.
    cutoff = bundle.bars[2].end_at
    bars = (
        bundle.bars[0],
        bundle.bars[1].model_copy(update={"available_at": cutoff}),
        bundle.bars[2],
    )
    bundle = bundle.model_copy(
        update={
            "bars": bars,
            "raw_bars": bars,
            "expected_bar_starts": tuple(b.start_at for b in bars),
            "sessions": (first_day,),
            "as_of": cutoff,
        }
    )
    monkeypatch.setattr(
        theory_grid,
        "load_calendar",
        lambda *_: TradingCalendar((Session(first_day, start, end),), "fixture"),
    )
    windows = TheoryWindows(
        development=(first_day, first_day),
        calibration=(date(2024, 1, 3), date(2024, 1, 3)),
        holdout=(date(2024, 1, 4), date(2024, 1, 4)),
    )
    sample = TheorySample(
        key="fixture",
        symbol="SPX",
        timeframe="15m",
        feed="synthetic",
        adjustment="synthetic_no_actions",
        root=Path(),
        snapshot_id="a" * 64,
    )
    opened, tail = theory_grid._minute_slots(sample, bundle, windows, lookback=4)
    assert opened.cutoff == cutoff
    assert opened.signal_bar_id == bars[1].bar_id
    assert opened.end == bars[1].end_at < cutoff
    assert opened.available_bars == 2
    assert tail.status == "MISSING"
    assert tail.end == end - timedelta(minutes=15)
