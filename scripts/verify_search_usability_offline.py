"""Run and checkpoint the entire offline pytest set against one exact source tree."""

import argparse
import fcntl
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import mkdtemp

import pytest

from elliottwaver.util import (
    atomic_write,
    canonical_json,
    package_source_digest,
    support_test_inputs_digest,
)

ROOT = Path(__file__).resolve().parents[1]
MARKERS = "not network"


def _identity() -> dict:
    test_inputs = support_test_inputs_digest(ROOT)
    if test_inputs is None:
        raise ValueError("can't fingerprint the offline test inputs")
    return {
        "schema_version": "1.1",
        "package_sha256": package_source_digest(),
        "test_inputs_sha256": test_inputs,
        "markers": MARKERS,
        "pytest_version": pytest.__version__,
    }


def _outcomes(directory: Path, plan: dict) -> dict[str, str]:
    records = {}
    full = set(plan["nodes"])
    for attempt in sorted(directory.glob("attempt-*")):
        events = attempt / "events.jsonl"
        if not events.is_file():
            continue
        planned = json.loads((attempt / "batch.json").read_text())
        if not set(planned) <= full:
            raise ValueError("offline batch contains a node outside the registered suite")
        seen = set()
        for line in events.read_text().splitlines(keepends=True):
            if not line.endswith("\n"):
                break  # An interrupted write can't authorize skipping a node.
            node, state = json.loads(line)
            if node not in planned or node in seen or state not in {"PASSED", "NOT_PASSED"}:
                raise ValueError("invalid offline test result checkpoint")
            latest = records.get(node)
            if latest == "PASSED":
                raise ValueError("an already passed case was re-run in the same ledger")
            records[node] = state
            seen.add(node)
    return records


def _run_offline(plugin: "_Ledger") -> int:
    autoload = "PYTEST_DISABLE_PLUGIN_AUTOLOAD"
    previous = os.environ.get(autoload)
    os.environ[autoload] = "1"
    try:
        return pytest.main(
            [
                "-c",
                str(ROOT / "pyproject.toml"),
                "-o",
                "addopts=",
                "-p",
                "hypothesispytest",
                "tests",
                "-m",
                MARKERS,
                "-q",
                "--basetemp",
                str(Path(mkdtemp(prefix="su-pytest-")) / "tests"),
            ],
            plugins=[plugin],
        )
    finally:
        if previous is None:
            os.environ.pop(autoload, None)
        else:
            os.environ[autoload] = previous


class _Ledger:
    def __init__(self, root, attempt, identity, limit, retry_failed):
        self.root, self.attempt, self.identity = root, attempt, identity
        self.limit, self.retry_failed = limit, retry_failed
        self.phases = {}
        self.known = None

    def pytest_collection_finish(self, session):
        nodes = [item.nodeid for item in session.items]
        if not nodes or len(nodes) != len(set(nodes)):
            raise pytest.UsageError("failed to collect a unique offline test set")
        path = self.root / "suite.json"
        self.known = {**self.identity, "nodes": nodes}
        if not path.exists():
            atomic_write(path, canonical_json(self.known))
        if json.loads(path.read_text()) != self.known:
            raise pytest.UsageError(
                "offline suite identity changed; use a fresh evidence directory"
            )
        previous = _outcomes(self.root, self.known)
        if "NOT_PASSED" in previous.values() and not self.retry_failed:
            raise pytest.UsageError("offline tests did not pass; inspect the recorded attempt")
        remaining = [item for item in session.items if previous.get(item.nodeid) != "PASSED"]
        selected = remaining[: self.limit]
        session.items[:] = selected
        atomic_write(self.attempt / "batch.json", canonical_json([i.nodeid for i in selected]))

    def pytest_runtest_logreport(self, report):
        phases = self.phases.setdefault(report.nodeid, {})
        phases[report.when] = report.passed and not hasattr(report, "wasxfail")
        if report.when != "teardown":
            return
        passed = set(phases) == {"setup", "call", "teardown"} and all(phases.values())
        with (self.attempt / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(
                canonical_json((report.nodeid, "PASSED" if passed else "NOT_PASSED")) + "\n"
            )
        self.phases.pop(report.nodeid)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--batch-size", default=240, type=int)
    parser.add_argument("--retry-not-passed", action="store_true")
    args = parser.parse_args()
    if args.batch_size < 1 or Path.cwd() != ROOT:
        parser.error("choose a positive batch size and run from the repository root")
    inherited = [
        name for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS") if os.getenv(name, "").strip()
    ]
    if inherited:
        parser.error(f"unset {', '.join(inherited)} before registering the full offline suite")
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with (output / "suite.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity = _identity()
        attempt = output / f"attempt-{len(tuple(output.glob('attempt-*'))) + 1:04d}"
        attempt.mkdir()
        plugin = _Ledger(output, attempt, identity, args.batch_size, args.retry_not_passed)
        code = _run_offline(plugin)
        if plugin.known is None or _identity() != identity:
            raise ValueError("offline tests did not use a stable registered source tree")
        results = _outcomes(output, plugin.known)
        passed = sum(state == "PASSED" for state in results.values())
        total = len(plugin.known["nodes"])
        complete = passed == total and code in {
            pytest.ExitCode.OK,
            pytest.ExitCode.NO_TESTS_COLLECTED,
        }
        summary = {
            **identity,
            "total": total,
            "passed": passed,
            "complete": complete,
            "updated_at": datetime.now(UTC),
        }
        atomic_write(output / "summary.json", canonical_json(summary))
        print(f"OFFLINE {passed}/{total} · {'COMPLETE' if complete else 'IN_PROGRESS'}")
        return 0 if complete else int(code)


if __name__ == "__main__":
    raise SystemExit(main())
