"""
All data models for Block 1.
CompanyRecord is the fixed contract between all layers and downstream blocks.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlmodel import JSON, Column, Field as SQLField, SQLModel


class RawRecord(BaseModel):
    """Raw dict from a source before field normalisation.

    source_id identifies which field mapping to apply.
    data holds the original payload exactly as received.
    """

    source_id: str
    data: dict[str, Any]


class NormalisedRecord(BaseModel):
    """Source-agnostic record after field mapping is applied.

    Standard fields are populated from the YAML field_mapping.
    Anything not in the mapping lands in extra — nothing is ever lost.
    """

    source_id: str
    company_name: str | None = None
    website: str | None = None
    phone: str | None = None
    location: str | None = None
    contact_name: str | None = None
    contact_linkedin: str | None = None
    rating: float | None = None
    review_count: int | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
    raw_data: dict[str, Any] = Field(default_factory=dict)


class CompanyRecord(SQLModel, table=True):
    """Primary data contract. DB table schema + Pydantic validation model.

    All downstream blocks (Block 2+) depend only on this model.
    Never pass raw dicts between layers.
    """

    __tablename__ = "company_records"

    id: str = SQLField(default_factory=lambda: str(uuid4()), primary_key=True)
    source: str
    company_name: str
    website: str | None = None
    contact_name: str | None = None
    contact_linkedin: str | None = None
    location: str | None = None
    phone: str | None = None
    signals: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    raw_data: dict[str, Any] = SQLField(default_factory=dict, sa_column=Column(JSON))
    score: float | None = None
    fit_reason: str | None = None
    collected_at: datetime = SQLField(default_factory=datetime.utcnow)
    status: str = SQLField(default="new")  # new | scored | exported | contacted
    project_id: Optional[str] = SQLField(default=None, index=True)


# ---------------------------------------------------------------------------
# Project models
# ---------------------------------------------------------------------------


class Project(SQLModel, table=True):
    """A named ICP workspace. All leads, chats, and profiles are scoped to a project."""

    __tablename__ = "projects"

    id: str = SQLField(default_factory=lambda: str(uuid4()), primary_key=True)
    name: str
    user_id: Optional[str] = SQLField(default=None, index=True)  # owning user (None = legacy)
    created_at: datetime = SQLField(default_factory=datetime.utcnow)
    updated_at: datetime = SQLField(default_factory=datetime.utcnow)


class ProjectProfile(SQLModel, table=True):
    """Structured ICP profile extracted from chat, editable by the user."""

    __tablename__ = "project_profiles"

    id: str = SQLField(default_factory=lambda: str(uuid4()), primary_key=True)
    project_id: str = SQLField(index=True)
    # What they sell
    service_name: Optional[str] = None
    service_description: Optional[str] = None
    price_range: Optional[str] = None
    # Who they target
    target_industries: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    target_locations: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    target_company_size: Optional[str] = None
    ideal_contact_role: Optional[str] = None
    # Search params (fed into pipeline)
    search_keywords: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    exclude_keywords: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    # Scoring context
    ideal_client_description: Optional[str] = None
    pain_points: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    positive_signals: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    negative_signals: list[str] = SQLField(default_factory=list, sa_column=Column(JSON))
    updated_at: datetime = SQLField(default_factory=datetime.utcnow)


class ChatMessage(SQLModel, table=True):
    """A single message in a project's conversation with Reagal AI."""

    __tablename__ = "chat_messages"

    id: str = SQLField(default_factory=lambda: str(uuid4()), primary_key=True)
    project_id: str = SQLField(index=True)
    role: str  # "user" | "assistant"
    content: str
    created_at: datetime = SQLField(default_factory=datetime.utcnow)


class HttpResponse(BaseModel):
    """Normalised HTTP response returned by all IHttpClient implementations."""

    status_code: int
    headers: dict[str, str] = Field(default_factory=dict)
    text: str = ""
    json_data: dict[str, Any] | list[Any] | None = None
    url: str = ""


class ScoreResult(BaseModel):
    """Output of IScorer.score(). Attached to CompanyRecord after scoring."""

    score: float
    fit_reason: str
    signals: list[str] = Field(default_factory=list)
