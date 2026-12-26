from copy import deepcopy
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from scripts._wave_oracle import calendar_oracle, first_hits
from scripts.verify_wave_decision_evidence import freeze_file, month_grid


def test_wave_grid_has_fixed_unselected_days_and_both_horizons():
    policy = dict(
        start="2025-11",
        months=12,
        sessions_per_month=5,
        split_starts=dict(development="2025-11", validation="2026-04", evaluation="2026-06"),
        horizons=[5, 20],
    )
    start = date(2025, 11, 1)
    days = [start + timedelta(days=i) for i in range(365)]
    # Synthetic holidays include a missing first weekday.
    days = [d for d in days if d.weekday() < 5 and d != date(2025, 11, 3)]
    grid = list(month_grid(days, policy))
    assert grid[0] == (date(2025, 11, 4), "development")
    assert grid[-1] == (date(2026, 10, 7), "evaluation")
    raw = dict(H2=[], H4=[], policy={"H4": policy})
    for symbol in ["000688.SH", "000001.SH", "SPX", "NDX"]:
        day = date(2025, 9, 8) if symbol in ("000001.SH", "NDX") else date(2025, 8, 18)
        raw["H2"].extend(dict(symbol=symbol, day=str(day + timedelta(days=i))) for i in range(5))
        raw["H4"].extend(dict(symbol=symbol, day=str(d), split=split) for d, split in grid)
    calendar_oracle(raw)
    for name in ("H2", "H4"):
        damaged = deepcopy(raw)
        damaged[name][-1] = damaged[name][-2]
        with pytest.raises(ValueError):
            calendar_oracle(damaged)
    policy["horizons"] = [20]
    with pytest.raises(ValueError):
        calendar_oracle(raw)
    with pytest.raises(ValueError):
        list(month_grid(days[:4], policy))


@pytest.mark.parametrize(
    "first,second,hits",
    [
        ((1173.767, 1535.640), (1173.767, 1535.640), None),
        ((1173.767, 1535.641), (1173.766, 1535.640), ["exit"]),
        ((1173.766, 1535.640), (1173.767, 1535.641), ["advance"]),
        ((1173.766, 1535.641), (1173.767, 1535.640), ["advance", "exit"]),
    ],
)
def test_wave_raw_oracle_honors_equalities_and_all_same_bar_hits(first, second, hits):
    rows = [
        SimpleNamespace(session_date=date(2026, 11, day), bar_id=str(day), low=lo, high=hi)
        for day, (lo, hi) in enumerate([first, second], start=26)
    ]
    levels = dict(advance=("LOW", "<", 1173.767), exit=("HIGH", ">=", 1535.641))
    result = first_hits(rows, levels)
    assert result == (None if hits is None else ("2026-11-26", "26", hits))


def test_wave_seal_rejects_replaced_input_and_operator(tmp_path):
    path = tmp_path / "sealed.json"
    item = {"snapshot": "first", "op": "<"}
    freeze_file(path, item)
    freeze_file(path, item)
    for edit in ({"snapshot": "second"}, {"op": "<="}):
        with pytest.raises(ValueError, match="Changed seal"):
            freeze_file(path, item | edit)


def test_wave_inventory_reopens_files_for_resume(tmp_path):
    from scripts.verify_wave_decision_evidence import baseline_inventory, verify_baseline_files

    for name in ("manifest.json", "inputs.json", "replay.yaml", "baseline/check.json"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("{}")
    (tmp_path / "cache/snapshots").mkdir(parents=True)
    freeze_file(tmp_path / "baseline-seal.json", dict(files=baseline_inventory(tmp_path)))
    verify_baseline_files(tmp_path)
    row = tmp_path / "baseline/check.json"
    row.write_text("[]")
    with pytest.raises(ValueError, match="file change"):
        verify_baseline_files(tmp_path)
    row.unlink()
    with pytest.raises(ValueError, match="file change"):
        verify_baseline_files(tmp_path)
