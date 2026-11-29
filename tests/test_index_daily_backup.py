import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from elliottwaver import brief as brief_module
from elliottwaver.brief import build_brief
from elliottwaver.config import Settings
from elliottwaver.data import index_daily_backup as backup
from elliottwaver.data import workflow
from elliottwaver.data.calendar import bar_window, load_calendar
from elliottwaver.data.daily_readiness import DailyBarUnavailable, DailyReadiness, DailySourceFailed
from elliottwaver.data.eastmoney_daily import FEED, PARSER
from elliottwaver.data.index_daily_evidence import (
    CAPTURE_CALENDAR_LOOKBACK_DAYS,
    POLICY,
    PRIMARY_FEED,
)
from elliottwaver.data.router import route_symbol
from elliottwaver.data.snapshots import SnapshotStore
from elliottwaver.errors import DataError, SourceError
from elliottwaver.history import HistoryStore
from elliottwaver.schemas.market import AnalysisRequest, Bar, MarketDataBundle, Provenance
from elliottwaver.util import canonical_json, digest
from elliottwaver.visualization.brief_formatter import publish_brief, read_brief_report

SYMBOL = "000688.SH"
WINDOW_START = date(2024, 4, 4)
PRIOR = date(2024, 4, 19)
TODAY = date(2024, 4, 22)
PRIOR_CUTOFF = datetime(2024, 4, 19, 7, 30, tzinfo=UTC)
TODAY_CUTOFF = datetime(2024, 4, 22, 7, 30, tzinfo=UTC)
SECOND = timedelta(seconds=1)


@dataclass
class Harness:
    path: Path
    settings: Settings
    now: datetime = TODAY_CUTOFF
    primary: str = "missing"
    candidate: str = "good"
    candidate_calls: int = 0
    primary_calls: int = 0

    def fetch_main(self, request=None):
        request = request or AnalysisRequest(symbol=SYMBOL, as_of=self.now)
        return workflow.fetch_bundle(
            request, self.settings, provider=SimpleNamespace(fetch=self.fetch_primary)
        )

    def fetch_primary(self, instrument, start, end, as_of, *, timeframe="1d"):
        self.primary_calls += 1
        self.now += SECOND
        eligible = bar_window(load_calendar(instrument, end, end).session(end), "CN")[2]
        if self.primary in {"timeout", "identity"}:
            raise DailySourceFailed(
                DailyReadiness("SOURCE_FAILED", PRIMARY_FEED, end, eligible, instrument.timezone),
                SourceError(f"fixture {self.primary}"),
                retryable=self.primary == "timeout",
            )
        if self.primary == "good":
            return _native(PRIMARY_FEED, start, end, as_of, self.now)
        assert timeframe == "1d"
        partial = _native(PRIMARY_FEED, start, end, as_of, self.now, last=min(PRIOR, end))
        if self.primary == "conflict":
            partial = _rewrite_bar(partial, len(partial.bars) - 1, 1)
        raise DailyBarUnavailable(
            DailyReadiness(
                "MISSING_SESSION",
                PRIMARY_FEED,
                end,
                eligible,
                instrument.timezone,
                latest_session=partial.raw_bars[-1].session_date,
                observed_at=self.now,
            ),
            partial=partial,
        )

    def fetch_candidate(self, instrument, start, end, as_of):
        self.candidate_calls += 1
        self.now += SECOND if self.candidate != "late" else 10 * SECOND
        data = _native(FEED, start, end, as_of, self.now)
        if self.candidate == "wick":
            index = next(i for i, b in enumerate(data.bars) if b.session_date == PRIOR)
            return _rewrite_bar(data, index, 1)
        if self.candidate == "hole":
            rows = data.raw_bars[:4] + data.raw_bars[5:]
            return data.model_copy(update={"bars": rows, "raw_bars": rows})
        return data


def _native(feed, start, end, as_of, received, *, last=None):
    index = route_symbol(SYMBOL).model_copy(update={"identity_verified": True})
    calendar = load_calendar(index, start, end)
    rows = []
    for session in calendar.sessions:
        if start <= session.date <= (last or end):
            opened, closed, eligible = bar_window(session, "CN")
            point = 100 + session.date.toordinal() % 12
            shift = 0.005 if feed == PRIMARY_FEED else 0
            rows.append(
                Bar(
                    start_at=opened,
                    end_at=closed,
                    available_at=eligible,
                    observed_at=received,
                    session_date=session.date,
                    open=point + shift,
                    high=point + 2 + shift,
                    low=point - 1 + shift,
                    close=point + 1 + shift,
                    volume=1000,
                    source_revision=feed,
                )
            )
    return MarketDataBundle(
        instrument=index,
        bars=tuple(rows),
        raw_bars=tuple(rows),
        sessions=calendar.dates,
        as_of=as_of,
        provenance=Provenance(
            provider=feed,
            feed=feed,
            adjustment="none",
            price_coordinate_id=feed,
            basis_date=rows[-1].session_date,
            fetched_at=received,
            requested_start=start,
            requested_end=end,
            session_profile="cn_exchange_session",
            calendar_version=calendar.version,
            parser_version=PARSER if feed == FEED else "sina-test",
            source_timeframe="1d",
            aggregation="none",
            asset_id="1.000688" if feed == FEED else "",
            warnings=("EASTMONEY_NATIVE_DECIMALS:2",) if feed == FEED else (),
        ),
    )


def _rewrite_bar(bundle, index, high_delta):
    rows = list(bundle.raw_bars)
    rows[index] = rows[index].model_copy(update={"high": rows[index].high + high_delta})
    return bundle.model_copy(update={"bars": tuple(rows), "raw_bars": tuple(rows)})


def _write_receipt(path, doc):
    doc.pop("receipt_sha256", None)
    path.write_text(canonical_json({**doc, "receipt_sha256": digest(doc)}))


@pytest.fixture
def live(tmp_path, monkeypatch):
    path = tmp_path / "capture" / "capture.json"
    settings = Settings(
        analysis={"history_years": 1},
        cache={"directory": tmp_path / "working"},
        data={"cn_index_daily_backup_evidence": {SYMBOL: path}},
    )
    h = Harness(path, settings)
    originals = SnapshotStore(path.parent / "source")
    responses = {}
    for tick, feed in enumerate((PRIMARY_FEED, FEED)):
        started = PRIOR_CUTOFF + (1 + tick * 3) * SECOND
        observed = started + SECOND
        bundle = _native(feed, WINDOW_START, PRIOR, PRIOR_CUTOFF, observed)
        responses[feed] = dict(
            state="RECEIVED",
            started_at=started,
            finished_at=observed + SECOND,
            observed_at=observed,
            latest_session=PRIOR,
            last_bar_id=bundle.raw_bars[-1].bar_id,
            snapshot_id=originals.save(bundle),
        )
    _write_receipt(
        path,
        dict(
            schema_version="1.0",
            policy=POLICY,
            source_sha256="a" * 64,
            state="OBSERVED_NORMAL_PAIR",
            symbol=SYMBOL,
            exchange="SH",
            timezone="Asia/Shanghai",
            start=WINDOW_START,
            target=PRIOR,
            calendar_version=load_calendar(
                bundle.instrument, PRIOR - timedelta(days=CAPTURE_CALENDAR_LOOKBACK_DAYS), PRIOR
            ).version,
            buffer_minutes=20,
            eligible_at=datetime(2024, 4, 19, 7, 20, tzinfo=UTC),
            market_cutoff=PRIOR_CUTOFF,
            evidence_cutoff=PRIOR_CUTOFF + 7 * SECOND,
            comparison={"sessions": [b.session_date for b in bundle.bars], "max_delta": "0.005"},
            responses=responses,
            issue=None,
        ),
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return h.now.astimezone(tz)

    for module in (workflow, backup, brief_module):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(
        backup, "EastmoneyDailyProvider", lambda _: SimpleNamespace(fetch=h.fetch_candidate)
    )
    return h


def test_missed_tail_uses_independent_snapshot_then_main_resumes(live):
    selected = live.fetch_main()
    store = SnapshotStore(live.settings.cache.directory)
    audit = selected.provenance.daily_fallback
    assert audit is not None and audit.primary_status == "MISSING_SESSION"
    assert audit.session == TODAY and audit.primary_latest_session == PRIOR
    assert audit.market_cutoff == TODAY_CUTOFF and audit.evidence_cutoff == live.now
    assert audit.comparison_end == PRIOR and audit.max_price_difference == 0.005
    assert audit.primary_partial_snapshot_id == audit.reference_snapshot_id
    original = store.load(audit.candidate_snapshot_id)
    assert original.raw_bars == selected.raw_bars and selected.bars == selected.raw_bars
    assert len({b.source_revision for b in selected.raw_bars}) == 1
    assert store.load(selected.snapshot_id) == selected
    assert (store.root / "index-daily-basis" / f"{audit.qualification_sha256}.json").is_file()
    live.primary = "good"
    restored = live.fetch_main()
    assert restored.provenance.feed == PRIMARY_FEED
    assert restored.provenance.daily_fallback is None
    assert live.candidate_calls == 1 and live.primary_calls == 2
    assert live.fetch_main().provenance.feed == PRIMARY_FEED
    assert live.primary_calls == 2


@pytest.mark.parametrize("days_earlier,seconds_earlier", [(3, 0), (0, 1), (0, 0)])
def test_daily_backup_respects_the_explicit_bar_end(live, days_earlier, seconds_earlier):
    index = route_symbol(SYMBOL)
    target_end = bar_window(load_calendar(index, TODAY, TODAY).session(TODAY), "CN")[1]
    request = AnalysisRequest(
        symbol=SYMBOL,
        as_of=live.now,
        bar_end_at=target_end - timedelta(days=days_earlier, seconds=seconds_earlier),
    )
    if days_earlier or seconds_earlier:
        with pytest.raises(DailyBarUnavailable):
            live.fetch_main(request)
        assert live.candidate_calls == 0
    else:
        assert live.fetch_main(request).provenance.daily_fallback.session == TODAY
        assert live.candidate_calls == 1


def test_retryable_failure_can_use_a_verified_reference_but_identity_error_cannot(live):
    live.primary = "timeout"
    audit = live.fetch_main().provenance.daily_fallback
    assert audit is not None and audit.primary_status == "RETRYABLE_SOURCE_FAILURE"
    assert audit.primary_received_at is None and audit.primary_partial_snapshot_id is None
    live.primary = "identity"
    with pytest.raises(DailySourceFailed, match="fixture identity"):
        live.fetch_main()
    assert live.candidate_calls == 1


@pytest.mark.parametrize("mode", ["FROZEN_DATA_REPLAY", "before-check", "no-approval"])
def test_replay_normal_waiting_and_default_do_not_query_backup(live, mode):
    live.primary = "timeout"
    if mode == "before-check":
        live.now = TODAY_CUTOFF - timedelta(minutes=11)
    if mode == "no-approval":
        live.settings = live.settings.model_copy(update={"data": Settings().data})
    request = AnalysisRequest(
        symbol=SYMBOL, as_of=live.now, mode=mode if mode == "FROZEN_DATA_REPLAY" else "LIVE"
    )
    with pytest.raises(DailySourceFailed):
        live.fetch_main(request)
    assert live.candidate_calls == 0


@pytest.mark.parametrize("case", ["historical", "wrong-symbol", "receipt-order", "lost-snapshot"])
def test_bad_qualification_is_rejected_even_if_checksum_is_valid(live, case):
    record = json.loads(live.path.read_bytes())
    if case == "historical":
        record["state"] = "HISTORICAL_OVERLAP"
    elif case == "wrong-symbol":
        record["symbol"] = "000698.SH"
    elif case == "receipt-order":
        record["responses"][FEED]["observed_at"] = record["market_cutoff"]
    else:
        record["responses"][FEED]["snapshot_id"] = "e" * 64
    _write_receipt(live.path, record)
    with pytest.raises(DailyBarUnavailable, match="INDEX_DAILY_QUALIFICATION_UNVERIFIED"):
        live.fetch_main()
    assert live.candidate_calls == 0


@pytest.mark.parametrize(
    ("candidate", "code"),
    [
        ("wick", "INDEX_DAILY_PRICE_CONFLICT"),
        ("hole", "missing a required"),
        ("late", "BACKUP_TOO_LATE"),
    ],
)
def test_candidate_must_match_complete_prices_and_receipt_window(live, candidate, code):
    live.candidate = candidate
    request = AnalysisRequest(symbol=SYMBOL, as_of=live.now, evidence_as_of=live.now + 4 * SECOND)
    with pytest.raises(DailyBarUnavailable, match=code):
        live.fetch_main(request)
    assert live.candidate_calls == 1


def test_partial_primary_conflict_overrides_older_qualification(live):
    live.primary = "conflict"
    with pytest.raises(DailyBarUnavailable, match="INDEX_DAILY_PRICE_CONFLICT"):
        live.fetch_main()


def test_archive_marks_backup_and_history_keeps_sources_in_separate_tracks(live, tmp_path):
    history = HistoryStore(live.settings.cache.directory)

    def publish(request, source):
        run = build_brief(request, source, live.settings, include_weekly=False, check_windows=False)
        output = publish_brief(run, tmp_path / "reports", ("md",), clock=lambda: live.now)
        checked, _ = read_brief_report(output)
        history.register(checked, output)
        return checked, output

    old_request = AnalysisRequest(symbol=SYMBOL, as_of=PRIOR_CUTOFF)
    live.now = PRIOR_CUTOFF + 10 * SECOND
    old, _ = publish(
        old_request, _native(PRIMARY_FEED, date(2023, 4, 19), PRIOR, PRIOR_CUTOFF, live.now)
    )
    live.now = TODAY_CUTOFF
    request = AnalysisRequest(symbol=SYMBOL, as_of=live.now)
    alternate, path = publish(request, live.fetch_main(request))
    assert alternate.feed == FEED and alternate.daily_fallback is not None
    assert "备用源，新浪缺少当日日线" in (path / "report.md").read_text()
    assert history.previous(alternate) is None
    live.primary = "good"
    request = AnalysisRequest(symbol=SYMBOL, as_of=live.now + SECOND)
    live.now = request.as_of
    back, _ = publish(request, live.fetch_main(request))
    assert history.previous(back)["brief_digest"] == old.brief_digest
    assert history.load(history.previous(back)).daily_fallback is None


def test_old_approval_beyond_previous_session_is_not_used(live):
    live.primary = "timeout"
    live.now += timedelta(days=1)
    with pytest.raises(DailySourceFailed, match="INDEX_DAILY_QUALIFICATION_STALE"):
        live.fetch_main()
    assert live.candidate_calls == 0


def test_qualification_cannot_be_used_before_it_was_observable(live):
    with pytest.raises(DataError, match="receipt cutoff does not apply"):
        backup.read_qualified_pair(
            live.path, route_symbol(SYMBOL), known_by=PRIOR_CUTOFF, buffer_minutes=20
        )
