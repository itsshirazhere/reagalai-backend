"""
Scorer implementations — both implement IScorer and are composable.

RuleBasedScorer: deterministic, config-driven, fast.
AIScorer: sends CompanyRecord to LiteLLM, gets back structured JSON.
CompositeScorer: runs RuleBasedScorer first, then optionally AIScorer.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from core.exceptions import AIProviderError, ParseError
from core.interfaces import IAIProvider, IRuleEngine, IScorer
from core.models import CompanyRecord, NormalisedRecord, ScoreResult

log = structlog.get_logger(__name__)


class RuleBasedScorer:
    """Scores CompanyRecord using IRuleEngine rules. Starts at 1.0, applies deltas."""

    def __init__(self, rule_engine: IRuleEngine) -> None:
        self._rules = rule_engine

    async def score(self, record: CompanyRecord) -> ScoreResult:
        """Convert CompanyRecord back to NormalisedRecord-like dict and evaluate."""
        normed = _company_to_normalised(record)
        passes, delta, signals = self._rules.evaluate(normed)

        # Records that fail required rules are scored 0.0 — engine will drop them.
        if not passes:
            return ScoreResult(
                score=0.0,
                fit_reason="Dropped: failed one or more required filters.",
                signals=signals,
            )

        score = max(0.0, min(2.0, 1.0 + delta))
        fit_reason = _build_fit_reason(signals, score)
        return ScoreResult(score=score, fit_reason=fit_reason, signals=signals)


class AIScorer:
    """Uses LiteLLM to score and explain a CompanyRecord. Optional layer."""

    def __init__(
        self,
        ai_provider: IAIProvider,
        model: str,
        prompt_template: str,
    ) -> None:
        self._ai = ai_provider
        self._model = model
        self._prompt_template = prompt_template

    async def score(self, record: CompanyRecord) -> ScoreResult:
        replacements = {
            "{company_name}": record.company_name,
            "{website}": record.website or "N/A",
            "{location}": record.location or "N/A",
            "{phone}": record.phone or "N/A",
            "{signals}": ", ".join(record.signals) if record.signals else "none",
            "{current_score}": str(record.score or 1.0),
        }
        prompt = self._prompt_template
        for placeholder, value in replacements.items():
            prompt = prompt.replace(placeholder, value)
        try:
            raw = await self._ai.complete(
                prompt=prompt,
                model=self._model,
                response_format={"type": "json_object"},
            )
            data = json.loads(raw)
            score = float(data.get("score", record.score or 1.0))
            fit_reason = str(data.get("fit_reason", ""))
            signals = list(data.get("signals", []))
            return ScoreResult(score=score, fit_reason=fit_reason, signals=signals)
        except (AIProviderError, json.JSONDecodeError, KeyError) as exc:
            log.warning("ai_scorer_failed", error=str(exc), company=record.company_name)
            # Graceful fallback: return current score unchanged
            return ScoreResult(
                score=record.score or 1.0,
                fit_reason=record.fit_reason or "AI scoring unavailable.",
                signals=record.signals or [],
            )


class CompositeScorer:
    """Runs RuleBasedScorer, then optionally AIScorer if enabled in config."""

    def __init__(
        self,
        rule_scorer: RuleBasedScorer,
        ai_scorer: AIScorer | None = None,
        ai_enabled: bool = False,
    ) -> None:
        self._rule_scorer = rule_scorer
        self._ai_scorer = ai_scorer
        self._ai_enabled = ai_enabled

    async def score(self, record: CompanyRecord) -> ScoreResult:
        result = await self._rule_scorer.score(record)

        # Dropped by rules — don't bother calling AI
        if result.score == 0.0 and "Dropped" in result.fit_reason:
            return result

        if self._ai_enabled and self._ai_scorer:
            # Attach rule result first so AI sees it
            record.score = result.score
            record.signals = result.signals
            record.fit_reason = result.fit_reason
            result = await self._ai_scorer.score(record)

        return result


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _company_to_normalised(record: CompanyRecord) -> NormalisedRecord:
    """Lightweight conversion so RuleEngine can evaluate a CompanyRecord."""
    from core.models import NormalisedRecord

    return NormalisedRecord(
        source_id=record.source,
        company_name=record.company_name,
        website=record.website,
        phone=record.phone,
        location=record.location,
        contact_name=record.contact_name,
        contact_linkedin=record.contact_linkedin,
        raw_data=record.raw_data,
        extra=record.raw_data,  # expose all raw fields to rule engine
    )


def _build_fit_reason(signals: list[str], score: float) -> str:
    if not signals:
        return f"Passed all filters with score {score:.2f}. No notable signals."
    return f"Score {score:.2f}. Signals: {', '.join(signals)}."
