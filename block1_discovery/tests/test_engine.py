"""Unit tests for pipeline/engine.py — all dependencies are mocked interfaces."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from pipeline.engine import DiscoveryEngine
from core.models import CompanyRecord, RawRecord, NormalisedRecord, ScoreResult


def _make_raw(name: str) -> RawRecord:
    return RawRecord(source_id="google_maps", data={"name": name, "website": f"https://{name}.com"})


def _make_normed(name: str) -> NormalisedRecord:
    return NormalisedRecord(
        source_id="google_maps",
        company_name=name,
        website=f"https://{name}.com",
        raw_data={"name": name},
    )


def _make_company(name: str) -> CompanyRecord:
    return CompanyRecord(
        source="google_maps",
        company_name=name,
        website=f"https://{name}.com",
        signals=[],
        raw_data={},
    )


def make_engine(source_records=None, score=1.2, passes=True):
    source = AsyncMock()
    source.source_id = "google_maps"

    raws = source_records or [_make_raw("Acme"), _make_raw("Beta")]
    source.fetch.return_value = raws

    normaliser = MagicMock()
    normaliser.normalise.side_effect = lambda raw, sid: _make_normed(raw.data["name"])

    scorer = AsyncMock()
    scorer.score.return_value = ScoreResult(
        score=score if passes else 0.0,
        fit_reason="Good fit." if passes else "Dropped: required.",
        signals=["test_signal"] if passes else [],
    )

    repository = AsyncMock()
    exporter = AsyncMock()
    exporter.export.return_value = "./output/leads.csv"

    source_configs = {
        "google_maps": {
            "enabled": True,
            "query": {"category": "web design", "location": "Manchester"},
        }
    }

    engine = DiscoveryEngine(
        sources=[source],
        normaliser=normaliser,
        scorer=scorer,
        repository=repository,
        exporter=exporter,
        source_configs=source_configs,
    )
    return engine, source, normaliser, scorer, repository, exporter


@pytest.mark.asyncio
async def test_engine_runs_full_pipeline():
    engine, source, normaliser, scorer, repository, exporter = make_engine()
    output = await engine.run()
    source.connect.assert_called_once()
    source.fetch.assert_called_once()
    source.disconnect.assert_called_once()
    assert scorer.score.call_count == 2
    repository.save_batch.assert_called_once()
    exporter.export.assert_called_once()
    assert output == "./output/leads.csv"


@pytest.mark.asyncio
async def test_engine_drops_records_with_zero_score():
    engine, *_, repository, exporter = make_engine(passes=False)
    await engine.run()
    # All records dropped — save_batch called with empty list
    saved = repository.save_batch.call_args[0][0]
    assert len(saved) == 0


@pytest.mark.asyncio
async def test_engine_skips_disabled_source():
    engine, source, *_ = make_engine()
    engine._source_configs["google_maps"]["enabled"] = False
    await engine.run()
    source.connect.assert_not_called()
    source.fetch.assert_not_called()


@pytest.mark.asyncio
async def test_engine_skips_records_without_name():
    engine, source, normaliser, *_ = make_engine()
    no_name = NormalisedRecord(source_id="google_maps", company_name=None, raw_data={})
    normaliser.normalise.return_value = no_name
    output = await engine.run()
    assert output == "./output/leads.csv"


@pytest.mark.asyncio
async def test_engine_sorts_by_score_descending():
    engine, source, normaliser, scorer, repository, _ = make_engine()
    scores = [0.8, 1.5, 1.1]
    scorer.score.side_effect = [
        ScoreResult(score=s, fit_reason="ok", signals=[]) for s in scores
    ]
    source.fetch.return_value = [_make_raw(f"Co{i}") for i in range(3)]
    await engine.run()
    saved: list[CompanyRecord] = repository.save_batch.call_args[0][0]
    result_scores = [r.score for r in saved]
    assert result_scores == sorted(result_scores, reverse=True)
