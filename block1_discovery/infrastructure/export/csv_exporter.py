"""
CSVExporter — IExporter implementation that writes CompanyRecords to a CSV file.

Output fields and path come from config/output.yaml — not hardcoded.
"""

from __future__ import annotations

import csv
import os
from typing import Any

import aiofiles
import structlog

from core.exceptions import ExportError
from core.models import CompanyRecord

log = structlog.get_logger(__name__)


class CSVExporter:
    """Writes a list of CompanyRecords to CSV using fields from output config."""

    def __init__(self, output_config: dict[str, Any]) -> None:
        self._config = output_config
        self._output_path: str = output_config.get("output_path", "./output/leads.csv")
        self._include_fields: list[str] = output_config.get("include_fields", [])
        self._include_raw: bool = output_config.get("include_raw_data", False)

    async def export(self, records: list[CompanyRecord]) -> str:
        if not records:
            log.warning("csv_export_empty")
            return self._output_path

        os.makedirs(os.path.dirname(os.path.abspath(self._output_path)), exist_ok=True)

        fields = self._include_fields or self._default_fields()
        if self._include_raw and "raw_data" not in fields:
            fields = fields + ["raw_data"]

        rows = [self._record_to_row(r, fields) for r in records]

        try:
            async with aiofiles.open(self._output_path, mode="w", newline="", encoding="utf-8") as f:
                # aiofiles doesn't support csv.writer directly — buffer in memory
                import io
                buffer = io.StringIO()
                writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
                await f.write(buffer.getvalue())

            log.info("csv_exported", path=self._output_path, count=len(records))
            return self._output_path
        except Exception as exc:
            raise ExportError("csv", str(exc)) from exc

    def _record_to_row(self, record: CompanyRecord, fields: list[str]) -> dict[str, Any]:
        row: dict[str, Any] = {}
        for field in fields:
            value = getattr(record, field, None)
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            elif isinstance(value, dict):
                import json
                value = json.dumps(value)
            row[field] = value
        return row

    @staticmethod
    def _default_fields() -> list[str]:
        return [
            "company_name", "website", "phone", "location",
            "signals", "score", "fit_reason", "collected_at",
        ]
