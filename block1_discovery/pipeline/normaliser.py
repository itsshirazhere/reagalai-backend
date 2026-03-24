"""
Normaliser — converts RawRecord → NormalisedRecord using YAML field mappings.

Field mapping lives in config/sources/<source_id>.yaml under key `field_mapping`.
No hardcoded field names here. Unknown fields go into NormalisedRecord.extra.
"""

from __future__ import annotations

from typing import Any

import structlog

from core.exceptions import NormalisationError
from core.interfaces import INormaliser
from core.models import NormalisedRecord, RawRecord

log = structlog.get_logger(__name__)

# Standard fields that map directly onto NormalisedRecord named attributes.
_STANDARD_FIELDS = frozenset(
    {
        "company_name",
        "website",
        "phone",
        "location",
        "contact_name",
        "contact_linkedin",
        "rating",
        "review_count",
    }
)


class Normaliser:
    """Reads field mappings from loaded config dicts and transforms RawRecords."""

    def __init__(self, source_configs: dict[str, dict[str, Any]]) -> None:
        """
        source_configs: mapping of source_id → full source YAML config dict.
        The field_mapping section maps standard_name → raw_field_name.
        """
        self._mappings: dict[str, dict[str, str]] = {}
        for source_id, config in source_configs.items():
            mapping = config.get("field_mapping", {})
            if not mapping:
                log.warning("no_field_mapping", source=source_id)
            # Store as standard_name → raw_field_name
            self._mappings[source_id] = {str(k): str(v) for k, v in mapping.items()}

    def normalise(self, raw: RawRecord, source_id: str) -> NormalisedRecord:
        """Apply the field mapping for source_id to raw.data.

        Standard fields are set as named attributes.
        Unmapped fields go into extra dict.
        """
        mapping = self._mappings.get(source_id)
        if mapping is None:
            raise NormalisationError(source_id, f"No field mapping loaded for '{source_id}'")

        # Build reverse: raw_field_name → standard_name
        raw_to_standard: dict[str, str] = {v: k for k, v in mapping.items()}

        standard: dict[str, Any] = {}
        extra: dict[str, Any] = {}

        for raw_field, value in raw.data.items():
            standard_name = raw_to_standard.get(raw_field)
            if standard_name and standard_name in _STANDARD_FIELDS:
                standard[standard_name] = _coerce(standard_name, value)
            else:
                # Goes to extra — nothing is lost
                extra[raw_field] = value

        # Also carry over any standard fields that were directly mapped
        # but use a raw name that wasn't in the data (leave as None — default)

        normed = NormalisedRecord(
            source_id=source_id,
            raw_data=raw.data,
            extra=extra,
            **standard,
        )
        log.debug("normalised", source=source_id, company=normed.company_name)
        return normed


def _coerce(field: str, value: Any) -> Any:
    """Lightly coerce values to expected Python types."""
    if value is None:
        return None
    if field == "rating":
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if field == "review_count":
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if isinstance(value, str):
        return value.strip() or None
    return value
