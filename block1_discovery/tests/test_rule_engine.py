"""Unit tests for pipeline/rule_engine.py."""

import pytest
from pipeline.rule_engine import RuleEngine
from core.models import NormalisedRecord
from core.exceptions import ConfigError


def make_record(**kwargs) -> NormalisedRecord:
    defaults = dict(source_id="test", company_name="Test Co")
    defaults.update(kwargs)
    return NormalisedRecord(**defaults)


def test_required_rule_passes():
    engine = RuleEngine([
        {"name": "has_website", "field": "website", "operator": "exists", "required": True},
    ])
    record = make_record(website="https://example.com")
    passes, delta, signals = engine.evaluate(record)
    assert passes is True


def test_required_rule_fails_drops_record():
    engine = RuleEngine([
        {"name": "has_website", "field": "website", "operator": "exists", "required": True},
    ])
    record = make_record(website=None)
    passes, delta, signals = engine.evaluate(record)
    assert passes is False


def test_penalty_applied_when_rule_fails():
    engine = RuleEngine([
        {"name": "min_reviews", "field": "review_count", "operator": "gte",
         "value": 5, "required": False, "penalty": 0.2},
    ])
    record = make_record(review_count=2)
    passes, delta, signals = engine.evaluate(record)
    assert passes is True
    assert delta == pytest.approx(-0.2)
    assert "min_reviews" in signals


def test_bonus_applied_when_rule_matches():
    engine = RuleEngine([
        {"name": "low_rating", "field": "rating", "operator": "lte",
         "value": 3.5, "required": False, "bonus": 0.3},
    ])
    record = make_record(rating=3.0)
    passes, delta, signals = engine.evaluate(record)
    assert delta == pytest.approx(0.3)
    assert "low_rating" in signals


def test_not_contains_any_required():
    engine = RuleEngine([
        {"name": "exclude_chains", "field": "company_name", "operator": "not_contains_any",
         "value": ["McDonald", "Starbucks"], "required": True},
    ])
    chain = make_record(company_name="McDonald's UK")
    indie = make_record(company_name="Indie Studio")
    passes_chain, *_ = engine.evaluate(chain)
    passes_indie, *_ = engine.evaluate(indie)
    assert passes_chain is False
    assert passes_indie is True


def test_unknown_operator_raises():
    with pytest.raises(ConfigError):
        RuleEngine([{"name": "bad", "field": "x", "operator": "flying_kicks"}])


def test_multiple_rules_cumulative_delta():
    engine = RuleEngine([
        {"name": "bonus1", "field": "rating", "operator": "lte",
         "value": 3.5, "bonus": 0.3},
        {"name": "penalty1", "field": "review_count", "operator": "gte",
         "value": 5, "penalty": 0.2},
    ])
    record = make_record(rating=3.0, review_count=2)
    passes, delta, signals = engine.evaluate(record)
    # bonus fires (rating <= 3.5), penalty fires (review_count < 5 so gte fails)
    assert delta == pytest.approx(0.3 - 0.2)
