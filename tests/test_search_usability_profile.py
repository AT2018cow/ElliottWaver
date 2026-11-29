from scripts import profile_search_usability as profile


def test_nested_phase_time_is_counted_once_in_exclusive_measurements(monkeypatch):
    ticks = iter((0.0, 1.0, 4.0, 6.0))
    monkeypatch.setattr(profile, "perf_counter", lambda: next(ticks))
    clock = profile.PhaseClock()
    preparation = clock.around(lambda: "unchanged result", "prepare")
    brief = clock.around(lambda: preparation(), "brief")
    assert brief() == "unchanged result" and clock.stack == []
    assert clock.stats == {
        "prepare": {"calls": 1, "inclusive_s": 3.0, "exclusive_s": 3.0},
        "brief": {"calls": 1, "inclusive_s": 6.0, "exclusive_s": 3.0},
    }
