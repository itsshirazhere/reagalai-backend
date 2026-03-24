"""
TokenBucketRateLimiter — IRateLimiter implementation.

Per-source config: requests_per_minute, delay_min/max_seconds, batch_size, cooldown.
Gaussian delay is applied on every acquire().
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any

import structlog

from core.interfaces import IRateLimiter

log = structlog.get_logger(__name__)


def _gaussian_delay(mu: float, sigma: float, floor: float) -> float:
    return max(floor, random.gauss(mu, sigma))


class TokenBucketRateLimiter:
    """Enforces per-source rate limits with Gaussian jitter and batch cooldowns."""

    def __init__(self, rate_config: dict[str, Any]) -> None:
        self._rpm: int = rate_config.get("requests_per_minute", 10)
        self._delay_min: float = rate_config.get("delay_min_seconds", 2.0)
        self._delay_max: float = rate_config.get("delay_max_seconds", 6.0)
        self._batch_size: int = rate_config.get("batch_size", 20)
        self._cooldown: float = rate_config.get("cooldown_after_batch_seconds", 30)

        self._request_count = 0
        self._last_request_time: float = 0.0
        self._min_interval = 60.0 / self._rpm if self._rpm > 0 else 0.0

        mu = (self._delay_min + self._delay_max) / 2
        sigma = (self._delay_max - self._delay_min) / 4
        self._mu = mu
        self._sigma = sigma

    async def acquire(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_request_time

        # Enforce minimum interval from RPM ceiling
        if elapsed < self._min_interval:
            await asyncio.sleep(self._min_interval - elapsed)

        # Gaussian jitter on top
        jitter = _gaussian_delay(self._mu, self._sigma, self._delay_min)
        await asyncio.sleep(jitter)

        self._request_count += 1
        self._last_request_time = time.monotonic()
        log.debug("rate_limiter_acquire", request_count=self._request_count)

        # Batch cooldown
        if self._batch_size > 0 and self._request_count % self._batch_size == 0:
            log.info("batch_cooldown", seconds=self._cooldown)
            await asyncio.sleep(self._cooldown)

    async def notify_rate_limited(self) -> None:
        backoff = self._cooldown * 2
        log.warning("rate_limit_backoff", seconds=backoff)
        await asyncio.sleep(backoff)
