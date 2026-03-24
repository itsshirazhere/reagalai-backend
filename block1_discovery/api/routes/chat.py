"""Chat routes — AI conversation per project with live profile extraction."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from api.dependencies import get_db
from api.auth.dependencies import get_current_user
from core.auth_models import User
from api.schemas import ChatMessageOut, ChatRequest, ChatResponse
from api.services.ai_chat import get_ai_response
from core.models import ChatMessage, Project, ProjectProfile

router = APIRouter(prefix="/projects", tags=["chat"])

# Fields that are valid on ProjectProfile (list fields)
_LIST_PROFILE_FIELDS = {
    "target_industries",
    "target_locations",
    "search_keywords",
    "exclude_keywords",
    "pain_points",
    "positive_signals",
    "negative_signals",
}

# All valid profile fields
_ALL_PROFILE_FIELDS = {
    "service_name",
    "service_description",
    "price_range",
    "target_industries",
    "target_locations",
    "target_company_size",
    "ideal_contact_role",
    "search_keywords",
    "exclude_keywords",
    "ideal_client_description",
    "pain_points",
    "positive_signals",
    "negative_signals",
}


def _to_snake_case(name: str) -> str:
    """Convert camelCase to snake_case."""
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _profile_to_dict(profile: ProjectProfile) -> dict[str, Any]:
    """Serialize a ProjectProfile to a plain dict for AI context."""
    return {
        "service_name": profile.service_name,
        "service_description": profile.service_description,
        "price_range": profile.price_range,
        "target_industries": profile.target_industries,
        "target_locations": profile.target_locations,
        "target_company_size": profile.target_company_size,
        "ideal_contact_role": profile.ideal_contact_role,
        "search_keywords": profile.search_keywords,
        "exclude_keywords": profile.exclude_keywords,
        "ideal_client_description": profile.ideal_client_description,
        "pain_points": profile.pain_points,
        "positive_signals": profile.positive_signals,
        "negative_signals": profile.negative_signals,
    }


async def _get_project_or_404(project_id: str, db: AsyncSession) -> Project:
    project = await db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@router.post("/{project_id}/chat", response_model=ChatResponse)
async def send_chat_message(
    project_id: str,
    body: ChatRequest,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> ChatResponse:
    await _get_project_or_404(project_id, db)

    # 1. Load full chat history for context
    history_result = await db.exec(  # type: ignore[call-overload]
        select(ChatMessage)
        .where(ChatMessage.project_id == project_id)
        .order_by(ChatMessage.created_at.asc())  # type: ignore[union-attr]
    )
    history_messages = history_result.all()
    history = [{"role": m.role, "content": m.content} for m in history_messages]

    # 2. Load current profile for context
    profile_result = await db.exec(  # type: ignore[call-overload]
        select(ProjectProfile).where(ProjectProfile.project_id == project_id)
    )
    profile = profile_result.first()
    if not profile:
        # Auto-create if somehow missing
        profile = ProjectProfile(project_id=project_id)
        db.add(profile)
        await db.flush()

    current_profile_dict = _profile_to_dict(profile)

    # 3. Call AI
    ai_result = await get_ai_response(history, body.message, current_profile_dict)

    # 4. Save user message
    user_msg = ChatMessage(
        project_id=project_id,
        role="user",
        content=body.message,
    )
    db.add(user_msg)

    # 5. Save assistant message
    assistant_content: str = ai_result.get("message", "")
    assistant_msg = ChatMessage(
        project_id=project_id,
        role="assistant",
        content=assistant_content,
    )
    db.add(assistant_msg)

    # 6. Merge profile_update into profile if non-empty
    profile_update: dict[str, Any] = ai_result.get("profile_update", {})
    if profile_update:
        for raw_key, value in profile_update.items():
            # Normalise camelCase keys from AI
            field = _to_snake_case(raw_key)
            if field not in _ALL_PROFILE_FIELDS:
                continue
            # Ensure list fields are actually lists
            if field in _LIST_PROFILE_FIELDS:
                if isinstance(value, str):
                    value = [v.strip() for v in value.split(",") if v.strip()]
                elif not isinstance(value, list):
                    value = []
            setattr(profile, field, value)
        profile.updated_at = datetime.utcnow()
        db.add(profile)

    await db.commit()

    return ChatResponse(
        message=assistant_content,
        profile_update=profile_update,
        is_profile_complete=bool(ai_result.get("is_profile_complete", False)),
    )


@router.get("/{project_id}/chat/history", response_model=list[ChatMessageOut])
async def get_chat_history(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[ChatMessageOut]:
    await _get_project_or_404(project_id, db)

    result = await db.exec(  # type: ignore[call-overload]
        select(ChatMessage)
        .where(ChatMessage.project_id == project_id)
        .order_by(ChatMessage.created_at.asc())  # type: ignore[union-attr]
    )
    messages = result.all()
    return [ChatMessageOut.model_validate(m) for m in messages]


@router.delete("/{project_id}/chat", status_code=204)
async def clear_chat_history(
    project_id: str,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> None:
    await _get_project_or_404(project_id, db)

    result = await db.exec(  # type: ignore[call-overload]
        select(ChatMessage).where(ChatMessage.project_id == project_id)
    )
    for msg in result.all():
        await db.delete(msg)

    await db.commit()
