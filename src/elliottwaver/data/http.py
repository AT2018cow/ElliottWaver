"""Bounded REST requests with feed-independent authentication handling."""

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import requests

from elliottwaver.config import DataConfig
from elliottwaver.errors import SourceError


@dataclass(frozen=True, slots=True)
class HTTPPacket:
    status: int
    requested_at: datetime
    received_at: datetime
    content: bytes


class HTTPClient:
    def __init__(self, config: DataConfig, headers=None, session=None):
        self.config = config
        self.headers = headers or {}
        self.session = session or requests.Session()
        self.started = time.monotonic()
        self.last_request = 0.0

    def get_json(self, url: str, params=None):
        response, _, _ = self._get_response(url, params)
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError("Market-data source returned malformed JSON") from exc

    def get_packet(self, url: str, params=None, *, max_bytes: int = 64 * 1024) -> HTTPPacket:
        response, requested, received = self._get_response(url, params, packet=True)
        content = response.content
        if len(content) > max_bytes:
            raise SourceError("Market-data packet exceeds its archive limit")
        return HTTPPacket(response.status_code, requested, received, content)

    def _get_response(self, url, params, *, packet=False):
        for attempt in range(self.config.max_attempts):
            elapsed = time.monotonic() - self.started
            remaining = self.config.total_fetch_deadline_seconds - elapsed
            if remaining <= 0:
                raise SourceError("Market-data request deadline exceeded")
            pause = max(
                0, self.last_request + 1 / self.config.max_requests_per_second - time.monotonic()
            )
            if pause >= remaining:
                raise SourceError("Market-data rate limit exceeds the remaining deadline")
            time.sleep(pause)
            self.last_request = time.monotonic()
            timeout = min(self.config.request_timeout_seconds, max(0.1, remaining - pause))
            try:
                requested = datetime.now(UTC) if packet else None
                response = self.session.get(
                    url,
                    params=params,
                    headers=self.headers,
                    timeout=timeout,
                    **({"allow_redirects": False} if packet else {}),
                )
                received = datetime.now(UTC) if packet else None
                if response.status_code in (401, 403):
                    if packet:
                        return response, requested, received
                    raise SourceError(
                        f"SOURCE_FORBIDDEN: HTTP {response.status_code}; check credentials and feed entitlement"
                    )
                if response.status_code in (429, 500, 502, 503, 504):
                    if attempt + 1 == self.config.max_attempts:
                        if packet:
                            return response, requested, received
                        raise SourceError(
                            f"Market-data source returned HTTP {response.status_code}"
                        )
                    retry = response.headers.get("Retry-After", "")
                    try:
                        delay = float(retry)
                    except ValueError:
                        try:
                            delay = parsedate_to_datetime(retry).timestamp() - time.time()
                        except (ValueError, TypeError, OverflowError):
                            delay = 0.5 * 2**attempt
                    remaining = self.config.total_fetch_deadline_seconds - (
                        time.monotonic() - self.started
                    )
                    if delay >= remaining:
                        if packet:
                            return response, requested, received
                        raise SourceError("Source requested a retry beyond the total deadline")
                    time.sleep(max(0, delay))
                    continue
                if response.status_code != 200:
                    if packet:
                        return response, requested, received
                    raise SourceError(f"Market-data source returned HTTP {response.status_code}")
                return response, requested, received
            except requests.RequestException as exc:
                if attempt + 1 == self.config.max_attempts:
                    raise SourceError(
                        f"Market-data connection failed ({type(exc).__name__})"
                    ) from exc
            except ValueError as exc:
                raise SourceError("Market-data source returned malformed JSON") from exc
        raise SourceError("Market-data retry budget exhausted")
