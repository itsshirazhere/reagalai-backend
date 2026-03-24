"""
PlaywrightClient — IHttpClient implementation using real Chromium.

playwright-stealth patches 30+ JS fingerprint signals.
One browser context is reused per batch (not per request).
Human-like scrolling and Gaussian delays are applied before every navigation.
"""

from __future__ import annotations

import random
from typing import Any

import structlog
from playwright.async_api import Browser, BrowserContext, Page, async_playwright
from playwright_stealth import Stealth

_stealth = Stealth()

from core.exceptions import ParseError, RateLimitError, SourceAuthError
from core.interfaces import IHttpClient, IRateLimiter
from core.models import HttpResponse

log = structlog.get_logger(__name__)

_VIEWPORTS = [
    {"width": 1440, "height": 900},
    {"width": 1920, "height": 1080},
    {"width": 1366, "height": 768},
    {"width": 1536, "height": 864},
]


def _gaussian_delay(mu: float = 2.5, sigma: float = 1.0, floor: float = 0.8) -> float:
    return max(floor, random.gauss(mu, sigma))


class PlaywrightClient:
    """Real Chromium client with stealth patches and human-like behaviour."""

    def __init__(self, rate_limiter: IRateLimiter) -> None:
        self._rate_limiter = rate_limiter
        self._playwright = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None

    async def _ensure_browser(self) -> BrowserContext:
        if self._context is None:
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=True)
            viewport = random.choice(_VIEWPORTS)
            self._context = await self._browser.new_context(
                viewport=viewport,
                locale="en-GB",
                timezone_id="Europe/London",
            )
        return self._context

    async def _new_page(self) -> Page:
        context = await self._ensure_browser()
        page = await context.new_page()
        await _stealth.apply_stealth_async(page)
        return page

    async def _human_scroll(self, page: Page) -> None:
        steps = random.randint(2, 5)
        for _ in range(steps):
            distance = random.randint(200, 600)
            await page.evaluate(f"window.scrollBy(0, {distance})")
            await page.wait_for_timeout(random.randint(300, 800))

    async def get(self, url: str, **kwargs: Any) -> HttpResponse:
        await self._rate_limiter.acquire()
        page = await self._new_page()
        log.debug("playwright_get", url=url)

        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            if response is None:
                raise ParseError("playwright", f"No response from {url}")

            status = response.status
            if status in (401, 403):
                raise SourceAuthError("playwright", f"HTTP {status} from {url}")
            if status == 429:
                await self._rate_limiter.notify_rate_limited()
                raise RateLimitError("playwright")

            await self._human_scroll(page)
            text = await page.content()

            json_data = None
            try:
                content_type = (await response.header_value("content-type")) or ""
                if "application/json" in content_type:
                    import json
                    json_data = json.loads(await response.text())
            except Exception:
                pass

            return HttpResponse(
                status_code=status,
                headers={},
                text=text,
                json_data=json_data,
                url=url,
            )
        except (SourceAuthError, RateLimitError, ParseError):
            raise
        except Exception as exc:
            raise ParseError("playwright", f"Navigation failed: {exc}") from exc
        finally:
            await page.close()

    async def post(self, url: str, json: dict[str, Any], **kwargs: Any) -> HttpResponse:
        """POST via fetch() executed in the browser page context."""
        await self._rate_limiter.acquire()
        page = await self._new_page()
        log.debug("playwright_post", url=url)

        try:
            import json as json_mod

            result = await page.evaluate(
                """async ([url, body]) => {
                    const r = await fetch(url, {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify(body),
                    });
                    return {status: r.status, text: await r.text()};
                }""",
                [url, json],
            )
            status = result["status"]
            text = result["text"]

            if status in (401, 403):
                raise SourceAuthError("playwright", f"HTTP {status} from {url}")
            if status == 429:
                await self._rate_limiter.notify_rate_limited()
                raise RateLimitError("playwright")

            json_data = None
            try:
                json_data = json_mod.loads(text)
            except Exception:
                pass

            return HttpResponse(
                status_code=status,
                headers={},
                text=text,
                json_data=json_data,
                url=url,
            )
        except (SourceAuthError, RateLimitError, ParseError):
            raise
        except Exception as exc:
            raise ParseError("playwright", f"POST failed: {exc}") from exc
        finally:
            await page.close()

    async def close(self) -> None:
        if self._context:
            await self._context.close()
            self._context = None
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None
