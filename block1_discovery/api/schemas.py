"""Pydantic schemas for the Reagal AI API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Lead schemas
# ---------------------------------------------------------------------------


class LeadOut(BaseModel):
    id: str
    source: str
    company_name: str
    website: str | None = None
    contact_name: str | None = None
    contact_linkedin: str | None = None
    location: str | None = None
    phone: str | None = None
    signals: list[str] = Field(default_factory=list)
    score: float | None = None
    fit_reason: str | None = None
    collected_at: datetime
    status: str

    model_config = {"from_attributes": True}


class LeadList(BaseModel):
    items: list[LeadOut]
    total: int
    page: int
    page_size: int
    pages: int


class LeadStatusUpdate(BaseModel):
    status: Literal["new", "scored", "exported", "contacted"]


# ---------------------------------------------------------------------------
# Pipeline schemas
# ---------------------------------------------------------------------------


class PipelineRunRequest(BaseModel):
    config_dir: str = "config"
    query_override: dict[str, Any] | None = None
    use_prefect: bool = False
    project_id: str | None = None


class PipelineStatus(BaseModel):
    state: Literal["idle", "running", "completed", "failed"]
    run_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    leads_found: int = 0
    error: str | None = None
    logs: list[str] = Field(default_factory=list)
    progress: int = 0       # 0–100
    step: str = ""          # human-readable current stage label


class PipelineRun(BaseModel):
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    duration_seconds: float | None = None
    leads_found: int = 0
    status: Literal["running", "completed", "failed"]
    error: str | None = None


class PipelineHistory(BaseModel):
    runs: list[PipelineRun]


class PipelineStats(BaseModel):
    total_leads: int
    avg_score: float | None
    high_score_leads: int
    by_status: dict[str, int]
    by_source: dict[str, int]
    last_run_at: datetime | None


# ---------------------------------------------------------------------------
# Config schemas — sources
# ---------------------------------------------------------------------------


class SourceQueryConfig(BaseModel):
    category: str = ""
    location: str = ""
    radius_meters: int = 20000
    max_results: int = 50


class SourceConfig(BaseModel):
    """Generic per-source config (covers Google Maps, Yelp, OSM, …)."""
    source: str
    enabled: bool
    client: str = "stealth_http"
    query: SourceQueryConfig = Field(default_factory=SourceQueryConfig)
    field_mapping: dict[str, str] = Field(default_factory=dict)
    rate_limit: dict[str, Any] = Field(default_factory=dict)


class AllSourcesConfig(BaseModel):
    """Map of source_id → SourceConfig returned by GET /config/sources."""
    sources: dict[str, SourceConfig]


# ---------------------------------------------------------------------------
# Config schemas — filters & output
# ---------------------------------------------------------------------------


class FilterRule(BaseModel):
    name: str
    field: str
    operator: str
    value: Any = None
    required: bool = False
    penalty: float | None = None
    bonus: float | None = None


class FiltersConfig(BaseModel):
    filters: list[FilterRule] = Field(default_factory=list)
    ai_scoring: dict[str, Any] = Field(default_factory=dict)


class OutputConfig(BaseModel):
    format: Literal["csv", "json"] = "csv"
    output_path: str = "./output/leads.csv"
    include_raw_data: bool = False
    include_fields: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Project schemas
# ---------------------------------------------------------------------------


class ProjectOut(BaseModel):
    id: str
    name: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ProjectCreate(BaseModel):
    name: str


class ProjectProfileOut(BaseModel):
    id: str
    project_id: str
    service_name: str | None
    service_description: str | None
    price_range: str | None
    target_industries: list[str]
    target_locations: list[str]
    target_company_size: str | None
    ideal_contact_role: str | None
    search_keywords: list[str]
    exclude_keywords: list[str]
    ideal_client_description: str | None
    pain_points: list[str]
    positive_signals: list[str]
    negative_signals: list[str]
    updated_at: datetime

    model_config = {"from_attributes": True}


class ProjectProfileUpdate(BaseModel):
    service_name: str | None = None
    service_description: str | None = None
    price_range: str | None = None
    target_industries: list[str] = Field(default_factory=list)
    target_locations: list[str] = Field(default_factory=list)
    target_company_size: str | None = None
    ideal_contact_role: str | None = None
    search_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    ideal_client_description: str | None = None
    pain_points: list[str] = Field(default_factory=list)
    positive_signals: list[str] = Field(default_factory=list)
    negative_signals: list[str] = Field(default_factory=list)


class ChatMessageOut(BaseModel):
    id: str
    role: str
    content: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    message: str
    profile_update: dict[str, Any] = Field(default_factory=dict)
    is_profile_complete: bool = False


class ProjectStats(BaseModel):
    total_leads: int
    avg_score: float | None
    high_score_leads: int
    by_status: dict[str, int]
    by_source: dict[str, int]
    last_run_at: datetime | None
