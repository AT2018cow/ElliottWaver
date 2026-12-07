"""Prepare price-only review packets for day-use signoff or frozen holdout research."""

import argparse
from pathlib import Path

from elliottwaver.config import load_settings
from elliottwaver.evaluation.theory_blind import (
    export_review_packet,
    import_scoped_reviews,
    select_review_slots,
    validate_review_submission,
)
from elliottwaver.evaluation.theory_grid import load_theory_grid, read_sealed_grid
from elliottwaver.evaluation.theory_seal import make_candidate_seal, read_candidate_seal
from elliottwaver.util import atomic_write, canonical_json


def candidate_seal(grid: dict, config: Path) -> dict:
    return make_candidate_seal(grid["grid_digest"], load_settings(config)).model_dump(mode="json")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seal = commands.add_parser(
        "seal", help="freeze candidate source and configuration before review"
    )
    export = commands.add_parser(
        "export", help="write private provenance and a separate reviewer folder"
    )
    labels = commands.add_parser(
        "check-labels", help="verify the submitted labels without scoring counts"
    )
    importer = commands.add_parser("import", help="merge verified scoped cases and ratings")
    importer.add_argument("--review", nargs=2, type=Path, action="append", required=True)
    importer.add_argument("--out", type=Path, required=True)
    for cmd in (seal, export):
        for name in ("protocol", "grid", "out"):
            cmd.add_argument(f"--{name}", type=Path, required=True)
    seal.add_argument("--candidate-config", type=Path, required=True)
    export.add_argument("--candidate-config", type=Path)
    scope = export.add_mutually_exclusive_group(required=True)
    scope.add_argument("--development-slot", action="append")
    scope.add_argument(
        "--day-use-slot", action="append", help="export only this registered non-holdout slot"
    )
    scope.add_argument("--seal", type=Path)
    labels.add_argument("--packet", type=Path, required=True)
    labels.add_argument("--labels", type=Path, required=True)
    labels.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "import":
            result = import_scoped_reviews(args.review, args.out)
        elif args.command == "check-labels":
            result = validate_review_submission(args.packet, args.labels)
            if args.out is not None:
                if args.out.exists() or args.out.resolve().is_relative_to(
                    (args.packet / "review").resolve()
                ):
                    raise ValueError("use a fresh private output path outside the reviewer folder")
                atomic_write(args.out, canonical_json(result) + "\n")
        else:
            protocol = load_theory_grid(args.protocol)
            grid = read_sealed_grid(args.grid, protocol)
            if args.command == "seal":
                select_review_slots(protocol, grid)
                if args.out.exists():
                    raise ValueError("do not overwrite a candidate seal")
                result = candidate_seal(grid, args.candidate_config)
                atomic_write(args.out, canonical_json(result) + "\n")
            else:
                expected = None
                if args.seal is not None:
                    if args.candidate_config is None:
                        raise ValueError(
                            "holdout requires --candidate-config to verify the sealed policy"
                        )
                    expected = read_candidate_seal(
                        args.seal,
                        make_candidate_seal(
                            grid["grid_digest"], load_settings(args.candidate_config)
                        ),
                    ).model_dump(mode="json")
                elif args.candidate_config is not None:
                    raise ValueError("only holdout export uses a candidate configuration")
                receipt = export_review_packet(
                    protocol,
                    grid,
                    Path.cwd(),
                    args.out,
                    development=tuple(args.development_slot or ()),
                    day_use=tuple(args.day_use_slot or ()),
                    candidate_seal=expected,
                )
                result = {
                    "packet_id": receipt["packet_id"],
                    "scope": receipt["scope"],
                    "case_count": len(receipt["cases"]),
                }
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(canonical_json(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
