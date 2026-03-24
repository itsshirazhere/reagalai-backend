"""
Entrypoint for Block 1 Discovery.

Usage:
    uv run python main.py
    uv run python main.py --config-dir config
    uv run python main.py --prefect   # run as Prefect flow
"""

from __future__ import annotations

import argparse
import asyncio
import sys

import structlog
from dotenv import load_dotenv

load_dotenv()

log = structlog.get_logger(__name__)


def _configure_logging(level: str) -> None:
    import logging
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer() if sys.stdout.isatty()
            else structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(),
    )


async def _load_project_profile(project_id: str) -> dict | None:
    """Load ProjectProfile from SQLite and return as plain dict for the container."""
    try:
        from pathlib import Path
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from sqlmodel.ext.asyncio.session import AsyncSession
        from sqlmodel import select
        from core.models import ProjectProfile

        db_path = Path(__file__).parent / "block1_discovery.db"
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", echo=False)
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async with factory() as session:
            result = await session.exec(
                select(ProjectProfile).where(ProjectProfile.project_id == project_id)
            )
            profile = result.first()
            if not profile:
                log.warning("project_profile_not_found", project_id=project_id)
                return None

            data = {
                "service_name":            profile.service_name,
                "service_description":     profile.service_description,
                "price_range":             profile.price_range,
                "target_industries":       list(profile.target_industries or []),
                "target_locations":        list(profile.target_locations or []),
                "target_company_size":     profile.target_company_size,
                "ideal_contact_role":      profile.ideal_contact_role,
                "search_keywords":         list(profile.search_keywords or []),
                "exclude_keywords":        list(profile.exclude_keywords or []),
                "ideal_client_description": profile.ideal_client_description,
                "pain_points":             list(profile.pain_points or []),
                "positive_signals":        list(profile.positive_signals or []),
                "negative_signals":        list(profile.negative_signals or []),
            }
            log.info(
                "project_profile_loaded",
                project_id=project_id,
                keywords=data["search_keywords"],
                locations=data["target_locations"],
            )
            return data

    except Exception as exc:
        log.warning("profile_load_failed", project_id=project_id, error=str(exc))
        return None


async def _run(config_dir: str, use_prefect: bool, project_id: str | None = None) -> None:
    from container import Container

    # Load the project ICP profile so the container can drive queries + scoring from it
    profile: dict | None = None
    if project_id:
        profile = await _load_project_profile(project_id)

    container = Container(config_dir=config_dir)
    engine, repository = container.build(project_id=project_id, profile=profile)

    await repository.init_db()
    log.info("db_initialised")

    if use_prefect:
        from pipeline.engine import run_discovery_flow
        output = await run_discovery_flow(engine)
    else:
        output = await engine.run()

    log.info("done", output=output)


def main() -> None:
    parser = argparse.ArgumentParser(description="Block 1: Client Discovery")
    parser.add_argument("--config-dir", default="config", help="Path to config directory")
    parser.add_argument("--prefect", action="store_true", help="Run as a Prefect flow")
    parser.add_argument("--log-level", default="INFO", help="Logging level")
    parser.add_argument("--project-id", default=None, help="Tag leads with this project ID")
    args = parser.parse_args()

    _configure_logging(args.log_level)
    asyncio.run(_run(args.config_dir, args.prefect, args.project_id))


if __name__ == "__main__":
    main()
