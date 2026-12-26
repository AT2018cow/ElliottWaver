"""Self-contained multi-index reading contracts."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from elliottwaver.schemas.brief import ObservationReference


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Point(Record):
    label: str
    price: float
    state: str
    extreme: AwareDatetime
    confirmed: AwareDatetime | None
    raw: str
    witness: str | None


class WaveReading(Record):
    scenario: str
    key: str
    rank: int
    weight: float
    pattern: str
    direction: str
    stage: str
    bias: str
    title: str
    proof: str
    points: list[Point]
    targets: list[str]
    degree: str
    differences: str


class Close(Record):
    day: date
    end: AwareDatetime
    known: AwareDatetime
    value: float
    fingerprint: str


class Event(Record):
    kind: str
    day: date
    visible_day: date
    known: AwareDatetime


class BoardReview(Record):
    policy: str
    cutoff: AwareDatetime
    snapshot: str
    original: str
    tier: Literal["OBSERVABLE", "PENDING", "ENDED", "BOUNDARY"]
    lead: str
    dispute: str
    horizons: list[str] = Field(min_length=2, max_length=2)
    representatives: list[list[str]] = Field(min_length=2, max_length=2)
    witnesses: dict[str, int]
    changes: list[str]
    previous: str | None
    leg: str

    @model_validator(mode="after")
    def bound(self):
        if self.witnesses.get(self.original) != 1 or any(
            k not in self.witnesses for h in self.representatives for k in h
        ):
            raise ValueError("当前解释缺少原名次")
        return self


class PeriodResult(Record):
    review: BoardReview | None = Field(None, exclude_if=lambda v: v is None)
    expected_session: date | None = None
    events: list[Event] = Field(default_factory=list)
    timeframe: str
    state: str
    code: int = 0
    reason: str = ""
    mode: str = ""
    feed: str = ""
    adjustment: str = ""
    policy: str = ""
    scope: str = ""
    session: date | None = None
    as_of: AwareDatetime | None = None
    evidence: AwareDatetime | None = None
    observed: AwareDatetime | None = None
    issued: AwareDatetime | None = None
    end: AwareDatetime | None = None
    expected: AwareDatetime | None = None
    snapshot: str = ""
    archive: str = ""
    path: str = ""
    quality: str = ""
    search: str = ""
    price: float | None = None
    waves: list[WaveReading] = Field(default_factory=list)
    references: list[ObservationReference] = Field(default_factory=list)
    owners: dict[str, int] = Field(default_factory=dict)
    windows: list[str] = Field(default_factory=list)
    levels: list[str] = Field(default_factory=list)
    applicability: str = "当前适用性待核"
    breach: date | None = None
    active: bool = False
    summary: list[str] = Field(default_factory=list)
    details: list[str] = Field(default_factory=list)
    history: str = ""
    closes: list[Close] = Field(default_factory=list)
    prior: dict[str, str] = Field(default_factory=dict)
    plans: dict[str, str] = Field(default_factory=dict)
    watches: dict[str, str] = Field(default_factory=dict)
    changes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def evidence_bounds(self):
        if self.review and (
            self.timeframe != "1d"
            or self.review.snapshot != self.snapshot
            or self.review.cutoff != self.evidence
            or self.waves
            and self.waves[0].scenario != self.review.original
        ):
            raise ValueError("当期解释与单项来源不一致")
        if any(
            r.scenario_id not in self.owners
            or r.snapshot_id != self.snapshot
            or r.timeframe != self.timeframe
            or not self.evidence
            or r.known_at > self.evidence
            for r in self.references
        ):
            raise ValueError("观察见证与报告不一致")
        if any(
            not self.as_of or c.end > self.as_of or not self.evidence or c.known > self.evidence
            for c in self.closes
        ):
            raise ValueError("收盘证据超出截止")
        if any(not self.evidence or e.known > self.evidence for e in self.events):
            raise ValueError("确认事件超出证据截止")
        if len({c.day for c in self.closes}) != len(self.closes):
            raise ValueError("重复收盘日")
        return self


class IndexRow(Record):
    symbol: str
    name: str
    market: str
    origins: list[str]
    periods: dict[str, PeriodResult]


class Batch(Record):
    version: Literal["1.0", "1.1"] = "1.1"
    run_id: str = Field(pattern="^[0-9a-f]{32}$")
    identity: str = Field(pattern="^(default|[a-f0-9]{32}|temp-[a-f0-9]{64})$")
    title: str
    mode: str
    cutoff: AwareDatetime
    started: AwareDatetime
    finished: AwareDatetime
    inputs: list[str]
    members: list[str]
    selection_hash: str
    config_hash: str
    history_error: str = ""
    previous_id: str | None = None
    previous_time: AwareDatetime | None = None
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    rows: list[IndexRow]
    counts: dict[str, int] = Field(default_factory=dict)
    groups: dict[str, list[str]] = Field(default_factory=dict)
    panels: list[dict] = Field(default_factory=list)
    exit_code: int

    @model_validator(mode="after")
    def validate_rows(self):
        if (
            not self.members
            or len(set(self.members)) != len(self.members)
            or [r.symbol for r in self.rows] != self.members
        ):
            raise ValueError("汇总名单不闭合")
        if self.version == "1.0" and any(p.review for r in self.rows for p in r.periods.values()):
            raise ValueError("旧版组合没有当期解释")
        expanded = sum(len(r.origins) for r in self.rows)
        actual = {
            "requested": len(self.inputs),
            "expanded": expanded,
            "duplicates": expanded - len(self.rows),
            "rows": len(self.rows),
            "failed": sum(any(p.code != 0 for p in r.periods.values()) for r in self.rows),
        }
        if self.counts and self.counts != actual:
            raise ValueError("汇总数量与名单不符")
        self.counts = actual
        if self.previous_time and self.previous_time > self.cutoff:
            raise ValueError("对照超出截止")
        for row in self.rows:
            if (
                not row.origins
                or "1d" not in row.periods
                or any(k != p.timeframe for k, p in row.periods.items())
            ):
                raise ValueError("周期归属无效")
        return self
