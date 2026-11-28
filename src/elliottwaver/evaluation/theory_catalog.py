"""Typed, testable acceptance assertions kept separate from the production rules."""

from pathlib import Path
from typing import Literal, NamedTuple

import yaml
from pydantic import Field, model_validator
from yaml.nodes import MappingNode

from elliottwaver.schemas.market import Contract
from elliottwaver.util import digest

Strength = Literal["hard", "form", "guide", "qualitative", "engineering"]
Phase = Literal["any", "provisional", "complete", "proven", "issued"]


class TheoryAssertion(NamedTuple):
    strength: Strength
    phase: Phase
    predicate: str
    positive_case: str
    boundary_or_negative_case: str


class TheorySource(Contract):
    section: str = Field(min_length=1)
    disposition: str = Field(min_length=1)
    url: str | None = None
    path: Path | None = None

    @model_validator(mode="after")
    def source_link(self):
        if bool(self.url) == bool(self.path):
            raise ValueError("a theory source must refer to one publication or repository file")
        return self


class TheoryDifference(Contract):
    topic: str
    earlier: str
    selected: str
    target: str


class TheoryGroup(Contract):
    batch: Literal["T1", "T2", "T3", "T4", "T5", "T6"]
    refs: tuple[str, ...] = Field(min_length=1)
    routes: tuple[Path, ...] = Field(min_length=1)
    scope: str = Field(min_length=1)
    assertions: dict[str, TheoryAssertion] = Field(min_length=1)


class TheoryCatalog(Contract):
    protocol_version: Literal["1"]
    market_scope: Literal["CASH_STOCK_INDEX"]
    initial_acceptance_state: Literal["NOT_RUN"]
    baseline_probes: str
    sources: dict[str, TheorySource]
    historical_differences: tuple[TheoryDifference, ...]
    groups: dict[str, TheoryGroup]

    @model_validator(mode="after")
    def links(self):
        for name, group in self.groups.items():
            if missing := set(group.refs) - self.sources.keys():
                raise ValueError(f"{name} refers to missing sources {sorted(missing)}")
        for entry in self.historical_differences:
            if entry.target not in self.groups:
                raise ValueError(f"historical difference targets missing group {entry.target}")
        return self

    @property
    def catalog_digest(self) -> str:
        return digest(self.model_dump(mode="json"))


class _CatalogLoader(yaml.SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False):
        # Reject repeated keys instead of replacing a frozen assertion silently.
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"duplicate theory catalog key at {node.start_mark}")
        return mapping


def load_theory_catalog(path: Path) -> TheoryCatalog:
    return TheoryCatalog.model_validate(yaml.load(path.read_text(), Loader=_CatalogLoader))
