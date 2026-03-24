"""
All interfaces (protocols) for Block 1.
Only container.py depends on concrete implementations — everything else depends on these.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import Any, AsyncIterator, Protocol, runtime_checkable

from core.models import (
    CompanyRecord,
    HttpResponse,
    NormalisedRecord,
    RawRecord,
    ScoreResult,
)


@runtime_checkable
class IHttpClient(Protocol):
    """Abstracts all outbound HTTP. Sources never call httpx/Playwright directly."""

    @abstractmethod
    async def get(self, url: str, **kwargs: Any) -> HttpResponse:
        """Perform a GET request and return a normalised HttpResponse.

        Raises:
            RateLimitError: if the server signals rate limiting (429 / Retry-After).
            SourceAuthError: if the server returns 401/403.
            ParseError: if the response cannot be decoded.
        """
        ...

    @abstractmethod
    async def post(self, url: str, json: dict[str, Any], **kwargs: Any) -> HttpResponse:
        """Perform a POST request with a JSON body.

        Same error contract as get().
        """
        ...

    @abstractmethod
    async def close(self) -> None:
        """Release any held resources (sessions, browser contexts, etc.)."""
        ...


@runtime_checkable
class IRateLimiter(Protocol):
    """Controls request pacing per source to avoid triggering rate limits."""

    @abstractmethod
    async def acquire(self) -> None:
        """Block until the caller is allowed to make the next request.

        Applies Gaussian delay and enforces requests_per_minute ceiling.
        """
        ...

    @abstractmethod
    async def notify_rate_limited(self) -> None:
        """Called when the server signals a rate limit hit.

        Limiter should apply a backoff before allowing further acquires.
        """
        ...


@runtime_checkable
class ISource(Protocol):
    """Plugin interface for data sources. Each source is one file, one class."""

    source_id: str  # e.g. "google_maps" — must match config key

    @abstractmethod
    async def connect(self) -> None:
        """Authenticate / warm up session. Called once before fetch().

        Raises:
            SourceAuthError: if credentials are missing or rejected.
        """
        ...

    @abstractmethod
    async def fetch(self, params: dict[str, Any]) -> list[RawRecord]:
        """Fetch raw records using source-specific query params from config.

        Returns source-specific dicts. Field names are NOT yet standardised.

        Raises:
            RateLimitError: propagated from IHttpClient.
            ParseError: if the source response cannot be parsed into records.
        """
        ...

    @abstractmethod
    async def disconnect(self) -> None:
        """Tear down session / release resources."""
        ...


@runtime_checkable
class INormaliser(Protocol):
    """Converts RawRecord → NormalisedRecord using YAML field mappings."""

    @abstractmethod
    def normalise(self, raw: RawRecord, source_id: str) -> NormalisedRecord:
        """Apply the field mapping for source_id to raw and return NormalisedRecord.

        Unknown fields are preserved in NormalisedRecord.extra — nothing is lost.

        Raises:
            ParseError: if the field mapping for source_id is not loaded.
        """
        ...


@runtime_checkable
class IRuleEngine(Protocol):
    """Evaluates filter rules from config/filters.yaml against a NormalisedRecord."""

    @abstractmethod
    def evaluate(self, record: NormalisedRecord) -> tuple[bool, float, list[str]]:
        """Evaluate all rules against record.

        Returns:
            (passes_required, score_delta, signals) where:
            - passes_required: False if any required rule failed (record should be dropped).
            - score_delta: sum of all penalty/bonus values that applied.
            - signals: list of rule names that fired (for CompanyRecord.signals).
        """
        ...


@runtime_checkable
class IScorer(Protocol):
    """Assigns a numeric score and fit_reason to a CompanyRecord."""

    @abstractmethod
    async def score(self, record: CompanyRecord) -> ScoreResult:
        """Score a single CompanyRecord.

        Returns ScoreResult with score (0.0–2.0 range) and fit_reason sentence.
        Implementations are composable — RuleBasedScorer and AIScorer both satisfy this.
        """
        ...


@runtime_checkable
class IRepository(Protocol):
    """Abstracts storage. SQLite now, Postgres later — swap connection string only."""

    @abstractmethod
    async def save(self, record: CompanyRecord) -> None:
        """Persist a single CompanyRecord. Upserts on id."""
        ...

    @abstractmethod
    async def save_batch(self, records: list[CompanyRecord]) -> None:
        """Persist a batch of CompanyRecords. Upserts on id."""
        ...

    @abstractmethod
    async def get_by_id(self, record_id: str) -> CompanyRecord | None:
        """Fetch a single record by UUID. Returns None if not found."""
        ...

    @abstractmethod
    async def list_by_status(self, status: str) -> list[CompanyRecord]:
        """Return all records with the given status (new/scored/exported/contacted)."""
        ...

    @abstractmethod
    async def update_status(self, record_id: str, status: str) -> None:
        """Update the status field of a record by id."""
        ...


@runtime_checkable
class IAIProvider(Protocol):
    """Thin wrapper around LiteLLM. Swappable between Ollama, Claude, OpenAI."""

    @abstractmethod
    async def complete(
        self,
        prompt: str,
        model: str,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        """Send a completion request and return the response text.

        Raises:
            AIProviderError: on auth failure, timeout, or malformed response.
        """
        ...


@runtime_checkable
class IExporter(Protocol):
    """Writes CompanyRecords to an output format defined in config/output.yaml."""

    @abstractmethod
    async def export(self, records: list[CompanyRecord]) -> str:
        """Export records and return the output path or destination identifier."""
        ...
