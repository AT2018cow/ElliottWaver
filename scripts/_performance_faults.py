"""Isolated simulated recovery checks. No child process or real disk exhaustion."""

import errno
import os
import shutil
import sqlite3
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from elliottwaver import decision_records, retention
from elliottwaver.config import Settings
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.decision_records import business_receipt
from elliottwaver.history import HistoryStore
from elliottwaver.retention import cleanup
from elliottwaver.util import atomic_write, canonical_json
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report
from elliottwaver.visualization.report_index import write_report_index
from scripts._wave_expiry import generate, inputs, settled
from scripts.verify_multi_index import sha


def exercise(root):
    if not __debug__ or root.exists():
        raise RuntimeError("need assertions and a new sandbox")
    root.mkdir()
    cases = {}
    seq = inputs("000688.SH")
    first = next(seq)
    fresh = next(x for i, x in enumerate(seq, 1) if i == 7)
    cfg = Settings(analysis={"engine_profile": "classical_v1"}, cache={"directory": root / "input"})
    run = generate(first, cfg)
    new = generate(fresh, cfg)

    def newroot(name):
        x = root / name
        settings = Settings(cache={"directory": x / "cache"}, output={"directory": x / "out"})
        return settings, HistoryStore(settings.cache.directory)

    def issue(cfg, h, r=run, formats=()):
        with h.publication_transaction() as db:
            folder = publish_brief(r, cfg.output.directory, formats, clock=lambda: r.source.as_of)
            h.register(r.brief, folder, transaction=db)
        return folder

    def initial(name):
        cfg, h = newroot(name)
        path = issue(cfg, h)
        write_report_index(path.parents[2])
        return cfg, h, path

    def clean(cfg):
        return cleanup(cfg.output.directory, cfg, fresh.as_of)

    def kept(cfg, r=run):
        h = HistoryStore(cfg.cache.directory, read_only=True)
        row = h.by_digest(r.brief.brief_digest)
        b = h.load(row)
        assert b == r.brief
        assert business_receipt(h.root, Path(row["report_path"]), b) == r.source.as_of
        return row

    def execute(name, fn):
        try:
            info = fn(name)
            cases[name] = dict(passed=True, info=info)
        except Exception as exc:
            traceback.print_exc()
            cases[name] = dict(passed=False, error=str(exc), kind=type(exc).__name__)
        print(name, cases[name], flush=True)
        atomic_write(root / "cases.json", canonical_json(cases))

    def shared(name):
        cfg, h, path = initial(name)
        other = Settings(
            cache={"directory": root / name / "other"}, output={"directory": cfg.output.directory}
        )
        assert clean(other) == [] and path.exists()
        assert HistoryStore(other.cache.directory).by_digest(run.brief.brief_digest) is None
        assert not kept(cfg).get("expired")
        assert clean(cfg) == [path] and kept(cfg)["expired"]

    def same(name):
        cfg, h, path = initial(name)
        paths = {path}
        for f in [("md",), ("html",), ("html", "md")] * 4:
            p = publish_brief(run, cfg.output.directory, f, issued_from=path)
            paths.add(p)
            assert (
                read_brief_report(p)[0] == run.brief
                and business_receipt(h.root, p, run.brief) == first.as_of
            )
        assert len(paths) == 4 and len(h.query(run.brief.symbol)) == 1
        assert set(clean(cfg)) == paths and kept(cfg)["expired"]

    def locked(name):
        cfg, h, path = initial(name)
        with h.publication_transaction():
            assert not clean(cfg) and path.exists()
        assert clean(cfg) == [path] and kept(cfg)["expired"]

    def database(name):
        cfg, h, path = initial(name)
        saved = h.root.rename(root / name / "original")
        if name == "broken":
            h.root.mkdir()
            h.path.write_bytes(b"BAD" * 2048)
        if name == "swapped":
            other = HistoryStore(h.root)
            issue(cfg, other, new)
        a = sha(path / "brief.json")
        clean(cfg)
        assert path.exists() and sha(path / "brief.json") == a
        if h.root.exists():
            h.root.rename(root / name / "foreign")
        saved.rename(h.root)
        assert kept(cfg)["report_path"] == str(path)
        assert clean(cfg) == [path] and kept(cfg)["expired"]

    def disk(name):
        cfg, h, path = initial(name)

        def full(*args, **kw):
            raise OSError(errno.ENOSPC, "No space left (injected)")

        with patch.object(decision_records.zlib, "compress", full):
            assert not clean(cfg)
        assert path.exists() and kept(cfg)["report_path"] == str(path)
        assert clean(cfg) == [path] and kept(cfg)["expired"]

    def denied(name):
        cfg, h, path = initial(name)
        access = os.access
        with patch.object(
            retention.os, "access", lambda p, mode: False if p == path else access(p, mode)
        ):
            assert not clean(cfg)
            assert path.exists() and kept(cfg)["report_path"] == str(path)
        assert clean(cfg) == [path] and kept(cfg)["expired"]

    def interrupt(name):
        cfg, h, path = initial(name)

        def interrupt_removal():
            original = shutil.rmtree

            def kill(folder, *a, **kw):
                if folder.name.startswith(".expired-" + path.name + "-"):
                    if name == "partial":
                        (folder / "daily.json").unlink()
                    raise InterruptedRemoval()
                original(folder, *a, **kw)

            with patch.object(retention.shutil, "rmtree", kill):
                clean(cfg)

        class InterruptedRemoval(BaseException):
            pass

        try:
            interrupt_removal()
        except InterruptedRemoval:
            pass
        else:
            raise AssertionError("expected interruption")
        with sqlite3.connect(h.path) as db:
            assert db.execute("SELECT COUNT(*) FROM expired_decisions").fetchone()[0] == 1
        assert kept(cfg)["expired"] and not path.exists()
        assert clean(cfg) == [path]
        assert not list(path.parent.glob(".expired-*"))

    def overlap(name):
        cfg, h, path = initial(name)
        barrier = Barrier(2)

        def child(i):
            own = HistoryStore(h.root)
            barrier.wait(10)
            folder = issue(cfg, own, new)
            barrier.wait(10)
            clean(cfg)
            assert read_brief_report(folder)[0] == new.brief

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(child, range(2), timeout=60))
        clean(cfg)
        assert not path.exists() and kept(cfg)["expired"] and not kept(cfg, new).get("expired")
        assert len(h.query(run.brief.symbol)) == 2
        assert len(list(cfg.output.directory.rglob("brief.json"))) == 1

    def misaligned(name):
        cfg, h, path = initial(name)
        spy = generate(next(inputs("SPX")), cfg)
        us = issue(cfg, h, spy)
        at = datetime(2025, 9, 8, 1, 30, tzinfo=UTC)
        assert cleanup(cfg.output.directory, cfg, at) == [path] and us.exists()
        assert cleanup(cfg.output.directory, cfg, at + timedelta(hours=12)) == [us]
        assert kept(cfg)["expired"] and kept(cfg, spy)["expired"]

    def active(name):
        from test_index_plans import projected, subsequent

        cfg, h = newroot(name)
        source = next(inputs("SPX"))
        raw = generate(source, Settings(cache={"directory": h.root}))
        b = projected(raw)
        r = replace(raw, brief=b)
        path = issue(cfg, h, r)
        for v in (r.prepared, source):
            SnapshotStore(h.root).save(v)
        plan = b.index_guidance.tracks[1].plan
        quotes = [(97, 102, 101)] + [(98, 105, 101)] * 18 + [(101, 108, 106)]

        def grade(n):
            snap = subsequent(r, plan, quotes[:n])
            return settled(HistoryStore(h.root), snap, b.brief_digest, path)["plans"]

        before = [grade(n) for n in (6, 20)]
        assert cleanup(cfg.output.directory, cfg, plan.periods[5].end_at) == [path]
        assert not path.exists() and kept(cfg, r)["expired"]
        assert before == [grade(n) for n in (6, 20)]
        outcome = [[p["observation"]["state"] for p in rows] for rows in before]
        assert outcome == [["EXPIRED", "TRIGGERED"], ["EXPIRED", "TARGET_REACHED"]], outcome
        return outcome

    for key, action in [
        ("shared", shared),
        ("formats", same),
        ("locked", locked),
        ("broken", database),
        ("missing", database),
        ("swapped", database),
        ("full", disk),
        ("readonly", denied),
        ("interrupt", interrupt),
        ("partial", interrupt),
        ("concurrent", overlap),
        ("holidays", misaligned),
        ("active", active),
    ]:
        execute(key, action)
    if not all(item["passed"] for item in cases.values()):
        raise ValueError("fault fixtures failed")
    return cases
