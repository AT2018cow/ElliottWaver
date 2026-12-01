"""Publish a replay stream and its manifest as one immutable generation."""

import fcntl
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Literal
from uuid import uuid4

from elliottwaver.errors import DataError
from elliottwaver.util import atomic_write, canonical_json


def _checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _sync_directory(path: Path) -> None:
    handle = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _replace_link(path: Path, target: str) -> None:
    candidate = path.parent / f".replay-link-{uuid4().hex}"
    try:
        candidate.symlink_to(target)
        os.replace(candidate, path)
    finally:
        candidate.unlink(missing_ok=True)


def _paths(destination: Path) -> tuple[Path, Path]:
    return destination.with_name(f".{destination.name}.generations"), destination.with_name(
        destination.name + ".manifest.json"
    )


def read_replay_artifact(destination: Path) -> tuple[Path, dict]:
    """Pin one generation for a multi-file read, or open an unchanged legacy pair."""
    root, manifest = _paths(destination)
    try:
        generation = (
            (root / "current").resolve(strict=True) if (root / "current").is_symlink() else None
        )
        if generation is not None:
            if generation.parent != root.resolve():
                raise ValueError("invalid generation pointer")
            destination, manifest = generation / "data.jsonl", generation / "manifest.json"
        payload = json.loads(manifest.read_bytes())
        if payload["schema_version"] != "1.0" or payload["sha256"] != _checksum(destination):
            raise ValueError("replay stream checksum mismatch")
        return destination, payload
    except (OSError, TypeError, KeyError, ValueError) as exc:
        raise DataError(f"REPLAY_ARTIFACT_INVALID: {exc}") from exc


def publish_replay_artifact(
    destination: Path, stream: Path, manifest: dict
) -> Literal["DURABLE", "VISIBLE_DURABILITY_UNCONFIRMED"]:
    root, legacy_manifest = _paths(destination)
    root.mkdir(exist_ok=True)
    current = root / "current"

    def stage(data: Path, metadata: str | bytes, *, copy: bool) -> Path:
        generation = Path(tempfile.mkdtemp(prefix="gen-", dir=root))
        try:
            target = generation / "data.jsonl"
            if copy:
                with data.open("rb") as src, target.open("wb") as output:
                    shutil.copyfileobj(src, output)
                    output.flush()
                    os.fsync(output.fileno())
            else:
                os.replace(data, target)
            atomic_write(generation / "manifest.json", metadata)
            _sync_directory(generation)
            _sync_directory(root)
            return generation
        except BaseException:
            shutil.rmtree(generation)
            raise

    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not current.is_symlink() and (destination.exists() or legacy_manifest.exists()):
            old_stream, _ = read_replay_artifact(destination)
            old = stage(old_stream, legacy_manifest.read_bytes(), copy=True)
            _replace_link(current, old.name)
            _sync_directory(root)
        if current.is_symlink():
            read_replay_artifact(destination)
        for alias, leaf in ((destination, "data.jsonl"), (legacy_manifest, "manifest.json")):
            target = f"{root.name}/current/{leaf}"
            if not alias.is_symlink() or os.readlink(alias) != target:
                _replace_link(alias, target)
        _sync_directory(destination.parent)
        new = stage(stream, canonical_json({**manifest, "sha256": _checksum(stream)}), copy=False)
        _replace_link(current, new.name)
        try:
            _sync_directory(root)
        except OSError:
            # The public names already resolve to the new immutable pair.
            return "VISIBLE_DURABILITY_UNCONFIRMED"
    return "DURABLE"
