"""Offline seal guards using independent, intentionally damaged evidence."""

import pytest

from scripts import verify_multi_index as verify


def test_bad_date_grid_rejected(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        verify, "source", lambda *args: (SimpleNamespace(instrument=None, raw_bars=[]), {})
    )
    monkeypatch.setattr(verify, "load_calendar", lambda *args: SimpleNamespace(dates=[]))
    with pytest.raises(ValueError, match="000688.SH"):
        verify.daily()


def test_duplicate_archive_prefix_rejected(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for suffix in ("first", "second"):
        directory = tmp_path / "reports/000688.SH/archive/brief" / ("2026-12-16_" + suffix)
        directory.mkdir(parents=True)
        (directory / "brief.json").write_text('{"brief_digest":"da93adbc964fd4"}')
    with pytest.raises(ValueError, match="too many"):
        verify.archives()


def test_missing_source_is_not_accepted(tmp_path):
    from elliottwaver.errors import ElliottWaverError

    with pytest.raises(ElliottWaverError):
        verify.source(tmp_path, "0" * 64)


@pytest.mark.parametrize("fault", ["gaps", "archive", "signal_end", "background_end", "deleted"])
def test_minutes_check_reopens_artifacts_and_rejects_mismatch(tmp_path, monkeypatch, fault):
    import json

    rows = []
    directory = tmp_path / "minutes"
    directory.mkdir()
    cases = {"cn-intraday": {}, "us-intraday": {}, "ndx-known-gap": {}}
    for name in cases:
        paths = {}
        for role in ("single", "batch"):
            path = directory / f"{name}-{role}"
            path.write_text("original")
            paths[role] = str(path.relative_to(tmp_path))
        rows.append(
            dict(
                case=name,
                paths=paths,
                length=10,
                gaps=0,
                archive="original",
                signal_end="12:45",
                background_end="12:30",
            )
        )

    def reopen(out, key, meta, batch, single):
        assert batch.read_text() == single.read_text()
        return dict(
            case=key,
            paths={role: f"minutes/{key}-{role}" for role in ("single", "batch")},
            length=10,
            gaps=0,
            archive=batch.read_text(),
            signal_end="12:45",
            background_end="12:30",
        )

    monkeypatch.setattr(verify, "minute_evidence", reopen)
    ledger = directory / "evidence.json"
    ledger.write_text(json.dumps(rows))
    verify.check_minutes(tmp_path, {"M3": cases})
    if fault == "deleted":
        (tmp_path / rows[0]["paths"]["single"]).unlink()
    else:
        rows[0][fault] = 6 if fault == "gaps" else "changed"
        ledger.write_text(json.dumps(rows))
    with pytest.raises((ValueError, FileNotFoundError)):
        verify.check_minutes(tmp_path, {"M3": cases})
