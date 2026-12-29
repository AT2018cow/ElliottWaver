"""Predeclare the physical grid independently of timings and candidate output."""

import json
from datetime import datetime
from pathlib import Path

DAILY = {"000688.SH": 1213, "SPX": 500}
MINUTES = {"cn-intraday": (1135, 0), "us-intraday": (649, 0), "ndx-known-gap": (1261, 6)}
BATCHES = ("d0a0aa3f", "ea1a0c1f", "6f9576d0", "a5e440e1")
REPEATS = ("AB", "BA", "AB")
# Around a full hourly close, the exchange close, and first two slots next day.
PREFIXES = {"cn-intraday": list(range(1128, 1139)), "us-intraday": list(range(645, 653))}
S1 = {
    "cn-daily": "000688.SH",
    "us-daily": "SPX",
    "cn-intraday": "cn-intraday",
    "us-intraday": "us-intraday",
    "gap": "ndx-known-gap",
}
SUITES = {
    "S2": ["wave_retention", "classical_intraday_history", "history"],
    "S3": ["automatic_recap", "intraday_proof_memo", "intraday"],
    "S4": [
        "multi_index_run",
        "multi_index_contract",
        "multi_index_cli",
        "multi_index_changes",
        "multi_index_report",
        "multi_index_comparison",
    ],
    "S6": [
        "wave_decision_registration",
        "current_wave",
        "current_wave_path",
        "wave_disagreement",
        "p2_wave_repairs",
        "wave_timing",
        "root_retention",
    ],
    "S7": ["wave_publication"],
}


def read(path):
    return json.loads(path.read_bytes())


def source_grid(inputs: Path):
    """No import of ElliottWaver or its calendar/availability calculations."""
    import pyarrow.parquet as pq

    data = read(inputs / "inputs.json")
    out = {}
    for name, k in S1.items():
        meta = (data["M2"] | data["M3"])[k]
        path = inputs / "cache/snapshots" / meta["snapshot"]
        raw = pq.read_table(
            path / "raw_bars.parquet",
            columns=["end_at", "start_at", "available_at", "session_date"],
            use_threads=False,
        ).to_pylist()
        if k in DAILY:
            cutoff = datetime.fromisoformat(read(path / "metadata.json")["as_of"])
            visible = [b for b in raw if max(b["end_at"], b["available_at"]) <= cutoff]
            if len(visible) != DAILY[k]:
                raise ValueError((k, len(visible)))
            out["S1-" + name] = dict(
                key=k,
                snapshot=meta["snapshot"],
                rows=len(visible),
                cutoff=cutoff.isoformat(),
                signal=visible[-1]["end_at"].isoformat(),
                background=None,
                gaps=0,
            )
            continue
        req = meta["case"]["request"]
        n, gaps = MINUTES[k]
        if raw[n - 1]["end_at"] != datetime.fromisoformat(req["bar_end_at"]):
            raise ValueError((k, "wrong physical slot"))
        for size in sorted({n, *PREFIXES.get(k, [])}):
            end = raw[size - 1]
            # CN 09:30/13:00 (UTC+8), US 09:30 EDT. Work only on these fixed days.
            hourly = [
                b
                for b in raw[:size]
                if (b["end_at"].hour, b["end_at"].minute)
                in (
                    {(2, 30), (3, 30), (6, 0), (7, 0)}
                    if k == "cn-intraday"
                    else {(14, 30), (15, 30), (16, 30), (17, 30), (18, 30), (19, 30), (20, 0)}
                    if k == "us-intraday"
                    else {(15, 30), (16, 30), (17, 30), (18, 30), (19, 30), (20, 30), (21, 0)}
                )
            ]
            params = dict(
                key=k,
                snapshot=meta["snapshot"],
                rows=size,
                cutoff=max(end["end_at"], end["available_at"]).isoformat(),
                signal=end["end_at"].isoformat(),
                background=hourly[-1]["end_at"].isoformat(),
                gaps=gaps,
            )
            if size == n:
                out["S1-" + name] = {
                    **params,
                    "cutoff": datetime.fromisoformat(req["as_of"]).isoformat(),
                    "signal_id": meta["case"]["signal_bar_id"],
                }
            if size in PREFIXES.get(k, ()):
                for arm in ("physical", "full", "advance"):
                    out[f"S3-{k}-{size}-{arm}"] = {**params, "arm": arm}
    return out


def registry(inputs):
    cases = source_grid(inputs)
    study = read(inputs / "manifest.json")
    for name in study["policy"]["H1"]:
        fixture = study["fixed"][name]
        meta = fixture["case"]
        prefix = fixture["prefix"]
        for limit in (6000, 8000):
            cases[f"S6-{name}-{limit}"] = dict(
                key=meta["request"]["symbol"],
                snapshot=meta["source"]["snapshot_id"],
                rows=prefix["bar_count"],
                cutoff=datetime.fromisoformat(meta["request"]["as_of"]).isoformat(),
                signal=datetime.fromisoformat(meta["request"]["bar_end_at"]).isoformat(),
                signal_id=meta["signal_bar_id"],
                background=None,
                gaps=len(prefix["gaps"]),
                limit=limit,
            )
    cases["S6-old"] = dict(legacy=True)
    for group, modules in SUITES.items():
        cases[group + "-fixtures"] = dict(modules=[f"tests/test_{name}.py" for name in modules])
    for symbol in ["000688.SH", "000698.SH"]:
        for variant in ["repeat", "receipt", "start", "top", "revision", "cutoff"]:
            cases[f"S2-{symbol}-{variant}"] = dict(
                simulate=BATCHES[-1], symbol=symbol, variant=variant
            )
    cases["S4-pair"] = dict(simulate=BATCHES[-1])
    cases["S7-faults"] = dict(
        faults=[
            "shared",
            "formats",
            "locked",
            "broken",
            "missing",
            "swapped",
            "full",
            "readonly",
            "interrupt",
            "partial",
            "concurrent",
            "holidays",
            "active",
        ]
    )
    for operation in ("parents", "legs", "directory"):
        cases[("S7-" if operation == "directory" else "S2-") + operation] = dict(
            operation=operation
        )
    for stamp in BATCHES:
        cases["S4-archive-" + stamp] = dict(batch=stamp)
    return {
        "cases": cases,
        "order": sorted(cases, key=lambda key: key[:2]),
        "daily": {
            "symbols": ["000688.SH", "000001.SH", "SPX", "NDX"],
            "days": 60,
            "horizons": [5, 20],
        },
        "repeats": list(REPEATS),
        "noise_repeats": 3,
        "timed": [
            "S1-cn-daily",
            "S1-us-daily",
            "S1-cn-intraday",
            "S1-us-intraday",
            "S2-parents",
            "S2-legs",
            "S2-000688.SH-repeat",
            "S2-000688.SH-receipt",
            "S2-000698.SH-receipt",
            "S4-pair",
            "S7-directory",
            "S3-cn-intraday-1133-advance",
            "S3-us-intraday-649-advance",
        ],
        "same_bar": ["S1-cn-intraday", "S1-us-intraday"],
        "business_clock": "FROZEN_DATA_REPLAY or explicitly simulated receipts",
        "primary_measure": "core_seconds",
        "secondary": [
            "cpu",
            "rss_kib",
            "startup_to_exit",
            "first_readable",
            "publication",
            "cleanup",
        ],
    }


def fixtures(source, dest, spec):
    """A selected test module is valid only with the complete node list and all phases."""
    import os
    from collections import defaultdict

    import pytest

    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    from verify_analysis_performance import save

    class Evidence:
        phases = defaultdict(dict)
        nodes = []

        def pytest_collection_finish(self, session):
            self.nodes = [item.nodeid for item in session.items]
            save(dest / "nodes.json", self.nodes)

        def pytest_runtest_logreport(self, report):
            self.phases[report.nodeid][report.when] = report.passed and not hasattr(
                report, "wasxfail"
            )

    capture = Evidence()
    code = pytest.main(
        [
            "-c",
            str(source / "pyproject.toml"),
            "-o",
            "addopts=",
            "-p",
            "hypothesispytest",
            "-p",
            "no:cacheprovider",
            "-m",
            "not network",
            "-q",
            *[str(source / name) for name in spec["modules"]],
        ],
        plugins=[capture],
    )
    save(dest / "phases.json", capture.phases)
    if (
        code
        or not capture.nodes
        or any(
            capture.phases[n] != {"setup": True, "call": True, "teardown": True}
            for n in capture.nodes
        )
    ):
        raise ValueError("fixture run incomplete")
    return capture.nodes
