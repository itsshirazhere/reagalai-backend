"""Shared dependencies for FastAPI routes."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from pathlib import Path
from typing import AsyncGenerator

from sqlmodel.ext.asyncio.session import AsyncSession
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from api.schemas import PipelineRun, PipelineStatus

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).parent.parent
DB_PATH = PROJECT_ROOT / "block1_discovery.db"
DATABASE_URL = f"sqlite+aiosqlite:///{DB_PATH}"

_engine = create_async_engine(DATABASE_URL, echo=False, future=True)
_session_factory = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with _session_factory() as session:
        yield session


# ---------------------------------------------------------------------------
# Config paths
# ---------------------------------------------------------------------------

CONFIG_DIR = PROJECT_ROOT / "config"


def get_config_dir() -> Path:
    return CONFIG_DIR


# ---------------------------------------------------------------------------
# Pipeline state (in-memory)
# ---------------------------------------------------------------------------


_STATUS_PREFIX = "__STATUS_EVENT__:"


class PipelineState:
    """In-memory state for the currently running / last-run pipeline."""

    def __init__(self) -> None:
        self.status: PipelineStatus = PipelineStatus(state="idle")
        self.history: list[PipelineRun] = []
        self._lock = asyncio.Lock()
        self._log_subscribers: list[asyncio.Queue[str]] = []
        self._proc: "asyncio.subprocess.Process | None" = None

    def subscribe(self) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=500)
        self._log_subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[str]) -> None:
        try:
            self._log_subscribers.remove(q)
        except ValueError:
            pass

    async def set_progress(self, progress: int, step: str = "") -> None:
        self.status.progress = max(0, min(100, progress))
        if step:
            self.status.step = step

    async def push_log(self, message: str) -> None:
        self.status.logs.append(message)
        for q in list(self._log_subscribers):
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                pass

    async def push_status_update(self) -> None:
        """Broadcast current status to all WebSocket subscribers immediately."""
        event = _STATUS_PREFIX + self.status.model_dump_json()
        for q in list(self._log_subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def stop(self) -> bool:
        """Terminate the running subprocess. Returns True if a process was killed."""
        if self._proc is None or self._proc.returncode is not None:
            return False
        self._proc.terminate()
        try:
            await asyncio.wait_for(self._proc.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            self._proc.kill()
        return True

    async def start_run(self) -> str:
        async with self._lock:
            run_id = str(uuid.uuid4())
            self.status = PipelineStatus(
                state="running",
                run_id=run_id,
                started_at=datetime.utcnow(),
                logs=[],
                progress=0,
                step="Starting…",
            )
            return run_id

    async def finish_run(self, leads_found: int, error: str | None = None) -> None:
        async with self._lock:
            now = datetime.utcnow()
            run_id = self.status.run_id
            started_at = self.status.started_at
            duration = (
                (now - started_at).total_seconds() if started_at else None
            )
            self.status.state = "failed" if error else "completed"
            self.status.finished_at = now
            self.status.leads_found = leads_found
            self.status.error = error
            self.status.progress = 100 if not error else self.status.progress
            self.status.step = "Complete" if not error else "Failed"

            self._proc = None
            if run_id and started_at:
                run = PipelineRun(
                    run_id=run_id,
                    started_at=started_at,
                    finished_at=now,
                    duration_seconds=duration,
                    leads_found=leads_found,
                    status="failed" if error else "completed",
                    error=error,
                )
                self.history.insert(0, run)
                # Keep last 50 runs
                self.history = self.history[:50]
        # Notify all WS clients of the final state immediately
        await self.push_status_update()


# Singleton instance shared across the app
pipeline_state = PipelineState()


def get_pipeline_state() -> PipelineState:
    return pipeline_state
