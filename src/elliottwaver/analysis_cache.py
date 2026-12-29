"""Disposable local cache of closed, deterministic searches. No business state."""

import hashlib
import logging
import os
import re
import sys
import tempfile
from dataclasses import dataclass, replace
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

from pydantic import TypeAdapter

from elliottwaver.schemas.brief import BriefWindowComparison
from elliottwaver.schemas.market import Contract
from elliottwaver.schemas.wave import AnalysisResult, WaveRelation
from elliottwaver.service import AnalysisContext
from elliottwaver.util import digest, package_source_digest

_LOG = logging.getLogger(__name__)
MAX_ENTRY = 48 * 1024**2
MAX_TOTAL = 192 * 1024**2
MAX_COUNT = 24
_FORMAT = "closed-search-v2"


@lru_cache(maxsize=1)
def _runtime():
    return digest(
        [
            _FORMAT,
            sys.version,
            package_source_digest(),
            [
                version(name)
                for name in ("numpy", "pandas", "exchange-calendars", "pydantic", "pydantic-core")
            ],
        ]
    )


def _checksum(key: str, payload: bytes) -> bytes:
    state = hashlib.sha256(key.encode())
    state.update(payload)
    return state.digest()


@dataclass(frozen=True)
class Store:
    root: Path

    def read(self, key: str) -> bytes:
        path = self.root / (key + ".fact")
        if self.root.is_symlink() or path.is_symlink() or not path.is_file():
            raise FileNotFoundError(key)
        with path.open("rb") as handle:
            checksum = handle.read(32)
            payload = handle.read(MAX_ENTRY + 1)
        if len(payload) > MAX_ENTRY or checksum != _checksum(key, payload):
            raise ValueError("cache integrity")
        _LOG.debug("Read %d bytes for %s", len(payload), key)
        return payload

    def write(self, key: str, payload: bytes):
        if len(payload) > MAX_ENTRY:
            _LOG.debug("Over size limit %d", len(payload))
            return
        import fcntl

        if self.root.is_symlink() or (self.root / ".lock").is_symlink():
            raise OSError("expected local cache")
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = self.root / (key + ".fact")
            entries = []
            for index, p in enumerate(self.root.iterdir()):
                if index >= MAX_COUNT * 8:
                    return
                if p.is_symlink():
                    continue
                if re.fullmatch(r"scratch-[a-z0-9_]+\.tmp", p.name):
                    p.unlink()
                elif p != path and re.fullmatch(r"[a-f0-9]{64}\.fact", p.name):
                    info = p.stat()
                    entries.append((info.st_mtime_ns, p, info.st_size))
            size = len(payload) + 32
            for n, (_, p, cost) in enumerate(sorted(entries, reverse=True), start=1):
                if n >= MAX_COUNT or size + cost > MAX_TOTAL:
                    _LOG.debug("Evict %s", p)
                    p.unlink()
                else:
                    size += cost
            with tempfile.NamedTemporaryFile(
                dir=self.root, prefix="scratch-", suffix=".tmp", delete=False
            ) as f:
                tmp = Path(f.name)
                try:
                    f.write(_checksum(key, payload))
                    f.write(payload)
                    f.close()
                    os.replace(tmp, path)
                    _LOG.debug("Wrote %d bytes for %s", len(payload), key)
                finally:
                    tmp.unlink(missing_ok=True)


class ClosedSearch(Contract):
    key: str
    # The wire form keeps one complete ordered pool. Only scenarios actually
    # enriched after ranking need a second representation.
    context: AnalysisContext
    enriched: tuple[int, ...]
    comparison: BriefWindowComparison
    windows: tuple[AnalysisResult, ...]
    selected: int | None
    link_parent: str | None
    linked: tuple[WaveRelation, ...]
    link_expansions: int

    def restore(self) -> AnalysisContext:
        rows = list(self.context.ranked_before_display)
        if tuple(sorted(set(self.enriched))) != self.enriched:
            raise ValueError("unordered enrichment")
        for i, scenario in zip(self.enriched, self.context.qualified, strict=True):
            if not 0 <= i < len(rows) or rows[i].scenario_id != scenario.scenario_id:
                raise ValueError("wrong enrichment")
            rows[i] = scenario
        return replace(self.context, qualified=tuple(rows))

    def check(self, key, req, prepared, settings):
        if (
            self.key != key
            or not 0 <= self.link_expansions <= settings.search.max_expansions
            or (not self.link_parent and (self.linked or self.link_expansions))
            or len(self.windows) > 2
            or self.selected is not None
            and not 0 <= self.selected < len(self.windows)
        ):
            raise ValueError("cache group")
        ctx = self.restore()
        if ctx.result.scenarios != ctx.qualified[: req.top_k or settings.analysis.top_k] or [
            v.scenario_id for v in ctx.qualified
        ] != [v.scenario_id for v in ctx.ranked_before_display]:
            raise ValueError("cache candidates")
        if self.selected is not None:
            other = self.windows[self.selected]
            if self.comparison.alternate_start != min(other.diagnostics.anchors):
                raise ValueError("wrong alternative")
        elif self.comparison.alternate_start is not None:
            raise ValueError("missing alternative")
        sid = prepared.snapshot_id
        for result in (ctx.result, *self.windows):
            if (
                result.input_snapshot_id != sid
                or not 0 <= result.diagnostics.expansions <= settings.search.max_expansions
                or result.instrument != prepared.instrument
                or result.evidence_as_of != (req.evidence_as_of if req.mode == "LIVE" else None)
                or result.as_of != req.as_of
                or result.timeframe != req.timeframe
                or result.mode != req.mode
                or result.config_hash != settings.computation_hash
                or result.result_digest
                != digest(
                    result.model_dump(
                        mode="json", exclude={"run_id", "result_digest", "analyzed_at", "mode"}
                    )
                )
            ):
                raise ValueError("cache result")


@dataclass
class Reuse:
    store: Store
    key: str
    hit: ClosedSearch | None

    @classmethod
    def open(cls, req, prepared, settings, check_windows, scope, background=None):
        start = perf_counter()
        try:
            key = digest(
                [
                    _runtime(),
                    scope,
                    req,
                    prepared.snapshot_id,
                    background.snapshot_id if background is not None else None,
                    check_windows,
                    settings.model_dump(mode="json", exclude={"cache", "output", "default_index"}),
                ]
            )
            store = Store(directory(settings))
        except Exception as exc:
            _LOG.debug("Unavailable search cache %s", type(exc).__name__)
            return None
        try:
            hit = ClosedSearch.model_validate_json(store.read(key))
            hit.check(key, req, prepared, settings)
        except Exception as exc:
            _LOG.debug("Search miss %s", type(exc).__name__)
            hit = None
        _LOG.debug("Search lookup hit=%s seconds=%.4f", hit is not None, perf_counter() - start)
        return cls(store, key, hit)

    def save(
        self, ctx, comparison, trace, selected, link_parent=None, linked=(), link_expansions=0
    ):
        start = perf_counter()
        try:
            index = next((i for i, row in enumerate(trace) if row is selected), None)
            if (selected is not None and index is None) or len(trace) > 2:
                return
            enriched = tuple(
                i
                for i, (base, scenario) in enumerate(
                    zip(ctx.ranked_before_display, ctx.qualified, strict=True)
                )
                if base is not scenario
            )
            data = dict(
                key=self.key,
                context=replace(ctx, qualified=tuple(ctx.qualified[i] for i in enriched)),
                enriched=enriched,
                comparison=comparison,
                windows=tuple(trace),
                selected=index,
                link_parent=link_parent,
                linked=linked,
                link_expansions=link_expansions,
            )
            self.store.write(self.key, _codec().dump_json(data, warnings="error"))
        except Exception as exc:
            _LOG.debug("Cannot store search %s", type(exc).__name__)
        _LOG.debug("Search write seconds=%.4f", perf_counter() - start)


def directory(settings):
    return Path(settings.cache.directory) / "analysis-facts-v1"


@lru_cache(maxsize=1)
def _codec():
    from typing_extensions import TypedDict

    return TypeAdapter(TypedDict("Record", ClosedSearch.__annotations__))
