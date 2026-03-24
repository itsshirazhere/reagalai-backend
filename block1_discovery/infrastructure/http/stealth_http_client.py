"""
StealthHttpClient — IHttpClient implementation using curl_cffi.

Impersonates a real Chrome browser at the TLS/HTTP2 fingerprint level.
Applies Gaussian request delays and realistic headers on every request.
Rate limits are enforced via an injected IRateLimiter.
"""

from __future__ import annotations

import random
from typing import Any

import structlog
from curl_cffi.requests import AsyncSession, BrowserType

from core.exceptions import ParseError, RateLimitError, SourceAuthError
from core.interfaces import IHttpClient, IRateLimiter
from core.models import HttpResponse

log = structlog.get_logger(__name__)

_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
]


def _gaussian_delay(mu: float = 3.0, sigma: float = 1.2, floor: float = 1.0) -> float:
    return max(floor, random.gauss(mu, sigma))


class StealthHttpClient:
    """curl_cffi-backed HTTP client that impersonates Chrome 120 at TLS level."""

    def __init__(self, rate_limiter: IRateLimiter) -> None:
        self._rate_limiter = rate_limiter
        self._session: AsyncSession | None = None

    async def _get_session(self) -> AsyncSession:
        if self._session is None:
            self._session = AsyncSession(impersonate=BrowserType.chrome120)
        return self._session

    def _build_headers(self) -> dict[str, str]:
        return {
            "User-Agent": random.choice(_USER_AGENTS),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "en-GB,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Upgrade-Insecure-Requests": "1",
        }

    async def get(self, url: str, **kwargs: Any) -> HttpResponse:
        await self._rate_limiter.acquire()
        session = await self._get_session()
        headers = {**self._build_headers(), **kwargs.pop("headers", {})}
        log.debug("stealth_get", url=url)
        try:
            resp = await session.get(url, headers=headers, **kwargs)
        except Exception as exc:
            raise ParseError("stealth_http", f"Request failed: {exc}") from exc

        return await self._handle_response(resp, url)

    async def post(self, url: str, json: dict[str, Any], **kwargs: Any) -> HttpResponse:
        await self._rate_limiter.acquire()
        session = await self._get_session()
        headers = {**self._build_headers(), **kwargs.pop("headers", {})}
        log.debug("stealth_post", url=url)
        try:
            resp = await session.post(url, json=json, headers=headers, **kwargs)
        except Exception as exc:
            raise ParseError("stealth_http", f"Request failed: {exc}") from exc

        return await self._handle_response(resp, url)

    async def _handle_response(self, resp: Any, url: str) -> HttpResponse:
        if resp.status_code in (401, 403):
            raise SourceAuthError("stealth_http", f"HTTP {resp.status_code} from {url}")
        if resp.status_code == 429:
            retry_after = float(resp.headers.get("Retry-After", 60))
            await self._rate_limiter.notify_rate_limited()
            raise RateLimitError("stealth_http", retry_after)

        json_data = None
        content_type = resp.headers.get("content-type", "")
        if "application/json" in content_type:
            try:
                json_data = resp.json()
            except Exception:
                pass

        return HttpResponse(
            status_code=resp.status_code,
            headers=dict(resp.headers),
            text=resp.text,
            json_data=json_data,
            url=url,
        )

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None
