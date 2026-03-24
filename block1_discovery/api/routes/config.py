"""Config management routes — supports all sources dynamically."""

from __future__ import annotations

from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, HTTPException

from api.dependencies import get_config_dir
from api.auth.dependencies import get_current_user, require_admin
from core.auth_models import User
from api.schemas import AllSourcesConfig, FiltersConfig, OutputConfig, SourceConfig

router = APIRouter(prefix="/config", tags=["config"])

# Source IDs that have a known YAML file
_SOURCE_FILES = {
    "google_maps": "google_maps.yaml",
    "osm":         "osm.yaml",
}


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open() as f:
        return yaml.safe_load(f) or {}


def _save_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)


def _source_path(config_dir: Path, source_id: str) -> Path:
    filename = _SOURCE_FILES.get(source_id, f"{source_id}.yaml")
    return config_dir / "sources" / filename


# ---------------------------------------------------------------------------
# All sources
# ---------------------------------------------------------------------------


@router.get("/sources", response_model=AllSourcesConfig)
async def get_all_sources_config(
    config_dir: Path = Depends(get_config_dir),
    _: User = Depends(get_current_user),
) -> AllSourcesConfig:
    """Return config for every known source."""
    result: dict[str, SourceConfig] = {}
    for source_id, filename in _SOURCE_FILES.items():
        path = config_dir / "sources" / filename
        data = _load_yaml(path)
        if data:
            try:
                result[source_id] = SourceConfig(**data)
            except Exception:
                pass  # skip malformed config
    return AllSourcesConfig(sources=result)


# ---------------------------------------------------------------------------
# Per-source endpoints
# ---------------------------------------------------------------------------


@router.get("/sources/{source_id}", response_model=SourceConfig)
async def get_source_config(
    source_id: str,
    config_dir: Path = Depends(get_config_dir),
    _: User = Depends(get_current_user),
) -> SourceConfig:
    path = _source_path(config_dir, source_id)
    data = _load_yaml(path)
    if not data:
        raise HTTPException(status_code=404, detail=f"Config for '{source_id}' not found")
    return SourceConfig(**data)


@router.put("/sources/{source_id}", response_model=SourceConfig)
async def update_source_config(
    source_id: str,
    body: SourceConfig,
    config_dir: Path = Depends(get_config_dir),
    _: User = Depends(require_admin),
) -> SourceConfig:
    path = _source_path(config_dir, source_id)
    # Preserve any existing keys not in SourceConfig (e.g. api_key placeholder comments)
    existing = _load_yaml(path)
    merged = {**existing, **body.model_dump(exclude_none=False)}
    _save_yaml(path, merged)
    return body


# ---------------------------------------------------------------------------
# Filters config
# ---------------------------------------------------------------------------


@router.get("/filters", response_model=FiltersConfig)
async def get_filters_config(
    config_dir: Path = Depends(get_config_dir),
    _: User = Depends(get_current_user),
) -> FiltersConfig:
    data = _load_yaml(config_dir / "filters.yaml")
    if isinstance(data, list):
        return FiltersConfig(filters=data)
    return FiltersConfig(**data) if data else FiltersConfig()


@router.put("/filters", response_model=FiltersConfig)
async def update_filters_config(
    body: FiltersConfig,
    config_dir: Path = Depends(get_config_dir),
    _: User = Depends(require_admin),
) -> FiltersConfig:
    filters_path = config_dir / "filters.yaml"
    existing = _load_yaml(filters_path)
    if isinstance(existing, list):
        _save_yaml(filters_path, [f.model_dump() for f in body.filters])
    else:
        _save_yaml(filters_path, {**existing, **body.model_dump()})
    return body


# ---------------------------------------------------------------------------
# Output config
# ---------------------------------------------------------------------------


@router.get("/output", response_model=OutputConfig)
async def get_output_config(
    config_dir: Path = Depends(get_config_dir),
    _: User = Depends(get_current_user),
) -> OutputConfig:
    data = _load_yaml(config_dir / "output.yaml")
    if not data:
        raise HTTPException(status_code=404, detail="Output config not found")
    return OutputConfig(**data)


@router.put("/output", response_model=OutputConfig)
async def update_output_config(
    body: OutputConfig,
    config_dir: Path = Depends(get_config_dir),
    _: User = Depends(require_admin),
) -> OutputConfig:
    _save_yaml(config_dir / "output.yaml", body.model_dump())
    return body
