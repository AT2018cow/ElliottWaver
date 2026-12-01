"""Merge per-sample offline evaluation outputs into one result."""

import argparse
import json
from pathlib import Path

from elliottwaver.evaluation.decisions import merge_evaluations


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--input", type=Path, action="append", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--frozen-diagnostic", action="store_true")
    args = parser.parse_args()
    summary = merge_evaluations(
        args.protocol, args.input, args.output_dir, frozen_diagnostic=args.frozen_diagnostic
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
