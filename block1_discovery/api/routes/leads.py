"""Lead management routes."""

from __future__ import annotations

import csv
import io
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlmodel import select, func
from sqlmodel.ext.asyncio.session import AsyncSession

from api.dependencies import get_db
from api.auth.dependencies import get_current_user
from core.auth_models import User
from api.schemas import LeadList, LeadOut, LeadStatusUpdate
from core.models import CompanyRecord

router = APIRouter(prefix="/leads", tags=["leads"])

VALID_SORT_FIELDS = {"company_name", "score", "collected_at", "status", "source"}
VALID_STATUSES = {"new", "scored", "exported", "contacted"}


@router.get("/signals", response_model=list[str])
async def list_signals(
    project_id: str | None = Query(None, description="Filter by project"),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[str]:
    """Return all unique signal values present across leads (for the filter UI)."""
    stmt = select(CompanyRecord.signals)
    if project_id is not None:
        stmt = stmt.where(CompanyRecord.project_id == project_id)

    result = await db.exec(stmt)  # type: ignore[call-overload]
    seen: set[str] = set()
    for signals in result.all():
        if isinstance(signals, list):
            for s in signals:
                if s:
                    seen.add(s)

    return sorted(seen)


@router.get("", response_model=LeadList)
async def list_leads(
    status: str | None = Query(None, description="Filter by status"),
    min_score: float | None = Query(None, ge=0),
    max_score: float | None = Query(None, le=10),
    search: str | None = Query(None, description="Search company name or location"),
    signal: str | None = Query(None, description="Filter leads that contain this signal"),
    sort_by: str = Query("collected_at", description="Field to sort by"),
    order: Literal["asc", "desc"] = Query("desc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    project_id: str | None = Query(None, description="Filter by project"),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> LeadList:
    stmt = select(CompanyRecord)

    if project_id is not None:
        stmt = stmt.where(CompanyRecord.project_id == project_id)
    if status and status in VALID_STATUSES:
        stmt = stmt.where(CompanyRecord.status == status)
    if min_score is not None:
        stmt = stmt.where(CompanyRecord.score >= min_score)
    if max_score is not None:
        stmt = stmt.where(CompanyRecord.score <= max_score)
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(
            CompanyRecord.company_name.ilike(pattern)  # type: ignore[union-attr]
            | CompanyRecord.location.ilike(pattern)  # type: ignore[union-attr]
        )
    if signal:
        # JSON array stored as text — match the signal as a JSON string element
        stmt = stmt.where(
            CompanyRecord.signals.contains(signal)  # type: ignore[union-attr]
        )

    # Count total
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_result = await db.exec(count_stmt)  # type: ignore[call-overload]
    total = total_result.one()

    # Sort
    sort_col = getattr(CompanyRecord, sort_by, CompanyRecord.collected_at)
    if order == "desc":
        stmt = stmt.order_by(sort_col.desc())  # type: ignore[union-attr]
    else:
        stmt = stmt.order_by(sort_col.asc())  # type: ignore[union-attr]

    # Paginate
    offset = (page - 1) * page_size
    stmt = stmt.offset(offset).limit(page_size)

    result = await db.exec(stmt)  # type: ignore[call-overload]
    items = result.all()

    pages = max(1, (total + page_size - 1) // page_size)
    return LeadList(
        items=[LeadOut.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.get("/export/csv")
async def export_csv(
    status: str | None = Query(None),
    min_score: float | None = Query(None),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> StreamingResponse:
    stmt = select(CompanyRecord)
    if status and status in VALID_STATUSES:
        stmt = stmt.where(CompanyRecord.status == status)
    if min_score is not None:
        stmt = stmt.where(CompanyRecord.score >= min_score)
    stmt = stmt.order_by(CompanyRecord.collected_at.desc())  # type: ignore[union-attr]

    result = await db.exec(stmt)  # type: ignore[call-overload]
    records = result.all()

    output = io.StringIO()
    fieldnames = [
        "id", "source", "company_name", "website", "phone", "location",
        "contact_name", "score", "fit_reason", "status", "signals", "collected_at",
    ]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    for r in records:
        writer.writerow({
            "id": r.id,
            "source": r.source,
            "company_name": r.company_name,
            "website": r.website or "",
            "phone": r.phone or "",
            "location": r.location or "",
            "contact_name": r.contact_name or "",
            "score": r.score if r.score is not None else "",
            "fit_reason": r.fit_reason or "",
            "status": r.status,
            "signals": "|".join(r.signals) if r.signals else "",
            "collected_at": r.collected_at.isoformat(),
        })

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=reagal_leads.csv"},
    )


@router.get("/{lead_id}", response_model=LeadOut)
async def get_lead(lead_id: str, db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)) -> LeadOut:
    result = await db.get(CompanyRecord, lead_id)
    if not result:
        raise HTTPException(status_code=404, detail="Lead not found")
    return LeadOut.model_validate(result)


@router.patch("/{lead_id}/status", response_model=LeadOut)
async def update_lead_status(
    lead_id: str,
    body: LeadStatusUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> LeadOut:
    record = await db.get(CompanyRecord, lead_id)
    if not record:
        raise HTTPException(status_code=404, detail="Lead not found")
    record.status = body.status
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return LeadOut.model_validate(record)


@router.delete("/{lead_id}", status_code=204)
async def delete_lead(lead_id: str, db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)) -> None:
    record = await db.get(CompanyRecord, lead_id)
    if not record:
        raise HTTPException(status_code=404, detail="Lead not found")
    await db.delete(record)
    await db.commit()
