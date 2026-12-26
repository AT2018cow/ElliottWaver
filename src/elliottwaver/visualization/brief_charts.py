"""Recreate charts without publishing or rerunning the wave engine."""

import hashlib
import json
from pathlib import Path

from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError, InputError
from elliottwaver.util import atomic_write, canonical_json, digest
from elliottwaver.visualization.brief_formatter import read_brief_report_components
from elliottwaver.visualization.chart_builder import PLOTLY_RENDER_VERSION, render_html


def chart_root(directory: Path) -> Path:
    return directory.parent.parent / "charts" / directory.name


def export_charts(
    directory: Path, store: SnapshotStore, renderer: str | None = None
) -> tuple[Path, ...]:
    directory = directory.resolve()
    b, main, weekly = read_brief_report_components(directory)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    renderer = renderer or manifest.get("renderer", "plotly")
    if renderer not in {"plotly", "svg"}:
        raise InputError("请选择 plotly 或 svg")
    results = {"daily.html": main}
    if weekly:
        results["weekly.html"] = weekly
    if renderer == manifest.get("renderer") and results.keys() <= manifest["files"].keys():
        return tuple(directory / n for n in results)
    key = digest(
        [
            "offline-chart-v1",
            b.brief_digest,
            manifest["files"],
            renderer,
            PLOTLY_RENDER_VERSION if renderer == "plotly" else "svg-v1",
            [(r.timeframe, r.input_snapshot_id) for r in results.values()],
        ]
    )
    dest = chart_root(directory) / key
    with store.lock(key):
        marker = dest / "manifest.json"
        paths = tuple(dest / n for n in results)
        if marker.exists():
            try:
                info = json.loads(marker.read_bytes())
                if info == {
                    "id": key,
                    "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
                }:
                    return paths
            except (ValueError, OSError):
                pass
        bundles = {}
        errors = []
        for filename, r in results.items():
            try:
                bundle = store.load(r.input_snapshot_id)
                if (
                    bundle.snapshot_id != r.input_snapshot_id
                    or bundle.instrument != r.instrument
                    or bundle.timeframe != r.timeframe
                ):
                    raise DataError("输入与存档不符")
                bundles[filename] = bundle
            except DataError as exc:
                errors.append(
                    f"{'周线背景' if filename == 'weekly.html' else '主周期'}快照 {r.input_snapshot_id} · {exc}"
                )
        if errors:
            raise DataError("无法补图 · " + "，".join(errors))
        dest.mkdir(parents=True, exist_ok=True)
        for p in paths:
            atomic_write(p, render_html(results[p.name], bundles[p.name], renderer))
        atomic_write(
            marker,
            canonical_json(
                {
                    "id": key,
                    "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
                }
            ),
        )
        return paths
