"""Replay frozen, explicit inputs without live providers or a second issuance."""

import json
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from elliottwaver.cli.daily import daily_index_rules
from elliottwaver.cli.multi_index import assemble
from elliottwaver.cli.watchlists import Selection
from elliottwaver.config import Settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError
from elliottwaver.history import HistoryStore
from elliottwaver.multi_index import extract
from elliottwaver.schemas.market import MarketDataBundle
from elliottwaver.schemas.multi_index import Batch, IndexRow
from elliottwaver.util import atomic_write, canonical_json, digest, package_source_digest
from elliottwaver.visualization.brief_formatter import read_brief_report
from elliottwaver.wave_review import policy_id

MODE = "FROZEN_DATA_REPLAY"


def frozen_row(
    symbol: str,
    source: MarketDataBundle,
    settings: Settings,
    cutoff: datetime,
    selection: Selection,
    *,
    refresh: bool = False,
    series: str = "default",
    parent: str | None = None,
    auxiliary: tuple[MarketDataBundle, ...] = (),
    replay_end: datetime | None = None,
) -> IndexRow:
    from elliottwaver.cli.daily import INDEX_NAMES
    from elliottwaver.cli.main import _brief_exit_code, _run_brief_core

    if source.instrument.canonical_symbol != symbol or source.instrument.asset_type != "INDEX":
        raise ValueError("回放来源与指数不一致")
    settings, _ = daily_index_rules(settings, source.instrument, frozen=True)
    type(source).model_validate(source.model_dump())
    root = settings.cache.directory
    # The isolated replay series has no mutable model registry or external inputs.
    if (root / "models").exists():
        raise ValueError("请使用隔离的无模型回放目录")
    store = SnapshotStore(root)
    history = HistoryStore(root)
    if len({x.timeframe for x in auxiliary}) != len(auxiliary):
        raise ValueError("补证周期重复")
    for x in auxiliary:
        MarketDataBundle.model_validate(x.model_dump())
        if (
            x.instrument.canonical_symbol != symbol
            or x.timeframe not in {"15m", "60m"}
            or any(b.usable_at > cutoff or b.end_at > cutoff for b in (*x.bars, *x.raw_bars))
        ):
            raise ValueError("补证要求同标的、截止内的物理前缀")
    if parent:
        prior = history.by_digest(parent)
        if not prior:
            raise DataError("前序判断缺失")
        prev = history.load(prior)
        store.load(prev.source_snapshot_id)
    key = digest(
        [
            MODE,
            series,
            parent,
            policy_id(settings),
            [(x.timeframe, x.snapshot_id) for x in auxiliary],
            replay_end,
            symbol,
            source.snapshot_id,
            cutoff,
            settings.model_dump(exclude={"output"}),
            package_source_digest(),
            settings.output.directory.resolve(),
        ]
    )
    checkpoint = root / "multi-replay" / (key + ".json")
    start = monotonic()
    with store.lock(key):
        saved = None
        if checkpoint.exists() and not refresh:
            try:
                meta = json.loads(checkpoint.read_bytes())
                row = history.by_digest(meta["digest"])
                if row and meta["key"] == key and meta["seal"] == digest([key, meta["digest"]]):
                    path = Path(row["report_path"])
                    b, _ = read_brief_report(path, expected_digest=meta["digest"])
                    if (
                        b.mode == MODE
                        and b.symbol == symbol
                        and b.as_of == cutoff
                        and b.source_snapshot_id == source.snapshot_id
                        and not b.retrospective
                    ):
                        store.load(b.source_snapshot_id)
                        prepared = store.load(b.input_snapshot_id)
                        if b.weekly:
                            store.load(b.weekly.input_snapshot_id)
                        if b.leg_review:
                            for sid in b.leg_review.sources:
                                store.load(sid)
                        if meta["prefix"] == digest(
                            [
                                b.input_snapshot_id,
                                b.leg_review,
                                b.evidence_as_of or b.as_of,
                                b.evolution,
                            ]
                        ):
                            saved = b
            except (DataError, KeyError, ValueError, OSError, TypeError):
                saved = None
        if not saved:
            run, path = _run_brief_core(
                symbol,
                snapshot=source.snapshot_id,
                snapshot_bundle=source,
                offline=True,
                replay_end=replay_end,
                replay_parent=parent,
                replay_auxiliary=auxiliary,
                as_of=cutoff.isoformat(),
                settings=settings,
                timeframe=source.timeframe,
                format="json",
            )
            b = run.brief
            prepared = run.prepared
            read_brief_report(path, expected_digest=b.brief_digest)
            atomic_write(
                checkpoint,
                canonical_json(
                    dict(
                        key=key,
                        digest=b.brief_digest,
                        prefix=digest(
                            [
                                b.input_snapshot_id,
                                b.leg_review,
                                b.evidence_as_of or b.as_of,
                                b.evolution,
                            ]
                        ),
                        seal=digest([key, b.brief_digest]),
                    )
                ),
            )
        periods = extract(
            b, prepared, path, "REUSED" if saved else "PUBLISHED", _brief_exit_code(b.status)
        )
        main = periods[b.timeframe]
        main.details.append(
            f"冻结回放 · {'已核验原件' if saved else '强制重算' if refresh else '新输入'} · {monotonic() - start:.3f} 秒"
        )
        return IndexRow(
            symbol=symbol,
            name=INDEX_NAMES.get(symbol, symbol),
            market=source.instrument.market,
            origins=selection.origins[symbol],
            periods=periods,
        )


def replay(
    selection: Selection,
    sources: dict[str, MarketDataBundle],
    settings: Settings,
    cutoff: datetime,
    previous: Batch | None = None,
    ends: dict[str, datetime] | None = None,
    *,
    refresh: bool = False,
    auxiliary: dict[str, tuple[MarketDataBundle, ...]] | None = None,
) -> Batch:
    started = datetime.now(UTC)
    prior = {r.symbol: r.periods["1d"].archive for r in previous.rows} if previous else {}
    rows = [
        frozen_row(
            s,
            sources[s],
            settings,
            cutoff,
            selection,
            refresh=refresh,
            series=digest([s, prior.get(s)]),
            parent=prior.get(s, ""),
            auxiliary=(auxiliary or {}).get(s, ()),
            replay_end=ends[s] if ends else None,
        )
        for s in selection.origins
    ]
    return assemble(selection, rows, cutoff, MODE, digest(settings), previous, started)
