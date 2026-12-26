"""Publication, mixed market and history boundaries in disposable stores only."""

from datetime import UTC, datetime, timedelta

import pytest

from elliottwaver.cli.multi_index import Period, Task, assemble, project
from elliottwaver.cli.watchlists import Group, Lists, expand
from elliottwaver.config import Settings
from elliottwaver.data.router import route_symbol
from elliottwaver.history import HistoryStore
from elliottwaver.multi_archive import Archive
from elliottwaver.retention import cleanup, window_start
from elliottwaver.visualization.brief_formatter import publish_brief
from scripts._wave_expiry import generate, inputs


def test_two_calendars_reference_exchange_opening():
    starts = [
        ("2025-09-08T01:29:59Z", "2025-09-01T01:30:00Z", "2025-08-29T13:30:00Z"),
        ("2025-09-08T01:30:00Z", "2025-09-02T01:30:00Z", "2025-08-29T13:30:00Z"),
        ("2025-09-08T13:30:00Z", "2025-09-02T01:30:00Z", "2025-09-02T13:30:00Z"),
    ]
    for now, cn, us in starts:
        for symbol, cutoff in (("000688.SH", cn), ("SPX", us)):
            assert window_start(
                route_symbol(symbol), datetime.fromisoformat(now)
            ) == datetime.fromisoformat(cutoff)


def test_partial_expiry_then_fresh_group_reads_previous_without_old_page(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    history = HistoryStore(tmp_path / "cache")
    cfg = Settings(
        analysis={"engine_profile": "classical_v1"},
        cache={"directory": history.root},
        output={"directory": root},
    )
    symbols = ["000688.SH", "SPX"]
    book = Lists(names={x: x for x in symbols}, groups={"测试": Group(members=symbols)})
    sel = expand(["@测试"], book, cfg)
    rows = []
    paths = []
    cutoff = datetime(2025, 8, 30, 6, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cutoff.astimezone(tz)

    monkeypatch.setattr("elliottwaver.multi_archive.datetime", Clock)
    for sym in symbols:
        source = next(inputs(sym))
        run = generate(source, cfg)
        path = publish_brief(run, root, clock=lambda at=source.as_of: at)
        history.register(run.brief, path)
        paths.append(path)
        rows.append(
            project(
                Task(
                    sym, cutoff, periods={"1d": Period("PUBLISHED", 0, "OK", run.brief, run, path)}
                ),
                sel,
            )
        )
    batch = assemble(sel, rows, cutoff, "LIVE", "test")
    assert not batch.exit_code
    archive = Archive(root)
    folder = archive.install(batch)
    original = (folder / "index.html").read_bytes()
    group_page = root / "multi/groups" / sel.identity / "index.html"
    assert group_page.exists()
    when = datetime(2025, 9, 8, 1, 30, tzinfo=UTC)
    assert cleanup(root, cfg, when) == [paths[0]]
    assert (folder / "index.html").read_bytes() == original
    assert paths[1].exists() and archive.load(batch.run_id) == batch
    assert "原件已到期" in group_page.read_text()
    assert paths[0].name not in group_page.read_text()
    now = when + timedelta(hours=12)
    assert set(cleanup(root, cfg, now)) == {paths[1], folder}
    assert not group_page.exists() and not (root / "index.html").exists()
    with pytest.raises(ValueError, match="到期"):
        archive.load(batch.run_id)
    with pytest.raises(ValueError, match="尚无批次"):
        archive.rebuild()
    assert archive.latest(sel.identity, "LIVE") is None
    prior = archive.latest(sel.identity, "LIVE", now)
    assert prior.run_id == batch.run_id and prior.members == batch.members
    assert all(not p.details and not p.path for row in prior.rows for p in row.periods.values())
    saved = assemble(sel, [x.model_copy(deep=True) for x in rows], now, "LIVE", "test", prior)
    intact = assemble(sel, [x.model_copy(deep=True) for x in rows], now, "LIVE", "test", batch)
    assert saved.rows == intact.rows and saved.previous_id == batch.run_id
    assert cleanup(root, cfg, now) == []
    record = archive.base / "comparisons" / (batch.run_id + ".json")
    record.write_text("{}")
    with pytest.raises(ValueError, match="损坏"):
        archive.latest(sel.identity, "LIVE", now)


def test_simulation_preserves_nested_non_reports(tmp_path):
    fake = tmp_path / "experiments" / "archive" / "brief" / ("2020-01-01_" + "a" * 64)
    fake.mkdir(parents=True)
    note = fake / "notes.md"
    note.write_text("external experiment")
    assert cleanup(tmp_path, Settings(), datetime(2026, 1, 12, tzinfo=UTC)) == []
    assert note.read_text() == "external experiment"


def test_two_group_reports_with_intervening_individual_issuance(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from typer.testing import CliRunner

    from elliottwaver.cli import main
    from elliottwaver.errors import SourceError
    from elliottwaver.visualization.brief_formatter import read_brief_report

    monkeypatch.chdir(tmp_path)
    sequence = inputs("000688.SH")
    source = next(sequence)
    now = source.as_of
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    def fetch(request, *args, **kw):
        calls.append(request.timeframe)
        if request.timeframe != "1d":
            raise SourceError("isolated recap missing")
        return source.model_copy(update={"as_of": now})

    monkeypatch.setattr(main, "fetch_bundle", fetch)
    for module in ("cli.main", "brief", "multi_archive", "cli.multi_index"):
        monkeypatch.setattr(f"elliottwaver.{module}.datetime", Clock)
    monkeypatch.setattr(main, "publish_brief", lambda *a: publish_brief(*a, clock=lambda: now))
    invoke = CliRunner()
    assert invoke.invoke(main.app, ["group", "G", "科创50"]).exit_code == 0

    def group():
        result = invoke.invoke(main.app, ["@G", "--json"])
        assert result.exit_code in (0, 1), result.output
        batch = Archive(Path("reports")).load(json.loads(result.stdout)["run_id"])
        p = batch.rows[0].periods["1d"]
        return batch, read_brief_report(Path(p.path))[0]

    old, b1 = group()
    source = next(sequence)
    now = source.as_of
    single = invoke.invoke(main.app, ["000688.SH"])
    assert single.exit_code == 0, single.output
    history = HistoryStore(Settings().cache.directory)
    b2 = history.load(history.query("000688.SH", timeframe="1d")[0])
    assert b2.previous.previous_digest == b1.brief_digest
    now += timedelta(minutes=1)
    new, b3 = group()
    assert len({b1.brief_digest, b2.brief_digest, b3.brief_digest}) == 3
    assert b3.previous.previous_digest == b3.evolution.previous == b2.brief_digest
    assert new.previous_id == old.run_id
    assert new.rows[0].periods["1d"].prior["archive"] == b1.brief_digest
    assert calls == ["1d", "15m"] * 3
    assert len(history.query("000688.SH")) == 3
    assert {w.watch_id for w in b1.index_decision.watches} & {
        w.watch_id for w in b3.index_decision.watches
    }


def test_scoped_intraday_uses_only_readable_parent_and_keeps_recap_separate(tmp_path, monkeypatch):
    from dataclasses import replace

    from elliottwaver.cli.leg_inputs import resolve_leg_inputs
    from elliottwaver.data.demo import demo_bundle
    from elliottwaver.data.periods import background_bundle
    from elliottwaver.data.snapshots import SnapshotStore
    from elliottwaver.leg_review import review_legs
    from elliottwaver.visualization.wave_text import leg_lines

    settings = Settings(analysis={"engine_profile": "classical_v1"}, cache={"directory": tmp_path})
    source = next(inputs("000688.SH"))
    old = generate(source, settings)
    from elliottwaver.cli.leg_inputs import with_legs
    from elliottwaver.engine.leg_search import questions

    # Ask explicitly about the original count even though the default would abstain.
    query = questions(old.qualified[0], old.prepared, source.as_of, True, 1)
    assert query
    old = with_legs(old, review_legs(old.brief, old.prepared, settings, query[:1], context="DAILY"))
    path = publish_brief(old, tmp_path / "reports", clock=lambda: source.as_of)
    history = HistoryStore(tmp_path)
    history.register(old.brief, path)
    store = SnapshotStore(tmp_path)
    store.save(old.prepared)

    # Synthetic minute series does not span the daily dispute. It can bind only the
    # question, never confirm a daily leg. Move just the decision and receipt clocks.
    minutes = demo_bundle("000688.SH", timeframe="15m")
    hour = background_bundle(minutes, "60m", as_of=minutes.as_of)

    def scan(when, mode="LIVE"):
        b = old.brief.model_copy(
            update={
                "timeframe": "15m",
                "mode": mode,
                "as_of": when,
                "evidence_as_of": when,
                "input_snapshot_id": minutes.snapshot_id,
            }
        )
        legs = review_legs(b, minutes, settings, (), context="INTRADAY", parents=(hour,))
        return replace(
            old,
            prepared=minutes,
            background_prepared=hour,
            brief=b.model_copy(update={"leg_review": legs}),
        )

    early = scan(source.as_of - timedelta(seconds=1))
    assert not resolve_leg_inputs(early, store, settings).brief.leg_review.parent_digest
    late = scan(source.as_of + timedelta(seconds=1))
    checked = resolve_leg_inputs(late, store, settings)
    legs = checked.brief.leg_review
    assert legs.parent_digest == old.brief.brief_digest and legs.parent_readable == source.as_of
    assert not any(c.status == "VERIFIED" for c in legs.checks)
    assert str(old.brief.market_asof) in leg_lines(legs, checked.brief)[0]
    recap = resolve_leg_inputs(late, store, settings, recap=True)
    assert recap.recap_legs.context == "RECAP" and recap.brief == late.brief
    assert len(history.query("000688.SH")) == 1
    frozen = scan(source.as_of, "FROZEN_DATA_REPLAY")
    assert resolve_leg_inputs(frozen, store, settings) == frozen


def test_live_json_retry_renders_another_root_without_reissuing(tmp_path, monkeypatch):
    import json

    from elliottwaver.cli import main
    from elliottwaver.errors import DataError
    from elliottwaver.visualization.brief_formatter import read_brief_report, read_issuance

    cfg = Settings(
        analysis={"engine_profile": "classical_v1"},
        cache={"directory": tmp_path / "cache"},
        output={"directory": tmp_path / "reports"},
    )
    source = next(inputs("000688.SH"))
    now = source.as_of

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(main, "fetch_bundle", lambda *a, **k: source)
    for module in ("cli.main", "brief", "visualization.brief_formatter"):
        monkeypatch.setattr(f"elliottwaver.{module}.datetime", Clock)

    def issue(root, formats):
        return main._run_brief_core(
            "000688.SH",
            settings=cfg,
            timeframe="1d",
            output_dir=root,
            format=formats,
            weekly=False,
            window_check=False,
        )

    first, path = issue(tmp_path / "batch", "json")
    assert first.brief.leg_review and not (path / "index.html").exists()
    original = (path / "issuance.json").read_bytes()
    after, copy = issue(tmp_path / "single", "html,md")
    assert copy.is_relative_to(tmp_path / "single") and copy != path
    assert (copy / "index.html").exists() and (copy / "report.md").exists()
    assert read_brief_report(copy)[0] == after.brief == first.brief
    assert (copy / "issuance.json").read_bytes() == original
    assert read_issuance(copy, after.brief) == read_issuance(path, first.brief)
    assert issue(tmp_path / "single", "html,md")[1] == copy
    _, markdown = issue(tmp_path / "batch", "md")
    assert (markdown / "report.md").is_file() and not (markdown / "index.html").exists()
    assert (markdown / "issuance.json").read_bytes() == original
    assert not (path / "index.html").exists()
    history = HistoryStore(cfg.cache.directory)
    assert [row["report_path"] for row in history.query(first.brief.symbol)] == [str(path)]
    manifest = copy / "manifest.json"
    changed = json.loads(manifest.read_bytes())
    changed["issued_manifest"]["files"]["daily.json"] = "f" * 64
    manifest.write_text(json.dumps(changed))
    with pytest.raises(DataError, match="presentation differs"):
        read_brief_report(copy)


def test_unreadable_batch_does_not_block_expiry_or_homepage_refresh(tmp_path, capsys):
    from elliottwaver.cli.watchlists import Selection

    root = tmp_path / "reports"
    archive = Archive(root)
    sel = Selection(
        identity="default",
        title="test",
        inputs=["SPX"],
        origins={"SPX": ["SPX"]},
        errors={},
        groups={},
    )
    batches = []
    for day in (1, 2, 3):
        at = datetime(2025, 9, day, tzinfo=UTC)
        row = project(Task("SPX", at, periods={"1d": Period("FAILED", 3, "test")}), sel)
        b = assemble(sel, [row], at, "LIVE", "test")
        archive.install(b)
        batches.append(b)
    old, valid, broken = batches
    (archive.folder(broken.run_id) / "manifest.json").unlink()
    assert archive.expire(lambda b, stamp: b.run_id != valid.run_id) == [old.run_id]
    assert broken.run_id in capsys.readouterr().err
    assert archive.folder(broken.run_id).is_dir()
    assert not archive.folder(old.run_id).exists()
    page = (root / "index.html").read_text()
    assert valid.run_id in page and broken.run_id not in page
