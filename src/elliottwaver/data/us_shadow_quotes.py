"""Decode a preserved Alpaca SIP latest-quote response without inventing size or time."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from elliottwaver.data.calendar import load_calendar, session_date_at
from elliottwaver.data.us_market_evidence import listing_sip
from elliottwaver.errors import DataError, SourceError
from elliottwaver.schemas.index_execution import USShadowObservation
from elliottwaver.schemas.market import Instrument
from elliottwaver.util import digest

SHARE_QUOTE_START = date(2025, 11, 3)
SIP_LATEST_DECODER = "alpaca-rest-sip-latest-shares-v1"


def _conservative_clock(text: str) -> datetime:
    # Python datetimes round down nanoseconds. The next microsecond is a safer
    # bound, so no source tick is placed before a simultaneous decision receipt.
    timestamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if timestamp.utcoffset() is None:
        raise ValueError("quote source timestamp must be timezone-aware")
    fraction = text.partition(".")[2].split("Z")[0].split("+")[0].split("-")[0]
    if len(fraction) > 6 and any(digit != "0" for digit in fraction[6:]):
        timestamp += timedelta(microseconds=1)
    return timestamp.astimezone(UTC)


def decode_sip_latest_quote(
    content: bytes, instrument: Instrument, received_at: datetime, *, requested_feed: str
) -> USShadowObservation:
    """Return a share-sized book point for the supported real SIP REST response only."""
    if (
        not instrument.us_equity_calendar
        or not instrument.identity_verified
        or requested_feed != "sip"
        or received_at.utcoffset() is None
    ):
        raise DataError("US_BOOK_SCOPE_UNVERIFIED: requires a known equity and the SIP endpoint")
    _, tape = listing_sip(instrument)
    try:
        payload = json.loads(content, parse_float=Decimal)
        quote = payload["quote"]
        if payload["symbol"] != instrument.provider_symbol or quote["z"] != tape:
            raise SourceError("US_BOOK_IDENTITY_MISMATCH: wrong symbol or listing tape")
        if payload["currency"] != "USD":
            raise SourceError("US_BOOK_CURRENCY_UNVERIFIED: expected USD")
        source_at = _conservative_clock(quote["t"])
        if source_at.astimezone(ZoneInfo(instrument.timezone)).date() < SHARE_QUOTE_START:
            raise SourceError("US_BOOK_SIZE_UNVERIFIED: historical round-lot input")
        day = session_date_at(instrument, source_at)
        session = load_calendar(instrument, day, day).session(day)
        phase = next((p.phase for p in session.phases if p.open_at <= source_at < p.close_at), None)
        if phase is None:
            raise SourceError("US_BOOK_OFF_SESSION: no verified source phase")
        condition = quote["c"]
        allowed = {"R", "Y"} if tape == "C" else {"R"}
        if (
            not isinstance(condition, list)
            or not 1 <= len(condition) <= 2
            or not all(isinstance(item, str) and item in allowed for item in condition)
        ):
            raise SourceError("US_BOOK_CONDITION_UNVERIFIED: no regular open quote evidence")
        bid_size, ask_size = quote["bs"], quote["as"]
        if type(bid_size) is not int or type(ask_size) is not int:
            raise ValueError("quote sizes must be integer shares")
        bid, ask = quote["bp"] or None, quote["ap"] or None
        if "Y" in condition and bid is not None and ask is not None:
            raise SourceError("US_BOOK_CONDITION_UNVERIFIED: a one-sided flag has two prices")
        return USShadowObservation(
            observation_id=digest([SIP_LATEST_DECODER, instrument.instrument_id, quote]),
            response_sha256=sha256(content).hexdigest(),
            source_at=source_at,
            observed_at=received_at,
            session=day,
            phase=phase,
            bid=bid,
            ask=ask,
            bid_size=bid_size,
            ask_size=ask_size,
            bid_venue=quote["bx"] if bid is not None else None,
            ask_venue=quote["ax"] if ask is not None else None,
        )
    except (KeyError, TypeError, ValueError, AttributeError, ValidationError) as exc:
        raise SourceError("US_BOOK_MALFORMED: no trustworthy quote in the response") from exc
