"""
BaseSource — abstract base that handles ISource boilerplate.

Concrete sources override _do_fetch() only.
Connection lifecycle, logging, and error wrapping live here.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import Any

import structlog

from core.exceptions import SourceAuthError
from core.interfaces import IHttpClient, IRateLimiter
from core.models import RawRecord

log = structlog.get_logger(__name__)


class BaseSource:
    """Implements connect/disconnect boilerplate. Subclasses implement _do_fetch()."""

    source_id: str = "base"

    def __init__(self, http_client: IHttpClient, config: dict[str, Any]) -> None:
        self._http = http_client
        self._config = config
        self._connected = False

    async def connect(self) -> None:
        """Validate config and mark source as connected."""
        self._validate_config()
        self._connected = True
        log.info("source_connected", source=self.source_id)

    async def fetch(self, params: dict[str, Any]) -> list[RawRecord]:
        """Delegate to _do_fetch with connection guard."""
        if not self._connected:
            raise SourceAuthError(self.source_id, "connect() must be called before fetch()")
        log.info("source_fetch_start", source=self.source_id, params=params)
        records = await self._do_fetch(params)
        log.info("source_fetch_done", source=self.source_id, count=len(records))
        return records

    async def disconnect(self) -> None:
        await self._http.close()
        self._connected = False
        log.info("source_disconnected", source=self.source_id)

    @abstractmethod
    async def _do_fetch(self, params: dict[str, Any]) -> list[RawRecord]:
        """Perform the actual fetch. Return list of RawRecord."""
        ...

    def _validate_config(self) -> None:
        """Override in subclass to validate required config keys."""
        pass
