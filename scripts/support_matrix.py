"""Write the asset/timeframe/event support matrix."""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from elliottwaver.evaluation.us23h_support import US23H_TESTS
from elliottwaver.settlement import SUPPORT_TESTS, SupportTestReceipt, support_matrix
from elliottwaver.util import atomic_write, package_source_digest, support_test_inputs_digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-summary", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--test-receipts", type=Path)
    parser.add_argument("--run-tests", action="store_true")
    parser.add_argument("--include-us23h-tests", action="store_true")
    parser.add_argument("--us23h-seal", type=Path)
    parser.add_argument("--us23h-audit", type=Path)
    parser.add_argument("--us23h-offline-ledger", type=Path)
    parser.add_argument("--us23h-test-root", type=Path)
    parser.add_argument("--us23h-wheel", type=Path)
    parser.add_argument("--us23h-install-receipt", type=Path)
    parser.add_argument("--us23h-shadow-result", type=Path)
    parser.add_argument("--us23h-shadow-seal", type=Path)
    parser.add_argument("--us23h-recognition-result", type=Path)
    args = parser.parse_args()
    exit_code = 0
    if args.run_tests:
        if args.test_receipts is None:
            parser.error("--run-tests requires --test-receipts")
        root = Path(__file__).resolve().parents[1]
        source = package_source_digest()
        inputs = support_test_inputs_digest(root)
        if inputs is None:
            parser.error("test and configuration sources are required")
        environment = {
            name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")
        }
        ordered = (
            SUPPORT_TESTS
            if not args.include_us23h_tests
            else tuple(dict.fromkeys((*SUPPORT_TESTS, *US23H_TESTS)))
        )
        for name in ordered:
            command = (sys.executable, "-m", "pytest", name, "-q")
            started = datetime.now(UTC)
            result = subprocess.run(
                command, stdout=sys.stderr, check=False, cwd=root, env=environment
            )
            if package_source_digest() != source or support_test_inputs_digest(root) != inputs:
                raise RuntimeError("Package source changed during support matrix tests")
            receipt = SupportTestReceipt(
                source_sha256=source,
                test_inputs_sha256=inputs,
                command=command,
                started_at=started,
                completed_at=datetime.now(UTC),
                exit_code=result.returncode,
            )
            atomic_write(
                args.test_receipts / (Path(name).stem + ".json"),
                receipt.model_dump_json() + "\n",
            )
            if result.returncode:
                exit_code = 1
    summary = json.loads(args.model_summary.read_text()) if args.model_summary else None
    matrix = support_matrix(
        summary,
        test_receipts=args.test_receipts,
        us23h_seal=args.us23h_seal,
        us23h_audit=args.us23h_audit,
        us23h_offline_ledger=args.us23h_offline_ledger,
        us23h_test_root=args.us23h_test_root,
        us23h_wheel=args.us23h_wheel,
        us23h_install_receipt=args.us23h_install_receipt,
        us23h_shadow_result=args.us23h_shadow_result,
        us23h_shadow_seal=args.us23h_shadow_seal,
        us23h_recognition_result=args.us23h_recognition_result,
    )
    if args.output:
        args.output.write_text(json.dumps(matrix, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(matrix, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
