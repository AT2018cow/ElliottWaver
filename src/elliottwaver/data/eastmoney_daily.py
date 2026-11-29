"""Native CN index daily bars for side-by-side source verification."""

from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import requests
from pydantic import ValidationError

from elliottwaver.config import DataConfig
from elliottwaver.data.calendar import bar_window, latest_analyzable, load_calendar
from elliottwaver.data.daily_readiness import DailyBarUnavailable, DailyReadiness
from elliottwaver.data.quality import normalize_bars
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.market import Bar, Instrument, MarketDataBundle, Provenance
from elliottwaver.util import digest

FEED = "eastmoney-index"
PARSER = "eastmoney-index-native-daily-v1"
URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
MARKET_IDS = {"SH": 1, "SZ": 0}


class EastmoneyDailyProvider:
    def __init__(self, config: DataConfig, *, get=None):
        self.config = config
        self.get = get or requests.get

    def fetch(
        self, instrument: Instrument, start: date, end: date, as_of: datetime, timeframe="1d"
    ) -> MarketDataBundle:
        market_id = MARKET_IDS.get(instrument.exchange)
        if (
            timeframe != "1d"
            or instrument.market != "CN"
            or instrument.asset_type != "INDEX"
            or market_id is None
        ):
            raise DataError("Eastmoney daily comparison supports SH/SZ indices only")
        calendar = load_calendar(instrument, start, end)
        buffer = self.config.delayed_access_buffer_minutes
        target = latest_analyzable(calendar, instrument, as_of, buffer, through=end)
        windows = {
            session.date: bar_window(session, "CN", buffer)
            for session in calendar.sessions
            if start <= session.date <= target
        }
        if not windows:
            raise DataError("No eligible Eastmoney daily sessions in the requested window")
        code = instrument.canonical_symbol.partition(".")[0]
        try:
            response = self.get(
                URL,
                params={
                    "secid": f"{market_id}.{code}",
                    "klt": "101",
                    "fqt": "0",
                    "beg": start.strftime("%Y%m%d"),
                    "end": target.strftime("%Y%m%d"),
                    "lmt": str(len(windows)),
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57",
                },
                timeout=min(
                    self.config.request_timeout_seconds, self.config.total_fetch_deadline_seconds
                ),
            )
            observed = datetime.now(UTC)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise SourceError(f"Eastmoney daily retrieval failed ({type(exc).__name__})") from exc
        try:
            data = response.json()["data"]
            if (
                data["code"] != code
                or type(data["market"]) is not int
                or data["market"] != market_id
            ):
                raise DataError("Eastmoney daily response identifies a different security")
            name = data["name"]
            decimals = data["decimal"]
            lines = data["klines"]
            if (
                not isinstance(name, str)
                or not name.strip()
                or type(decimals) is not int
                or not 0 <= decimals <= 6
                or not isinstance(lines, list)
            ):
                raise ValueError("invalid index metadata")
            quote_grid = Decimal(1).scaleb(-decimals)
            bars = []
            for line in lines:
                day_text, opened, closed, high, low, volume, amount = line.split(",")
                day = date.fromisoformat(day_text)
                if day not in windows:
                    raise ValueError("response included an out-of-window or non-session row")
                prices = tuple(map(Decimal, (opened, closed, high, low)))
                if any(not p.is_finite() or p % quote_grid for p in prices):
                    raise ValueError("response price does not use the declared precision")
                begin, finish, eligible = windows[day]
                if eligible > min(as_of, observed):
                    raise ValueError("response included a bar before its eligible time")
                bars.append(
                    Bar(
                        start_at=begin,
                        end_at=finish,
                        session_date=day,
                        open=prices[0],
                        close=prices[1],
                        high=prices[2],
                        low=prices[3],
                        volume=volume,
                        amount=amount,
                        observed_at=observed,
                        available_at=eligible,
                        source_revision=digest([PARSER, instrument.canonical_symbol, line]),
                    )
                )
            raw = normalize_bars(bars)
        except (
            AttributeError,
            KeyError,
            TypeError,
            InvalidOperation,
            ValidationError,
            ValueError,
        ) as exc:
            raise DataError("Eastmoney daily response did not contain valid native OHLC") from exc
        if not raw:
            raise DailyBarUnavailable(
                DailyReadiness(
                    "MISSING_SESSION",
                    FEED,
                    target,
                    windows[target][2],
                    instrument.timezone,
                    observed_at=observed,
                )
            )
        basis = raw[-1].session_date
        bundle = MarketDataBundle(
            instrument=instrument.model_copy(update={"identity_verified": True, "name": name}),
            as_of=as_of,
            timeframe="1d",
            bars=raw,
            raw_bars=raw,
            sessions=calendar.dates,
            provenance=Provenance(
                provider=FEED,
                feed=FEED,
                adjustment="none",
                basis_date=basis,
                price_coordinate_id=digest([FEED, instrument.canonical_symbol, "none"]),
                session_profile="cn_exchange_session",
                calendar_version=calendar.version,
                parser_version=PARSER,
                source_timeframe="1d",
                aggregation="none",
                coverage_start=raw[0].session_date,
                coverage_end=raw[-1].session_date,
                asset_id=f"{market_id}.{code}",
                fetched_at=observed,
                requested_start=start,
                requested_end=end,
                volume_unit="index_volume",
                amount_currency="CNY",
                volume_comparable=False,
                warnings=(f"EASTMONEY_NATIVE_DECIMALS:{decimals}",),
            ),
        )
        if basis != target:
            raise DailyBarUnavailable(
                DailyReadiness(
                    "MISSING_SESSION",
                    FEED,
                    target,
                    windows[target][2],
                    instrument.timezone,
                    basis,
                    observed,
                ),
                partial=bundle,
            )
        return bundle
