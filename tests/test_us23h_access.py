import json
from datetime import UTC, date, datetime, timedelta

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from elliottwaver.cli.main import app
from elliottwaver.config import Settings
from elliottwaver.data import us_session_access as access
from elliottwaver.data import workflow
from elliottwaver.data.router import route_symbol
from elliottwaver.errors import DataError, InputError
from elliottwaver.schemas.market import AnalysisRequest
from elliottwaver.util import package_source_digest

NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
ACCOUNT_A = "a" * 64
ACCOUNT_B = "b" * 64


def qualification(*, account=ACCOUNT_A, package=None, audited=NOW, sealed=None, delay=20):
    return access.USSessionQualification(
        symbol="SPY",
        instrument_id="alpaca:spy-listing",
        account_binding=account,
        nominal_delay_minutes=delay,
        access="DELAYED_SIP" if delay >= 15 else "REALTIME_SIP",
        verified_day=date(2026, 12, 21),
        day_close_at=audited - timedelta(minutes=25),
        sealed_at=sealed or audited - timedelta(days=5),
        audited_at=audited,
        seal_id="c" * 64,
        audit_digest="d" * 64,
        package_sha256=package or package_source_digest(),
        witness_snapshot_ids=("e" * 64,),
    )


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(access, "current_alpaca_account", lambda: ACCOUNT_A)
    return Settings(
        cache={"directory": tmp_path / "cache"}, output={"directory": tmp_path / "reports"}
    )


def select(settings, *, symbol="SPY", mode=None, feed=None, at=NOW, purpose="issue"):
    return access.select_us_session(
        route_symbol(symbol), settings, mode, feed, now=at, purpose=purpose
    )


def test_real_time_clock_is_matched_by_asset_account_package_and_config(settings, monkeypatch):
    settings = settings.model_copy(
        update={"data": settings.data.model_copy(update={"us_realtime_sip_delay_minutes": 0})}
    )
    before = select(settings, mode="exchange-23h", purpose="capture")
    assert before.qualification is None
    assert settings.data.sip_clock().nominal_delay_minutes == 20

    proof = qualification(delay=0)
    access.install_qualification(settings.cache.directory, proof, now=NOW)
    manual = select(settings, mode="exchange-23h", purpose="capture")
    automatic = select(settings)
    assert manual.qualification == automatic.qualification == proof
    assert automatic.qualification.clock.nominal_delay_minutes == 0
    assert manual.instrument.instrument_id == proof.instrument_id
    assert select(settings, mode="exchange-23h", purpose="replay").qualification is None
    assert select(settings, symbol="QQQ", mode="exchange-23h").qualification is None

    changed = settings.model_copy(
        update={"data": settings.data.model_copy(update={"us_realtime_sip_delay_minutes": 1})}
    )
    assert select(changed, mode="exchange-23h").qualification is None
    monkeypatch.setattr(access, "current_alpaca_account", lambda: ACCOUNT_B)
    assert select(settings, mode="exchange-23h").qualification is None


def test_fresh_auto_admits_only_the_qualified_listing_account_feed_and_version(
    settings, monkeypatch
):
    root = settings.cache.directory
    assert (
        settings.data.us_session == "auto"
        and select(settings).instrument.us_equity_calendar is None
    )
    assert not root.exists()  # A check does not enroll or initialize a workspace.
    access.install_qualification(root, qualification(), now=NOW)
    scoped = select(settings)
    assert scoped.automatic and scoped.first_adoption
    assert (
        scoped.instrument.instrument_id == "alpaca:spy-listing"
        and scoped.instrument.identity_verified
    )
    assert select(settings, symbol="QQQ").instrument.us_equity_calendar is None
    assert select(settings, mode="regular").instrument.us_equity_calendar is None
    assert select(settings, feed="iex").instrument.us_equity_calendar is None
    assert select(settings, at=NOW - timedelta(minutes=1)).instrument.us_equity_calendar is None
    assert not access.access_ledger(root, "SPY").adopted
    monkeypatch.setattr(access, "current_alpaca_account", lambda: ACCOUNT_B)
    assert select(settings).instrument.us_equity_calendar is None
    monkeypatch.setattr(access, "current_alpaca_account", lambda: ACCOUNT_A)
    monkeypatch.setattr(access, "package_source_digest", lambda: "f" * 64)
    assert select(settings).instrument.us_equity_calendar is None


def test_existing_archive_waits_for_adoption_then_missing_credentials_do_not_fallback(
    settings, monkeypatch
):
    root = settings.cache.directory
    archive = settings.output.directory / "SPY" / "archive" / "brief" / "old" / "manifest.json"
    archive.parent.mkdir(parents=True)
    archive.write_text('{"legacy_fixture":true}')
    access.install_qualification(root, qualification(), now=NOW)
    assert select(settings).instrument.us_equity_calendar is None
    access.adopt_series(settings, "SPY", now=NOW)
    assert select(settings).instrument.us_equity_calendar == access.PROFILE
    assert not select(settings).first_adoption
    monkeypatch.setattr(access, "current_alpaca_account", lambda: None)
    with pytest.raises(DataError, match="不回退"):
        select(settings)
    assert select(settings, purpose="history").instrument.us_equity_calendar == access.PROFILE
    assert select(settings, mode="regular").instrument.us_equity_calendar is None
    assert archive.read_text() == '{"legacy_fixture":true}'


def test_withdrawal_blocks_both_auto_and_explicit_issuance_but_not_history_or_capture(settings):
    root = settings.cache.directory
    proof = qualification()
    access.install_qualification(root, proof, now=NOW)
    access.adopt_series(settings, "SPY", now=NOW)
    stopped = NOW + timedelta(hours=1)
    access.withdraw_series(root, "spy", "供应商凭证待核", now=stopped)
    for mode in ("auto", "exchange-23h"):
        with pytest.raises(DataError, match="US_23H_SOURCE_WITHDRAWN"):
            select(settings, mode=mode, at=stopped)
    assert (
        select(settings, purpose="history", at=stopped).instrument.us_equity_calendar
        == access.PROFILE
    )
    assert (
        select(
            settings, purpose="capture", mode="exchange-23h", at=stopped
        ).instrument.us_equity_calendar
        == access.PROFILE
    )
    with pytest.raises(InputError, match="撤回后"):
        access.install_qualification(root, proof, now=stopped)
    restored = stopped + timedelta(days=7)
    access.install_qualification(
        root, qualification(sealed=stopped + timedelta(seconds=1), audited=restored), now=restored
    )
    assert select(settings, at=restored).instrument.us_equity_calendar == access.PROFILE
    assert [item.action for item in access.access_ledger(root, "SPY").changes] == [
        "QUALIFIED",
        "ADOPTED",
        "WITHDRAWN",
        "QUALIFIED",
    ]


def test_fetch_routes_exact_identity_and_default_never_uses_another_account(settings, monkeypatch):
    access.install_qualification(settings.cache.directory, qualification(), now=NOW)
    request = AnalysisRequest(symbol="SPY", timeframe="15m", as_of=NOW)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(workflow, "datetime", Clock)
    monkeypatch.setattr(
        workflow, "fetch_extended_equity", lambda req, cfg, instrument, **kw: instrument
    )
    resolved = workflow.fetch_bundle(request, settings)
    assert resolved.identity_verified and resolved.instrument_id == "alpaca:spy-listing"
    access.adopt_series(settings, "SPY", now=NOW)
    monkeypatch.setattr(access, "current_alpaca_account", lambda: ACCOUNT_B)
    with pytest.raises(DataError, match="US_23H_SERIES_PAUSED"):
        workflow.fetch_bundle(request, settings)


def test_account_binding_differs_after_key_or_secret_rotation_without_serializing_credentials():
    key = SecretStr("testing-key")
    secret = SecretStr("testing-secret")
    fingerprint = access.alpaca_account_binding(key, secret)
    assert len(fingerprint) == 64
    assert all(
        value not in fingerprint for value in (key.get_secret_value(), secret.get_secret_value())
    )
    assert fingerprint != access.alpaca_account_binding(SecretStr("other-key"), secret)
    assert fingerprint != access.alpaca_account_binding(key, SecretStr("other-secret"))


def test_status_shows_claim_and_rejects_tampered_access_certificate(
    settings, tmp_path, monkeypatch
):
    import elliottwaver.cli.main as cli

    access.install_qualification(settings.cache.directory, qualification(), now=NOW)
    monkeypatch.setattr(cli, "load_settings", lambda _path: settings)
    found = CliRunner().invoke(app, ["us23h", "status", "SPY"])
    assert found.exit_code == 0 and json.loads(found.output)["state"] == "QUALIFIED"
    assert ACCOUNT_A not in found.output
    (path,) = tuple((settings.cache.directory / "us23h-access").glob("*.json"))
    bad = json.loads(path.read_text())
    bad["ledger"]["changes"][0]["evidence"]["account_binding"] = ACCOUNT_B
    path.write_text(json.dumps(bad))
    with pytest.raises(DataError, match="US_23H_ACCESS_UNVERIFIED"):
        select(settings)
