"""Verify the historical inputs and reproduce the pre-implementation theory grid."""

import argparse
import json
from pathlib import Path

from elliottwaver.evaluation.theory_grid import freeze_theory_grid, load_theory_grid
from elliottwaver.util import atomic_write, canonical_json


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="Compare the existing seal")
    args = parser.parse_args()
    result = freeze_theory_grid(load_theory_grid(args.protocol), Path.cwd())
    if args.check:
        if canonical_json(result) != canonical_json(json.loads(args.output.read_text())):
            parser.error("The frozen wave-theory grid differs")
    else:
        # One record per line lets individual slots be reviewed in diffs.
        slots = result.pop("slots")
        header = json.dumps(result, ensure_ascii=False, indent=2)
        rows = ",\n".join("    " + canonical_json(slot) for slot in slots)
        atomic_write(args.output, f'{header[:-2]},\n  "slots": [\n{rows}\n  ]\n}}\n')
    print(f"{result['grid_digest']} {sum(row['slots'] for row in result['coverage'])} slots")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
