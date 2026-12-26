"""Historical only: freeze the H4 predictions, then settle the entire registered sample."""

import argparse
import json
from pathlib import Path

from scripts._wave_freeze import freeze
from scripts.verify_wave_decision_evidence import verify_baseline_files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("freeze", "score", "show", "check"))
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--symbol")
    parser.add_argument("--month")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--horizon", choices=(5, 20), type=int)
    parser.add_argument("--split", choices=("development", "validation", "evaluation"))
    parser.add_argument("--resume", action="store_true")
    from scripts._wave_metrics import LABELS

    parser.add_argument("--event", choices=sorted(LABELS), help="show 只展开所选的事件明细")
    args = parser.parse_args()
    if args.action != "show" and (args.event or args.horizon):
        parser.error("--event and --horizon require show")
    if args.action != "freeze" and (args.month or args.limit):
        parser.error("--month and --limit require freeze")
    if args.action not in {"show", "freeze"} and args.symbol:
        parser.error("--symbol requires show or freeze")
    args.run = args.run.resolve()
    verify_baseline_files(args.run)
    seal = json.loads((args.run / "manifest.json").read_bytes())
    if args.action == "freeze":
        return freeze(args, seal)
    from scripts._wave_score import evaluate

    evaluate(args, seal)


if __name__ == "__main__":
    main()
