"""
SQLiteRepository — IRepository implementation using SQLModel + aiosqlite.

Swap to Postgres: change DATABASE_URL to postgresql+asyncpg://... — zero code changes.
"""

from __future__ import annotations

import structlog
from sqlmodel import select

from core.exceptions import StorageError
from core.models import CompanyRecord
from infrastructure.storage.base_repository import BaseRepository

log = structlog.get_logger(__name__)


class SQLiteRepository(BaseRepository):
    """Async repository backed by SQLite (or Postgres — same code, different URL)."""

    async def save(self, record: CompanyRecord) -> None:
        """Upsert a single CompanyRecord by id."""
        try:
            async with self._get_session() as session:
                existing = await session.get(CompanyRecord, record.id)
                if existing:
                    for field, value in record.model_dump(exclude={"id"}).items():
                        setattr(existing, field, value)
                    session.add(existing)
                else:
                    session.add(record)
                await session.commit()
                log.debug("record_saved", record_id=record.id, company=record.company_name)
        except Exception as exc:
            raise StorageError("save", str(exc)) from exc

    async def save_batch(self, records: list[CompanyRecord]) -> None:
        """Upsert a batch of CompanyRecords. More efficient than repeated save()."""
        try:
            async with self._get_session() as session:
                for record in records:
                    existing = await session.get(CompanyRecord, record.id)
                    if existing:
                        for field, value in record.model_dump(exclude={"id"}).items():
                            setattr(existing, field, value)
                        session.add(existing)
                    else:
                        session.add(record)
                await session.commit()
                log.info("batch_saved", count=len(records))
        except Exception as exc:
            raise StorageError("save_batch", str(exc)) from exc

    async def get_by_id(self, record_id: str) -> CompanyRecord | None:
        try:
            async with self._get_session() as session:
                return await session.get(CompanyRecord, record_id)
        except Exception as exc:
            raise StorageError("get_by_id", str(exc)) from exc

    async def list_by_status(self, status: str) -> list[CompanyRecord]:
        try:
            async with self._get_session() as session:
                result = await session.exec(
                    select(CompanyRecord).where(CompanyRecord.status == status)
                )
                return list(result.all())
        except Exception as exc:
            raise StorageError("list_by_status", str(exc)) from exc

    async def update_status(self, record_id: str, status: str) -> None:
        try:
            async with self._get_session() as session:
                record = await session.get(CompanyRecord, record_id)
                if record:
                    record.status = status
                    session.add(record)
                    await session.commit()
        except Exception as exc:
            raise StorageError("update_status", str(exc)) from exc
