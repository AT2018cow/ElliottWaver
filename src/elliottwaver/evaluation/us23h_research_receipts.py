"""Read research artifacts without turning their reported results into approvals."""

import json
import re
from collections import Counter
from datetime import datetime
from hashlib import file_digest
from pathlib import Path

from elliottwaver.errors import InputError
from elliottwaver.evaluation.theory_grid import TheorySessionScope
from elliottwaver.evaluation.us23h_acceptance import US23HForwardSeal
from elliottwaver.util import digest

_SHADOW_FILES = frozenset({"issuance_grid.json", "plans.json", "books.json", "summary.json"})
_RECOGNITION_FILES = frozenset({"cases.json", "labels.json"})
_SHADOW_RESULTS = frozenset(
    {
        "INDEX_ONLY",
        "INSUFFICIENT_EVIDENCE",
        "HISTORICAL_THRESHOLDS_MET",
        "FORWARD_SHADOW_THRESHOLDS_MET",
    }
)


def _hash(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _instant(value) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError("expected a timezone-aware study timestamp")
    return timestamp


def _read(directory: Path, names: frozenset[str]) -> dict:
    manifest = json.loads((directory / "manifest.json").read_bytes())
    files = manifest["files"]
    if set(files) != names:
        raise ValueError("unexpected research artifact set")
    for name, fingerprint in files.items():
        with (directory / name).open("rb") as file:
            if file_digest(file, "sha256").hexdigest() != fingerprint:
                raise ValueError(f"research artifact digest differs for {name}")
    return manifest


def _registered(seal: US23HForwardSeal | None, identity: str | None) -> bool:
    return (
        identity is not None
        and seal is not None
        and seal.account_binding is not None
        and identity in seal.plan.research_seal_ids
    )


def shadow_receipt(
    directory: Path, execution_seal: Path | None, seal: US23HForwardSeal | None, at: datetime
) -> dict:
    from elliottwaver.evaluation.index_research import _fingerprint

    try:
        manifest = _read(directory, _SHADOW_FILES)
        identity = {key: value for key, value in manifest.items() if key != "files"}
        summary = json.loads((directory / "summary.json").read_bytes())
        grid = json.loads((directory / "issuance_grid.json").read_bytes())
        mode, outcome = summary["mode"], summary["status"]
        current_source = manifest["environment"] == _fingerprint()
        if (
            summary["execution_version"] != "2.0"
            or summary["tool_profile"] != "nyse-arca-23h-v1"
            or summary["experiment_id"] != digest(identity)
            or summary["scored_split"] != manifest["scored_split"]
            or summary["issuance_counts"] != dict(Counter(row["status"] for row in grid))
            or _instant(manifest["data_cutoff"]) > at
            or outcome not in _SHADOW_RESULTS
            or mode not in {"FROZEN_DATA_REPLAY", "SEALED_FORWARD"}
        ):
            raise ValueError("shadow result does not match its execution manifest")
        seal_id = manifest["seal_id"]
        audit = summary.get("tool_receipt_audit")
        if mode == "SEALED_FORWARD":
            if execution_seal is None:
                raise ValueError("forward shadow requires its original execution seal")
            research = json.loads(execution_seal.read_bytes())
            registered_at = _instant(research["sealed_at"])
            if (
                not _hash(seal_id)
                or research.pop("seal_id") != seal_id
                or digest(research) != seal_id
                or research["protocol_hash"] != manifest["protocol_hash"]
                or research["environment"] != manifest["environment"]
                or not registered_at <= _instant(manifest["data_cutoff"])
            ):
                raise ValueError("shadow output and execution seal have different identities")
            if outcome == "HISTORICAL_THRESHOLDS_MET":
                raise ValueError("historical result is not a sealed forward outcome")
            if outcome == "FORWARD_SHADOW_THRESHOLDS_MET" and (
                not audit
                or summary["tool_evidence"] != "VERIFIED_RAW_BOOK"
                or not _hash(manifest.get("tool_book_receipts_sha256"))
                or not manifest["tool_price_snapshots"]
                or audit["verified_book_points"] < 1
                or audit["verified_price_bars"] < 1
                or summary["splits"]["HOLDOUT"]["reasons"]
            ):
                raise ValueError("forward thresholds require reconciled book and price evidence")
            capture_started = manifest.get("tool_capture_started_at")
            is_prospective = (
                current_source
                and _registered(seal, seal_id)
                and registered_at <= seal.sealed_at
                and capture_started is not None
                and seal.sealed_at <= _instant(capture_started) <= _instant(manifest["data_cutoff"])
                and _instant(manifest["data_cutoff"]) > seal.sealed_at
                and all(_instant(readable) > seal.sealed_at for _, readable in manifest["reports"])
            )
            study_scope = "REGISTERED_FORWARD_RESULT" if is_prospective else "OTHER_FORWARD_RESULT"
        else:
            if seal_id is not None or execution_seal or outcome == "FORWARD_SHADOW_THRESHOLDS_MET":
                raise ValueError("frozen shadow results must not be presented as sealed forward")
            study_scope = "FROZEN_RESEARCH_RESULT"
        return {
            "artifact": "VERIFIED_MANIFEST",
            "scope": study_scope,
            "experiment_id": summary["experiment_id"],
            "execution_seal_id": seal_id,
            "package_and_dependencies_match": current_source,
            "signal_symbol": summary["index"],
            "tool_symbol": summary["tool"],
            "signal_profile": summary["signal_profile"],
            "tool_profile": summary["tool_profile"],
            "sample_split": summary["scored_split"],
            "reported_result": outcome,
            "issuance_counts": summary["issuance_counts"],
            "tool_evidence": summary["tool_evidence"],
            "receipt_audit": audit,
            "holdout_reasons": summary["splits"].get("HOLDOUT", {}).get("reasons", []),
            "operational_approval": "NOT_GRANTED",
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise InputError(f"US23H_SHADOW_RESULT_INVALID: {exc}") from exc


def recognition_receipt(directory: Path, seal: US23HForwardSeal | None) -> dict:
    try:
        manifest = _read(directory, _RECOGNITION_FILES)
        fingerprint = manifest.pop("dataset_digest")
        if (
            manifest["schema_version"] != "scoped-recognition-v1"
            or manifest["state"] != "LABELS_RECORDED_NOT_SCORED"
            or digest(manifest) != fingerprint
        ):
            raise ValueError("unrecognized independent-label artifact")
        cases = json.loads((directory / "cases.json").read_bytes())["cases"]
        ratings = json.loads((directory / "labels.json").read_bytes())["labels"]
        counts = Counter()
        partitions = {}
        case_index = {}
        for row in cases:
            scope = TheorySessionScope.model_validate(row["session_scope"])
            cid, split = row["case_id"], row["split"]
            if (
                not _hash(cid)
                or cid in case_index
                or not _hash(row["partition_key"])
                or split not in {"train", "calibration", "test"}
                or partitions.setdefault(row["partition_key"], split) != split
            ):
                raise ValueError("duplicate case or overlapping recognition splits")
            case_index[cid] = split
            counts[
                (scope.profile, row["symbol"], row["timeframe"], row["signal_phase"], split)
            ] += 1
        recorded = set()
        for rating in ratings:
            cid, annotator = rating["case_id"], rating["annotator_id"]
            if (
                cid not in case_index
                or rating["split"] != case_index[cid]
                or not isinstance(annotator, str)
                or not annotator.strip()
                or (cid, annotator) in recorded
            ):
                raise ValueError("unmatched or duplicate recognition rating")
            recorded.add((cid, annotator))
        packet_submissions = set()
        registered_holdout = set()
        for receipt in manifest["receipts"]:
            packet = receipt["packet_id"], receipt["submission_digest"]
            identity = receipt["candidate_seal_digest"]
            is_holdout = receipt["scope"] == "FROZEN_HOLDOUT"
            if (
                not all(
                    _hash(value)
                    for value in (*packet, receipt["receipt_digest"], receipt["grid_digest"])
                )
                or (identity is not None and not _hash(identity))
                or receipt["scope"] not in {"DEVELOPMENT_ONLY", "DAY_USE_REVIEW", "FROZEN_HOLDOUT"}
                or is_holdout != (identity is not None)
                or packet in packet_submissions
            ):
                raise ValueError("invalid or duplicate independent review receipt")
            packet_submissions.add(packet)
            if _registered(seal, identity):
                registered_holdout.add(identity)
        if (
            not cases
            or not recorded
            or not packet_submissions
            or manifest["case_count"] != len(case_index)
            or manifest["rating_count"] != len(recorded)
            or set(case_index) != {cid for cid, _ in recorded}
        ):
            raise ValueError("recognition case or rating denominator differs")
        return {
            "artifact": "VERIFIED_MANIFEST",
            "dataset_digest": fingerprint,
            "state": "LABELS_RECORDED_NOT_SCORED",
            "cases": len(case_index),
            "ratings": len(recorded),
            "packet_submissions": len(packet_submissions),
            "paired_cases": sum(
                value > 1 for value in Counter(cid for cid, _ in recorded).values()
            ),
            "registered_candidate_seal_ids": sorted(registered_holdout),
            "coverage": [
                {
                    "profile": profile,
                    "symbol": symbol,
                    "timeframe": frame,
                    "phase": phase,
                    "split": split,
                    "cases": n,
                }
                for (profile, symbol, frame, phase, split), n in sorted(counts.items())
            ],
            "operational_approval": "NOT_GRANTED",
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise InputError(f"US23H_RECOGNITION_RESULT_INVALID: {exc}") from exc
