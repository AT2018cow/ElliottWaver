"""One frozen candidate identity for independent review and historical replay."""

import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from elliottwaver.config import Settings
from elliottwaver.schemas.market import Contract
from elliottwaver.util import digest, package_source_digest

THEORY_CANDIDATE_SEAL_VERSION = "theory-candidate-seal-v1"
_HASH = r"^[a-f0-9]{64}$"


class TheoryCandidateSeal(Contract):
    version: Literal[THEORY_CANDIDATE_SEAL_VERSION]
    grid_digest: str = Field(pattern=_HASH)
    candidate_source_hash: str = Field(pattern=_HASH)
    candidate_config_hash: str = Field(pattern=_HASH)
    candidate_report_policy_hash: str = Field(pattern=_HASH)
    seal_digest: str = Field(pattern=_HASH)

    @model_validator(mode="after")
    def matches_payload(self):
        if digest(self.model_dump(mode="json", exclude={"seal_digest"})) != self.seal_digest:
            raise ValueError("candidate seal payload differs from its digest")
        return self


def report_policy_hash(settings: Settings) -> str:
    # The replay measures rendered candidates as well as decision policy.
    return digest(
        [
            "theory-report-policy-v3",
            settings.analysis.top_k,
            settings.index_guidance.model_dump(mode="json"),
            settings.index_guidance_policy_hash,
        ]
    )


def make_candidate_seal(grid_digest: str, settings: Settings) -> TheoryCandidateSeal:
    if settings.analysis.engine_profile != "classical_v1":
        raise ValueError("the candidate config must explicitly select classical_v1")
    content = {
        "version": THEORY_CANDIDATE_SEAL_VERSION,
        "grid_digest": grid_digest,
        "candidate_source_hash": package_source_digest(),
        "candidate_config_hash": settings.computation_hash,
        "candidate_report_policy_hash": report_policy_hash(settings),
    }
    return TheoryCandidateSeal.model_validate({**content, "seal_digest": digest(content)})


def read_candidate_seal(path: Path, expected: TheoryCandidateSeal) -> TheoryCandidateSeal:
    stored = TheoryCandidateSeal.model_validate(json.loads(path.read_text(encoding="utf-8")))
    if stored != expected:
        raise ValueError(
            "candidate source, configuration, report policy or grid differs from the seal"
        )
    return stored
