"""Unit tests for pipeline/scorer.py — uses mock interfaces."""

import pytest
from unittest.mock import AsyncMock, MagicMock
from pipeline.scorer import RuleBasedScorer, AIScorer, CompositeScorer
from core.models import CompanyRecord, ScoreResult


def make_company(**kwargs) -> CompanyRecord:
    defaults = dict(
        source="google_maps",
        company_name="Acme Web",
        website="https://acme.com",
        signals=[],
        raw_data={},
    )
    defaults.update(kwargs)
    return CompanyRecord(**defaults)


def make_rule_engine(passes=True, delta=0.0, signals=None):
    mock = MagicMock()
    mock.evaluate.return_value = (passes, delta, signals or [])
    return mock


@pytest.mark.asyncio
async def test_rule_scorer_passes_with_bonus():
    rule_engine = make_rule_engine(passes=True, delta=0.3, signals=["low_rating"])
    scorer = RuleBasedScorer(rule_engine=rule_engine)
    record = make_company()
    result = await scorer.score(record)
    assert result.score == pytest.approx(1.3)
    assert "low_rating" in result.signals


@pytest.mark.asyncio
async def test_rule_scorer_drops_failed_required():
    rule_engine = make_rule_engine(passes=False, delta=0.0, signals=[])
    scorer = RuleBasedScorer(rule_engine=rule_engine)
    result = await scorer.score(make_company())
    assert result.score == 0.0
    assert "Dropped" in result.fit_reason


@pytest.mark.asyncio
async def test_rule_scorer_clamps_score_at_2():
    rule_engine = make_rule_engine(passes=True, delta=1.5)
    scorer = RuleBasedScorer(rule_engine=rule_engine)
    result = await scorer.score(make_company())
    assert result.score <= 2.0


@pytest.mark.asyncio
async def test_composite_scorer_ai_disabled():
    rule_engine = make_rule_engine(passes=True, delta=0.2, signals=["sig1"])
    rule_scorer = RuleBasedScorer(rule_engine=rule_engine)
    ai_scorer = AsyncMock()
    scorer = CompositeScorer(rule_scorer=rule_scorer, ai_scorer=ai_scorer, ai_enabled=False)
    result = await scorer.score(make_company())
    ai_scorer.score.assert_not_called()
    assert result.score == pytest.approx(1.2)


@pytest.mark.asyncio
async def test_composite_scorer_ai_called_when_enabled():
    rule_engine = make_rule_engine(passes=True, delta=0.0)
    rule_scorer = RuleBasedScorer(rule_engine=rule_engine)
    ai_scorer = AsyncMock()
    ai_scorer.score.return_value = ScoreResult(
        score=1.5, fit_reason="AI says yes.", signals=["ai_signal"]
    )
    scorer = CompositeScorer(rule_scorer=rule_scorer, ai_scorer=ai_scorer, ai_enabled=True)
    result = await scorer.score(make_company())
    ai_scorer.score.assert_called_once()
    assert result.score == pytest.approx(1.5)
    assert "ai_signal" in result.signals


@pytest.mark.asyncio
async def test_composite_scorer_skips_ai_for_dropped_record():
    rule_engine = make_rule_engine(passes=False)
    rule_scorer = RuleBasedScorer(rule_engine=rule_engine)
    ai_scorer = AsyncMock()
    scorer = CompositeScorer(rule_scorer=rule_scorer, ai_scorer=ai_scorer, ai_enabled=True)
    result = await scorer.score(make_company())
    ai_scorer.score.assert_not_called()
    assert result.score == 0.0
