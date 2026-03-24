"""
Pipeline Engine — main orchestration loop.

Depends on interfaces only. Never imports concrete classes.
Prefect flow wraps this for scheduling, retries, and structured logging.
"""

from __future__ import annotations

from typing import Any

import structlog
from prefect import flow, task

from core.exceptions import Block1Error, RateLimitError
from core.interfaces import IExporter, INormaliser, IRepository, IScorer, ISource
from core.models import CompanyRecord, NormalisedRecord

log = structlog.get_logger(__name__)


def _normalised_to_company(
    normed: NormalisedRecord, project_id: str | None = None
) -> CompanyRecord:
    """Convert a NormalisedRecord to a CompanyRecord ready for scoring."""
    return CompanyRecord(
        source=normed.source_id,
        company_name=normed.company_name or "Unknown",
        website=normed.website,
        phone=normed.phone,
        location=normed.location,
        contact_name=normed.contact_name,
        contact_linkedin=normed.contact_linkedin,
        signals=[],
        raw_data=normed.raw_data,
        status="new",
        project_id=project_id,
    )


class DiscoveryEngine:
    """Orchestrates: fetch → normalise → convert → score → persist → export."""

    def __init__(
        self,
        sources: list[ISource],
        normaliser: INormaliser,
        scorer: IScorer,
        repository: IRepository,
        exporter: IExporter,
        source_configs: dict[str, dict[str, Any]],
        project_id: str | None = None,
    ) -> None:
        self._sources = sources
        self._normaliser = normaliser
        self._scorer = scorer
        self._repository = repository
        self._exporter = exporter
        self._source_configs = source_configs
        self._project_id = project_id

    def _progress(self, progress: int, step: str, **extra: Any) -> None:
        """Emit a machine-parseable progress event on stdout."""
        log.info("pipeline_stage", progress=progress, step=step, **extra)

    async def run(self) -> str:
        """Run the full pipeline. Returns the export output path."""
        # Determine enabled sources upfront so we can compute per-source %
        enabled: list[ISource] = []
        for source in self._sources:
            cfg = self._source_configs.get(source.source_id, {})
            if cfg.get("enabled", True):
                enabled.append(source)
            else:
                log.info("source_disabled", source=source.source_id)

        n = len(enabled) or 1  # avoid divide-by-zero
        self._progress(2, "Initializing")

        all_records: list[CompanyRecord] = []
        for i, source in enumerate(enabled):
            source_cfg = self._source_configs.get(source.source_id, {})
            fetch_pct = 5 + int(i * 45 / n)
            done_pct  = 5 + int((i + 1) * 45 / n)
            self._progress(fetch_pct, f"Fetching from {source.source_id}", source=source.source_id)
            records = await self._run_source(source, source_cfg)
            all_records.extend(records)
            self._progress(done_pct, f"Collected {len(records)} records from {source.source_id}", source=source.source_id)

        self._progress(55, f"Scoring {len(all_records)} leads")
        log.info("pipeline_scoring_start", total=len(all_records))
        scored: list[CompanyRecord] = []
        total = len(all_records) or 1
        for idx, record in enumerate(all_records):
            result = await self._scorer.score(record)
            if result.score == 0.0 and "Dropped" in result.fit_reason:
                log.debug("record_dropped", company=record.company_name)
                continue
            record.score = result.score
            record.fit_reason = result.fit_reason
            record.signals = list(set(record.signals + result.signals))
            record.status = "scored"
            scored.append(record)
            # Emit per-record progress every 10% increment
            pct = 55 + int((idx + 1) * 25 / total)
            if (idx + 1) % max(1, total // 10) == 0 or idx + 1 == total:
                self._progress(pct, f"Scoring leads ({idx + 1}/{total})")

        scored.sort(key=lambda r: r.score or 0.0, reverse=True)
        log.info("pipeline_scoring_done", scored=len(scored))

        self._progress(83, f"Saving {len(scored)} leads to database")
        await self._repository.save_batch(scored)

        self._progress(93, "Exporting results")
        output_path = await self._exporter.export(scored)

        self._progress(100, f"Complete — {len(scored)} leads found")
        log.info("pipeline_complete", output=output_path, count=len(scored))
        return output_path

    async def _run_source(
        self, source: ISource, source_cfg: dict[str, Any]
    ) -> list[CompanyRecord]:
        records: list[CompanyRecord] = []
        try:
            await source.connect()
            query_params = source_cfg.get("query", {})
            raw_records = await source.fetch(query_params)

            for raw in raw_records:
                try:
                    normed = self._normaliser.normalise(raw, source.source_id)
                    if not normed.company_name:
                        log.debug("skipping_no_name", source=source.source_id)
                        continue
                    company = _normalised_to_company(normed, self._project_id)
                    records.append(company)
                except Block1Error as exc:
                    log.warning("normalise_failed", error=str(exc))

        except RateLimitError as exc:
            log.error("source_rate_limited", source=source.source_id, error=str(exc))
        except Block1Error as exc:
            log.error("source_error", source=source.source_id, error=str(exc))
        finally:
            await source.disconnect()

        return records


# ─── Prefect flow wrapper ─────────────────────────────────────────────────────

@flow(name="block1_discovery", retries=1, retry_delay_seconds=30)
async def run_discovery_flow(engine: DiscoveryEngine) -> str:
    """Prefect flow entry point. Wraps DiscoveryEngine.run()."""
    return await engine.run()
