"""One-shot transfer from verified catalog entries to local retention."""

import hashlib
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from threading import Lock

from elliottwaver.schemas.market import Instrument

# Keep only instrument, receipt time and content digests, never parsed trees.
_RECENT: OrderedDict[Path, tuple[dict[str, str], Instrument, datetime | None]] = OrderedDict()
_LOCK = Lock()


def remember(
    folder: Path, checksums: dict[str, str], instrument: Instrument, stamp: datetime | None
):
    if len(instrument.model_dump_json()) > 8192:
        return
    with _LOCK:
        key = folder.absolute()
        _RECENT[key] = (checksums.copy(), instrument, stamp)
        _RECENT.move_to_end(key)
        if len(_RECENT) > 256:
            _RECENT.popitem(last=False)


def consume(folder: Path):
    """Re-read the complete file set. A miss requires normal archive verification."""
    with _LOCK:
        previous = _RECENT.pop(folder.absolute(), None)
    if previous is None:
        return None
    checksums, instrument, stamp = previous
    if set(checksums) != {p.name for p in folder.iterdir()}:
        return None
    for name, expected in checksums.items():
        with (folder / name).open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                return None
    return instrument, stamp
