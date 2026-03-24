"""
Shared query helpers for repository implementations.
Concrete repositories inherit from this and call _get_session().
"""

from __future__ import annotations

from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker


class BaseRepository:
    """Provides a shared async session factory for SQLModel repositories."""

    def __init__(self, database_url: str) -> None:
        # Accept both sqlite and postgresql URLs.
        # For SQLite async we need aiosqlite driver: sqlite+aiosqlite:///...
        if database_url.startswith("sqlite:///") and "+aiosqlite" not in database_url:
            database_url = database_url.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
        self._engine = create_async_engine(database_url, echo=False)
        self._session_factory = async_sessionmaker(
            self._engine, class_=AsyncSession, expire_on_commit=False
        )

    async def init_db(self) -> None:
        """Create all tables. Call once at startup."""
        async with self._engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)

    def _get_session(self) -> AsyncSession:
        return self._session_factory()
