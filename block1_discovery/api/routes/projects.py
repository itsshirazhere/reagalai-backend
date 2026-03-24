"""Projects CRUD routes — each project is an isolated ICP workspace."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from api.dependencies import get_db
from api.auth.dependencies import get_current_user, require_admin
from core.auth_models import User
from api.schemas import (
    ProjectCreate,
    ProjectOut,
    ProjectProfileOut,
    ProjectProfileUpdate,
    ProjectStats,
)
from core.models import (
    ChatMessage,
    CompanyRecord,
    Project,
    ProjectProfile,
)

router = APIRouter(prefix="/projects", tags=["projects"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _get_project_or_404(project_id: str, db: AsyncSession) -> Project:
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


async def _get_profile_or_404(project_id: str, db: AsyncSession) -> ProjectProfile:
    result = await db.exec(  # type: ignore[call-overload]
        select(ProjectProfile).where(ProjectProfile.project_id == project_id)
    )
    profile = result.first()
    if not profile:
        raise HTTPException(status_code=404, detail="Project profile not found")
    return profile


# ---------------------------------------------------------------------------
# Project CRUD
# ---------------------------------------------------------------------------


@router.get("", response_model=list[ProjectOut])
async def list_projects(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ProjectOut]:
    stmt = select(Project).order_by(Project.created_at.desc())  # type: ignore[union-attr]
    # Admins see all projects; regular users see only their own
    if current_user.role != "admin":
        stmt = stmt.where(
            (Project.user_id == current_user.id) | (Project.user_id == None)  # noqa: E711
        )
    result = await db.exec(stmt)  # type: ignore[call-overload]
    projects = result.all()
    return [ProjectOut.model_validate(p) for p in projects]


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(
    body: ProjectCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectOut:
    project = Project(name=body.name, user_id=current_user.id)
    db.add(project)
    await db.flush()  # get the id before creating profile

    # Auto-create empty profile for this project
    profile = ProjectProfile(project_id=project.id)
    db.add(profile)

    await db.commit()
    await db.refresh(project)
    return ProjectOut.model_validate(project)


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectOut:
    project = await _get_project_or_404(project_id, db)
    if current_user.role != "admin" and project.user_id and project.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Access denied")
    return ProjectOut.model_validate(project)


@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    project = await _get_project_or_404(project_id, db)
    if current_user.role != "admin" and project.user_id and project.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Access denied")

    # Delete chat messages
    messages_result = await db.exec(  # type: ignore[call-overload]
        select(ChatMessage).where(ChatMessage.project_id == project_id)
    )
    for msg in messages_result.all():
        await db.delete(msg)

    # Delete profile
    profile_result = await db.exec(  # type: ignore[call-overload]
        select(ProjectProfile).where(ProjectProfile.project_id == project_id)
    )
    profile = profile_result.first()
    if profile:
        await db.delete(profile)

    # Delete leads
    leads_result = await db.exec(  # type: ignore[call-overload]
        select(CompanyRecord).where(CompanyRecord.project_id == project_id)
    )
    for lead in leads_result.all():
        await db.delete(lead)

    await db.delete(project)
    await db.commit()


# ---------------------------------------------------------------------------
# Profile endpoints
# ---------------------------------------------------------------------------


@router.get("/{project_id}/profile", response_model=ProjectProfileOut)
async def get_profile(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> ProjectProfileOut:
    await _get_project_or_404(project_id, db)
    profile = await _get_profile_or_404(project_id, db)
    return ProjectProfileOut.model_validate(profile)


@router.put("/{project_id}/profile", response_model=ProjectProfileOut)
async def replace_profile(
    project_id: str,
    body: ProjectProfileUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> ProjectProfileOut:
    await _get_project_or_404(project_id, db)
    profile = await _get_profile_or_404(project_id, db)

    for field, value in body.model_dump().items():
        setattr(profile, field, value)
    profile.updated_at = datetime.utcnow()

    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return ProjectProfileOut.model_validate(profile)


@router.patch("/{project_id}/profile", response_model=ProjectProfileOut)
async def patch_profile(
    project_id: str,
    body: ProjectProfileUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> ProjectProfileOut:
    await _get_project_or_404(project_id, db)
    profile = await _get_profile_or_404(project_id, db)

    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(profile, field, value)
    profile.updated_at = datetime.utcnow()

    db.add(profile)
    await db.commit()
    await db.refresh(profile)
    return ProjectProfileOut.model_validate(profile)


# ---------------------------------------------------------------------------
# Stats endpoint
# ---------------------------------------------------------------------------


@router.get("/{project_id}/stats", response_model=ProjectStats)
async def get_project_stats(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> ProjectStats:
    await _get_project_or_404(project_id, db)

    base_filter = CompanyRecord.project_id == project_id

    total_result = await db.exec(  # type: ignore[call-overload]
        select(func.count()).select_from(CompanyRecord).where(base_filter)
    )
    total: int = total_result.one()

    avg_result = await db.exec(  # type: ignore[call-overload]
        select(func.avg(CompanyRecord.score))
        .select_from(CompanyRecord)
        .where(base_filter)
    )
    avg_score_raw = avg_result.one()
    avg_score = round(float(avg_score_raw), 3) if avg_score_raw is not None else None

    high_result = await db.exec(  # type: ignore[call-overload]
        select(func.count())
        .select_from(CompanyRecord)
        .where(base_filter)
        .where(CompanyRecord.score >= 1.5)
    )
    high_score: int = high_result.one()

    status_result = await db.exec(  # type: ignore[call-overload]
        select(CompanyRecord.status, func.count())
        .where(base_filter)
        .group_by(CompanyRecord.status)
    )
    by_status: dict[str, int] = {row[0]: row[1] for row in status_result.all()}

    source_result = await db.exec(  # type: ignore[call-overload]
        select(CompanyRecord.source, func.count())
        .where(base_filter)
        .group_by(CompanyRecord.source)
    )
    by_source: dict[str, int] = {row[0]: row[1] for row in source_result.all()}

    last_result = await db.exec(  # type: ignore[call-overload]
        select(func.max(CompanyRecord.collected_at))
        .select_from(CompanyRecord)
        .where(base_filter)
    )
    last_run_at: datetime | None = last_result.one()

    return ProjectStats(
        total_leads=total,
        avg_score=avg_score,
        high_score_leads=high_score,
        by_status=by_status,
        by_source=by_source,
        last_run_at=last_run_at,
    )
