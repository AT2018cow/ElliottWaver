"""Isolated report lifetime, presentation, and comparison tests."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from elliottwaver.brief import build_brief
from elliottwaver.cli.main import US_EXCHANGE_HOURS_PROFILE, app
from elliottwaver.config import Settings
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError
from elliottwaver.history import HistoryStore
from elliottwaver.retention import cleanup, window_start
from elliottwaver.schemas.market import AnalysisRequest, ContinuousCalendar
from elliottwaver.visualization.brief_charts import export_charts
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

MONDAY = datetime(2026, 1, 5, 15, tzinfo=UTC)


def files(root):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def issuing(bundle, tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return MONDAY.astimezone(tz)

    monkeypatch.setattr("elliottwaver.brief.datetime", Clock)
    cfg = Settings(
        cache={"directory": tmp_path / "cache"}, output={"directory": tmp_path / "reports"}
    )
    run = build_brief(
        AnalysisRequest(symbol="AAPL", as_of=bundle.as_of),
        bundle,
        cfg,
        include_weekly=False,
        check_windows=False,
    )
    return run, cfg


def test_light_chart_and_json_are_one_decision(issuing):
    run, cfg = issuing
    root = cfg.output.directory
    bare = publish_brief(run, root, formats=(), clock=lambda: MONDAY)
    path = publish_brief(run, root, clock=lambda: MONDAY)
    full = publish_brief(run, root, renderer="svg", clock=lambda: MONDAY)
    assert len({bare, path, full}) == 3
    assert all(read_brief_report(p)[0] == run.brief for p in (bare, path, full))
    body = (path / "index.html").read_text()
    assert "reports chart" in body and "daily.html" not in body and "plotly.js" not in body.lower()
    assert not (path / "daily.html").exists()
    store = SnapshotStore(cfg.cache.directory)
    before = files(path)
    with pytest.raises(DataError, match="主周期"):
        export_charts(path, store, "svg")
    store.save(run.prepared)
    original = export_charts(full, store)
    assert original == (full / "daily.html",)
    copy = export_charts(path, store, "svg")
    first = copy[0].stat().st_ino
    assert export_charts(path, store, "svg") == copy and copy[0].stat().st_ino == first
    assert copy[0].read_bytes() == original[0].read_bytes()
    copy[0].unlink()
    assert files(path) == before and read_brief_report(path)[0] == run.brief
    original[0].unlink()
    with pytest.raises(DataError):
        export_charts(full, store)
    (path / "issuance.json").write_text("{}")
    with pytest.raises(DataError):
        export_charts(path, store)


@pytest.mark.parametrize("flag", ["--charts", "--open", "--renderer=svg"])
def test_chart_json_conflict_is_pre_fetch(flag, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("elliottwaver.cli.main.fetch_bundle", lambda *a, **kw: pytest.fail("fetch"))
    r = CliRunner().invoke(app, ["brief", "SPX", flag, "--format", "json"])
    assert r.exit_code and "图表需要 HTML" in r.output


def test_window_counts_openings_not_local_dates():
    spx = route_symbol("SPX")
    cn = route_symbol("000001.SH")
    # Monday before US open, after Shanghai open. Jan 1 holiday and weekend do not count.
    at = datetime(2026, 1, 12, 7, tzinfo=UTC)
    assert window_start(spx, at) == datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    assert window_start(cn, at) == datetime(2026, 1, 6, 1, 30, tzinfo=UTC)
    assert window_start(spx, MONDAY) == datetime(2025, 12, 29, 14, 30, tzinfo=UTC)
    assert window_start(spx, at.replace(hour=14, minute=30)) == datetime(
        2026, 1, 6, 14, 30, tzinfo=UTC
    )
    continuous = spx.model_copy(
        update={"continuous_calendar": ContinuousCalendar(day_start_utc_hour=16)}
    )
    assert window_start(continuous, at) == datetime(2026, 1, 7, 16, tzinfo=UTC)
    extended = route_symbol("SPY").model_copy(
        update={"us_equity_calendar": US_EXCHANGE_HOURS_PROFILE}
    )
    assert window_start(extended, datetime(2026, 12, 21, 2, tzinfo=UTC)) == datetime(
        2026, 12, 15, 2, tzinfo=UTC
    )


def test_day_six_only_registered_operational_and_chart_expire(issuing):
    run, cfg = issuing
    root = cfg.output.directory
    store = SnapshotStore(cfg.cache.directory)
    store.save(run.prepared)
    history = HistoryStore(cfg.cache.directory)
    a = publish_brief(run, root, clock=lambda: MONDAY)
    b = publish_brief(run, root, formats=("md",), issued_from=a)
    history.register(run.brief, a, request_key="retry")
    copies = export_charts(a, store, "svg")
    extra = root / "research" / "archive" / "brief" / "unrelated"
    extra.mkdir(parents=True)
    (extra / "sample").write_text("do not touch")
    before = files(root)
    sixth = datetime(2026, 1, 12, 14, 30, tzinfo=UTC)
    assert cleanup(root, cfg, sixth - timedelta(seconds=1)) == []
    off = Settings(output={"retention": {"enabled": False}})
    assert cleanup(root, off, sixth) == []
    assert before == files(root)
    assert set(cleanup(root, cfg, sixth)) == {a, b}
    assert not any(p.exists() for p in (*copies, a, b))
    assert (extra / "sample").read_text() == "do not touch"
    assert history.lookup_issuance("retry") == (a, run.brief.brief_digest)
    row = history.by_digest(run.brief.brief_digest)
    assert history.load(row) == run.brief and row["expired"]
    assert cleanup(root, cfg, sixth + timedelta(days=50)) == []


def test_wrong_manifest_declared_light_is_rejected(issuing):
    run, cfg = issuing
    path = publish_brief(run, cfg.output.directory, clock=lambda: MONDAY)
    m = path / "manifest.json"
    obj = json.loads(m.read_bytes())
    obj["presentation"]["charts"] = True
    m.write_text(json.dumps(obj))
    with pytest.raises(DataError, match="presentation"):
        read_brief_report(path)


def test_shared_reports_require_the_owning_history_before_expiry(issuing, tmp_path, capsys):
    run, cfg = issuing
    root = cfg.output.directory
    owner = HistoryStore(cfg.cache.directory)
    other = Settings(cache={"directory": tmp_path / "other"})
    path = publish_brief(run, root, clock=lambda: MONDAY)
    owner.register(run.brief, path)
    now = MONDAY + timedelta(days=9)
    assert cleanup(root, other, now) == []
    assert "未登记" in capsys.readouterr().err
    assert path.is_dir()
    assert HistoryStore(other.cache.directory).by_digest(run.brief.brief_digest) is None
    assert owner.load(owner.by_digest(run.brief.brief_digest)) == run.brief
    assert cleanup(root, cfg, now) == [path]
    assert owner.load(owner.by_digest(run.brief.brief_digest)) == run.brief


@pytest.mark.parametrize("partial", [False, True])
def test_interrupted_removal_never_hides_the_committed_decision(issuing, monkeypatch, partial):
    import shutil

    from elliottwaver.decision_records import business_receipt

    run, cfg = issuing
    root = cfg.output.directory
    history = HistoryStore(cfg.cache.directory)
    path = publish_brief(run, root, clock=lambda: MONDAY)
    history.register(run.brief, path)
    sixth = datetime(2026, 1, 12, 14, 30, tzinfo=UTC)
    stopped = []

    def interrupt(folder):
        stopped.append(folder)
        if partial:
            (folder / "daily.json").unlink()
        raise KeyboardInterrupt

    with monkeypatch.context() as ctx:
        ctx.setattr(shutil, "rmtree", interrupt)
        with pytest.raises(KeyboardInterrupt):
            cleanup(root, cfg, sixth)
    assert not path.exists() and stopped[0].exists()
    row = history.by_digest(run.brief.brief_digest)
    assert history.load(row) == run.brief and row["expired"]
    assert business_receipt(history.root, path, run.brief) == MONDAY
    foreign = Settings(cache={"directory": root / "other-cache"})
    assert cleanup(root, foreign, sixth) == [] and stopped[0].exists()
    assert cleanup(root, cfg, sixth) == [path]
    assert not stopped[0].exists()
    assert cleanup(root, cfg, sixth) == []
    assert history.load(row) == run.brief
