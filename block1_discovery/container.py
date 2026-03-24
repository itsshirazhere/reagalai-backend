"""
Dependency Injection Container — the ONLY file that imports concrete classes.

Swapping any layer = one line change here.
Engine and pipeline receive interfaces only.

Source discovery is automatic: every .yaml in config/sources/ that has
`enabled: true` is wired to its corresponding source class.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import structlog
import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

log = structlog.get_logger(__name__)


# ─── App Config ──────────────────────────────────────────────────────────────

class AppSettings(BaseSettings):
    """Typed config loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    google_places_api_key: str = ""
    ollama_base_url:       str = "http://localhost:11434"
    database_url:          str = "sqlite:///./block1_discovery.db"
    log_level:             str = "INFO"


def _load_yaml(path: str) -> dict[str, Any]:
    with open(path, "r") as f:
        return yaml.safe_load(f) or {}


# ─── Container ───────────────────────────────────────────────────────────────

class Container:
    """Builds and wires all components. Call build() once at startup."""

    def __init__(self, config_dir: str = "config") -> None:
        self._config_dir = config_dir
        self._settings = AppSettings()

    def build(self, project_id: str | None = None, profile: dict | None = None):
        """Build the DiscoveryEngine with all dependencies wired."""
        # Lazy imports — only container.py touches concrete classes
        from infrastructure.http.rate_limiter import TokenBucketRateLimiter
        from infrastructure.http.stealth_http_client import StealthHttpClient
        from infrastructure.http.playwright_client import PlaywrightClient
        from infrastructure.ai.ollama_provider import OllamaProvider
        from infrastructure.storage.sqlite_repository import SQLiteRepository
        from infrastructure.export.csv_exporter import CSVExporter
        from infrastructure.export.json_exporter import JSONExporter
        from pipeline.normaliser import Normaliser
        from pipeline.rule_engine import RuleEngine
        from pipeline.scorer import RuleBasedScorer, AIScorer, CompositeScorer
        from pipeline.engine import DiscoveryEngine
        from sources.google_maps_source import GoogleMapsSource
        from sources.osm_source import OSMSource

        # ── Load configs ──────────────────────────────────────────────────
        app_cfg     = _load_yaml(f"{self._config_dir}/app.yaml")
        filters_cfg = _load_yaml(f"{self._config_dir}/filters.yaml")
        output_cfg  = _load_yaml(f"{self._config_dir}/output.yaml")

        # Auto-discover all source configs from config/sources/*.yaml
        source_configs: dict[str, dict[str, Any]] = {}
        sources_dir = Path(self._config_dir) / "sources"
        for yaml_file in sorted(sources_dir.glob("*.yaml")):
            cfg = _load_yaml(str(yaml_file))
            if cfg:
                source_id = cfg.get("source", yaml_file.stem)
                source_configs[source_id] = cfg
                log.debug("source_config_loaded", source=source_id, enabled=cfg.get("enabled", False))

        # Inject API keys from environment (never hardcode in yaml)
        if "google_maps" in source_configs:
            source_configs["google_maps"]["api_key"] = self._settings.google_places_api_key

        # ── Apply project profile overrides ───────────────────────────────
        if profile:
            _apply_profile_to_sources(profile, source_configs)
            filters_cfg["filters"] = _build_profile_filters(
                profile, filters_cfg.get("filters", [])
            )


        # ── Storage ───────────────────────────────────────────────────────
        repository = SQLiteRepository(database_url=self._settings.database_url)

        # ── Build sources ─────────────────────────────────────────────────
        def _make_http_client(cfg: dict[str, Any]):
            rate_limiter = TokenBucketRateLimiter(cfg.get("rate_limit", {}))
            client_type  = cfg.get("client", "stealth_http")
            if client_type == "playwright":
                return PlaywrightClient(rate_limiter=rate_limiter)
            return StealthHttpClient(rate_limiter=rate_limiter)

        # Registry: source_id → factory(cfg) → ISource
        _source_registry = {
            "google_maps": lambda cfg: GoogleMapsSource(
                http_client=_make_http_client(cfg), config=cfg
            ),
            "osm": lambda cfg: OSMSource(
                http_client=_make_http_client(cfg), config=cfg
            ),
            # UPGRADE: add more sources here (linkedin enrichment, crunchbase, etc.)
        }

        sources = []
        for source_id, cfg in source_configs.items():
            if not cfg.get("enabled", False):
                log.info("source_skipped_disabled", source=source_id)
                continue
            factory = _source_registry.get(source_id)
            if factory is None:
                log.warning("source_unknown", source=source_id)
                continue
            sources.append(factory(cfg))
            log.info("source_wired", source=source_id)

        if not sources:
            log.warning("no_sources_enabled", hint="Set enabled: true in config/sources/*.yaml")

        # ── Normaliser ────────────────────────────────────────────────────
        normaliser = Normaliser(source_configs=source_configs)

        # ── Scoring ───────────────────────────────────────────────────────
        rule_engine = RuleEngine(rules=filters_cfg.get("filters", []))
        rule_scorer = RuleBasedScorer(rule_engine=rule_engine)

        ai_cfg     = filters_cfg.get("ai_scoring", {})
        ai_enabled = ai_cfg.get("enabled", False)
        ai_scorer  = None
        if ai_enabled:
            if profile:
                prompt_template = _build_profile_prompt(profile)
            else:
                prompt_template = self._load_prompt(ai_cfg.get("prompt_template", ""))
            ai_scorer = AIScorer(
                ai_provider=OllamaProvider(base_url=self._settings.ollama_base_url),
                model=ai_cfg.get("model", "ollama/llama3.1"),
                prompt_template=prompt_template,
            )

        scorer = CompositeScorer(
            rule_scorer=rule_scorer,
            ai_scorer=ai_scorer,
            ai_enabled=ai_enabled,
        )

        # ── Exporter ──────────────────────────────────────────────────────
        fmt = output_cfg.get("format", "csv")
        if fmt == "json":
            exporter = JSONExporter(output_config=output_cfg)
        else:
            exporter = CSVExporter(output_config=output_cfg)

        # ── Engine ────────────────────────────────────────────────────────
        engine = DiscoveryEngine(
            sources=sources,
            normaliser=normaliser,
            scorer=scorer,
            repository=repository,
            exporter=exporter,
            source_configs=source_configs,
            project_id=project_id,
        )

        return engine, repository

    def _load_prompt(self, path: str) -> str:

        try:
            with open(path, "r") as f:
                return f.read()
        except FileNotFoundError:
            return (
                "Score this company for web design service needs. "
                "Company: {company_name}, website: {website}, location: {location}. "
                "Signals: {signals}. Current score: {current_score}. "
                "Respond with JSON: {{\"score\": float, \"fit_reason\": string, \"signals\": [string]}}"
            )


# ─── Profile-driven helpers ───────────────────────────────────────────────────

def _apply_profile_to_sources(
    profile: dict[str, Any],
    source_configs: dict[str, dict[str, Any]],
) -> None:
    """Override source query parameters with data from the project ICP profile."""
    keywords  = [k.strip() for k in profile.get("search_keywords", [])  if k.strip()]
    locations = [l.strip() for l in profile.get("target_locations", [])  if l.strip()]
    exclude   = [e.strip() for e in profile.get("exclude_keywords", [])  if e.strip()]

    if "google_maps" in source_configs:
        q = source_configs["google_maps"].setdefault("query", {})
        if keywords:
            q["categories"] = keywords          # multi-query support
            q["category"]   = keywords[0]       # fallback for single
        if locations:
            q["locations"] = locations          # multi-query support
            q["location"]  = locations[0]       # fallback for single
        if exclude:
            source_configs["google_maps"]["exclude_keywords"] = exclude

    if "osm" in source_configs:
        q = source_configs["osm"].setdefault("query", {})
        if keywords:
            q["category"] = keywords[0]
        if locations:
            q["location"] = locations[0]


def _build_profile_filters(
    profile: dict[str, Any],
    base_filters: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return a filter list tailored to the project ICP profile."""
    positive_text = " ".join(profile.get("positive_signals", [])).lower()
    negative_text = " ".join(profile.get("negative_signals", [])).lower()
    pain_text     = " ".join(profile.get("pain_points", [])).lower()
    exclude_kw    = [e.strip() for e in profile.get("exclude_keywords", []) if e.strip()]

    # Detect whether "no website" is a POSITIVE signal for this ICP
    no_website_good = any(kw in positive_text or kw in pain_text for kw in [
        "no website", "no web", "no online", "missing website", "without website",
    ])
    website_bad = any(kw in negative_text for kw in [
        "has website", "good website", "already has", "established web",
    ])

    filters: list[dict[str, Any]] = []
    for rule in base_filters:
        name = rule.get("name", "")
        if name == "has_website":
            if no_website_good:
                # Flip: no website = bonus, website = slight penalty
                filters.append({
                    "name": "no_website_bonus",
                    "field": "website",
                    "operator": "not_exists",
                    "required": False,
                    "bonus": 0.5,
                })
                if website_bad:
                    filters.append({
                        "name": "has_website_penalty",
                        "field": "website",
                        "operator": "exists",
                        "required": False,
                        "penalty": 0.3,
                    })
            else:
                # Keep original rule but never required (don't hard-drop leads)
                rule_copy = {**rule, "required": False}
                filters.append(rule_copy)
            continue
        filters.append(rule)

    # Dynamic exclude-keyword filter from profile
    if exclude_kw:
        filters.append({
            "name": "profile_exclude_keywords",
            "field": "company_name",
            "operator": "not_contains_any",
            "value": exclude_kw,
            "required": True,
        })

    return filters


def _build_profile_prompt(profile: dict[str, Any]) -> str:
    """Build a personalised AI-scorer prompt from the ICP profile."""
    lines: list[str] = [
        "You are a B2B sales qualification assistant.",
        "",
        f"SERVICE BEING SOLD: {profile.get('service_name', 'Business Services')}",
    ]
    if profile.get("service_description"):
        lines.append(f"WHAT IT DOES: {profile['service_description']}")
    if profile.get("ideal_client_description"):
        lines.append(f"IDEAL CLIENT: {profile['ideal_client_description']}")
    if profile.get("target_company_size"):
        lines.append(f"TARGET SIZE: {profile['target_company_size']}")
    if profile.get("positive_signals"):
        lines.append(f"POSITIVE SIGNALS (raise score): {', '.join(profile['positive_signals'])}")
    if profile.get("negative_signals"):
        lines.append(f"NEGATIVE SIGNALS (lower score): {', '.join(profile['negative_signals'])}")
    if profile.get("pain_points"):
        lines.append(f"PAIN POINTS TO DETECT: {', '.join(profile['pain_points'])}")

    lines += [
        "",
        "COMPANY TO EVALUATE:",
        "  Name:     {company_name}",
        "  Website:  {website}",
        "  Location: {location}",
        "  Phone:    {phone}",
        "  Signals already detected: {signals}",
        "  Current rule score: {current_score}",
        "",
        "Score 0.0–2.0 where 2.0 = perfect fit, 0.0 = disqualified.",
        "Be critical. Only high scores (≥1.5) should be for genuinely strong matches.",
        "",
        "Respond ONLY with valid JSON:",
        '{',
        '  "score": <float 0.0–2.0>,',
        '  "fit_reason": "<one clear sentence explaining the score>",',
        '  "signals": ["<signal1>", "<signal2>"]',
        '}',
    ]
    return "\n".join(lines)
