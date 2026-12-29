"""Installed-wheel probe. Copy the scripts only, never the source tree."""

import json
import logging
import socket
import sys
from pathlib import Path

from _performance_check import legacy, require
from _performance_live import measure as batch
from _performance_worker import measure
from verify_analysis_performance import read

import elliottwaver
from elliottwaver.util import canonical_json


def reject(*args, **kw):
    raise RuntimeError("offline acceptance")


if __name__ == "__main__":
    socket.socket.connect = socket.create_connection = reject
    package = Path(elliottwaver.__file__).resolve()
    require(package.is_relative_to(Path(sys.prefix).resolve()), str(package))
    print(package, flush=True)
    out = Path(sys.argv[1])
    mode = sys.argv[2]
    log = logging.getLogger("elliottwaver.analysis_cache")
    log.setLevel(logging.DEBUG)
    log.addHandler(logging.StreamHandler())
    case = "S4-pair" if mode == "pair" else "S1-us-daily"
    spec = read(out / "oracle/grid.json")["cases"][case]
    if mode == "cold":
        print("Legacy", len(legacy(out / "inputs")["legacy"]))
    result = (batch if mode == "pair" else measure)(out / "inputs", case, Path.cwd(), spec)
    prior = out / "cells/reference" / case
    expected = read(prior / read(prior / "complete.json")["attempt"] / "result.json")["facts"]
    require(json.loads(canonical_json(result["facts"])) == expected, case, "wheel mismatch")
    Path(mode + ".json").write_text(canonical_json(result))
