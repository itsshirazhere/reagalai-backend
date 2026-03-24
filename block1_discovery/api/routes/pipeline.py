"""Pipeline trigger and status routes."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from api.dependencies import PipelineState, get_db, get_pipeline_state
from api.auth.dependencies import get_current_user
from core.auth_models import User
from api.schemas import (
    PipelineHistory,
    PipelineRunRequest,
    PipelineStats,
    PipelineStatus,
)
from core.models import CompanyRecord

router = APIRouter(prefix="/pipeline", tags=["pipeline"])

PROJECT_ROOT = Path(__file__).parent.parent.parent


async def _run_pipeline_bg(
    request: PipelineRunRequest,
    state: PipelineState,
) -> None:
    """Background task that runs the discovery pipeline."""
    leads_found = 0
    error_msg: str | None = None

    try:
        await state.push_log("[INFO] Pipeline starting…")

        # Build command
        cmd = [
            sys.executable,
            str(PROJECT_ROOT / "main.py"),
            "--config-dir",
            request.config_dir,
        ]
        if request.use_prefect:
            cmd.append("--prefect")
        if request.project_id:
            cmd.extend(["--project-id", request.project_id])

        await state.push_log(f"[INFO] Running: {' '.join(cmd)}")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(PROJECT_ROOT),
        )
        state._proc = proc  # store so stop endpoint can kill it

        assert proc.stdout is not None
        async for line in proc.stdout:
            text = line.decode().rstrip()
            if text:
                await state.push_log(text)
                # Parse pipeline_stage progress events emitted by the engine
                try:
                    data = json.loads(text)
                    if data.get("event") == "pipeline_stage":
                        await state.set_progress(data["progress"], data.get("step", ""))
                except Exception:
                    pass

        await proc.wait()

        if proc.returncode != 0:
            raise RuntimeError(f"Pipeline exited with code {proc.returncode}")

        await state.push_log("[INFO] Pipeline completed successfully.")

        # Count leads added (crude: count all)
        from api.dependencies import _session_factory

        async with _session_factory() as db:
            result = await db.exec(  # type: ignore[call-overload]
                select(func.count()).select_from(CompanyRecord)
            )
            leads_found = result.one()

    except Exception as exc:
        error_msg = str(exc)
        await state.push_log(f"[ERROR] {error_msg}")

    await state.finish_run(leads_found=leads_found, error=error_msg)
    await state.push_log(f"[INFO] Run finished. State: {state.status.state}")


@router.post("/run", response_model=PipelineStatus)
async def run_pipeline(
    request: PipelineRunRequest,
    background_tasks: BackgroundTasks,
    state: PipelineState = Depends(get_pipeline_state),
    _: User = Depends(get_current_user),
) -> PipelineStatus:
    if state.status.state == "running":
        raise HTTPException(status_code=409, detail="Pipeline is already running")

    await state.start_run()
    background_tasks.add_task(_run_pipeline_bg, request, state)
    return state.status


@router.post("/stop", response_model=PipelineStatus)
async def stop_pipeline(
    state: PipelineState = Depends(get_pipeline_state),
    _: User = Depends(get_current_user),
) -> PipelineStatus:
    if state.status.state != "running":
        raise HTTPException(status_code=409, detail="Pipeline is not running")
    killed = await state.stop()
    if not killed:
        raise HTTPException(status_code=409, detail="No active process to stop")
    return state.status


@router.get("/status", response_model=PipelineStatus)
async def get_status(
    state: PipelineState = Depends(get_pipeline_state),
    _: User = Depends(get_current_user),
) -> PipelineStatus:
    return state.status


@router.get("/history", response_model=PipelineHistory)
async def get_history(
    state: PipelineState = Depends(get_pipeline_state),
    _: User = Depends(get_current_user),
) -> PipelineHistory:
    return PipelineHistory(runs=state.history)


@router.get("/stats", response_model=PipelineStats)
async def get_stats(
    project_id: str | None = Query(None, description="Filter stats by project"),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> PipelineStats:
    # Build base statements depending on project_id filter
    def _apply_project_filter(stmt):  # type: ignore[no-untyped-def]
        if project_id is not None:
            return stmt.where(CompanyRecord.project_id == project_id)
        return stmt

    # Total leads
    total_result = await db.exec(  # type: ignore[call-overload]
        _apply_project_filter(select(func.count()).select_from(CompanyRecord))
    )
    total = total_result.one()

    # Average score
    avg_result = await db.exec(  # type: ignore[call-overload]
        _apply_project_filter(
            select(func.avg(CompanyRecord.score)).select_from(CompanyRecord)
        )
    )
    avg_score = avg_result.one()

    # High score leads (score >= 1.5)
    high_result = await db.exec(  # type: ignore[call-overload]
        _apply_project_filter(
            select(func.count()).select_from(CompanyRecord)
        ).where(CompanyRecord.score >= 1.5)
    )
    high_score = high_result.one()

    # By status
    status_result = await db.exec(  # type: ignore[call-overload]
        _apply_project_filter(
            select(CompanyRecord.status, func.count()).group_by(CompanyRecord.status)
        )
    )
    by_status: dict[str, int] = {row[0]: row[1] for row in status_result.all()}

    # By source
    source_result = await db.exec(  # type: ignore[call-overload]
        _apply_project_filter(
            select(CompanyRecord.source, func.count()).group_by(CompanyRecord.source)
        )
    )
    by_source: dict[str, int] = {row[0]: row[1] for row in source_result.all()}

    # Last run at
    last_result = await db.exec(  # type: ignore[call-overload]
        _apply_project_filter(
            select(func.max(CompanyRecord.collected_at)).select_from(CompanyRecord)
        )
    )
    last_run_at: datetime | None = last_result.one()

    return PipelineStats(
        total_leads=total,
        avg_score=round(float(avg_score), 3) if avg_score is not None else None,
        high_score_leads=high_score,
        by_status=by_status,
        by_source=by_source,
        last_run_at=last_run_at,
    )
