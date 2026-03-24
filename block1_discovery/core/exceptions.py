"""
Typed exceptions for Block 1.
Never raise bare Exception. Every error maps to one of these types.
"""

from __future__ import annotations


class Block1Error(Exception):
    """Base exception for all Block 1 errors."""


class SourceAuthError(Block1Error):
    """Raised when a source rejects credentials (401/403 or missing API key)."""

    def __init__(self, source_id: str, message: str) -> None:
        self.source_id = source_id
        super().__init__(f"[{source_id}] Auth error: {message}")


class RateLimitError(Block1Error):
    """Raised when a source signals rate limiting (429 / Retry-After)."""

    def __init__(self, source_id: str, retry_after: float | None = None) -> None:
        self.source_id = source_id
        self.retry_after = retry_after
        msg = f"[{source_id}] Rate limited"
        if retry_after is not None:
            msg += f" — retry after {retry_after}s"
        super().__init__(msg)


class ParseError(Block1Error):
    """Raised when a response or record cannot be parsed into the expected shape."""

    def __init__(self, source_id: str, message: str, raw: object = None) -> None:
        self.source_id = source_id
        self.raw = raw
        super().__init__(f"[{source_id}] Parse error: {message}")


class ConfigError(Block1Error):
    """Raised when a required config key is missing or invalid."""

    def __init__(self, key: str, message: str) -> None:
        self.key = key
        super().__init__(f"Config error [{key}]: {message}")


class NormalisationError(Block1Error):
    """Raised when a RawRecord cannot be normalised (missing mapping, bad type)."""

    def __init__(self, source_id: str, message: str) -> None:
        self.source_id = source_id
        super().__init__(f"[{source_id}] Normalisation error: {message}")


class StorageError(Block1Error):
    """Raised when a repository operation fails."""

    def __init__(self, operation: str, message: str) -> None:
        self.operation = operation
        super().__init__(f"Storage error [{operation}]: {message}")


class AIProviderError(Block1Error):
    """Raised when the AI provider returns an error or malformed response."""

    def __init__(self, model: str, message: str) -> None:
        self.model = model
        super().__init__(f"AI provider error [{model}]: {message}")


class ExportError(Block1Error):
    """Raised when an export operation fails."""

    def __init__(self, format: str, message: str) -> None:
        self.format = format
        super().__init__(f"Export error [{format}]: {message}")


class SourceNotFoundError(Block1Error):
    """Raised when a source_id referenced in config has no registered implementation."""

    def __init__(self, source_id: str) -> None:
        self.source_id = source_id
        super().__init__(f"No source registered for id: {source_id}")
