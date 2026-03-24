"""
RuleEngine — parses and evaluates filter rules from config/filters.yaml.

Rules are pure config — no logic lives here beyond operator dispatch.
Returns (passes_required, score_delta, signals) for each record.
"""

from __future__ import annotations

from typing import Any

import structlog

from core.exceptions import ConfigError
from core.interfaces import IRuleEngine
from core.models import NormalisedRecord

log = structlog.get_logger(__name__)

# Supported operators
_OPERATORS = frozenset(
    {
        "exists",
        "not_exists",
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "contains",
        "not_contains",
        "contains_any",
        "not_contains_any",
    }
)


def _get_field(record: NormalisedRecord, field: str) -> Any:
    """Fetch a field from the record, checking both named attrs and extra dict."""
    value = getattr(record, field, None)
    if value is None:
        value = record.extra.get(field)
    return value


def _apply_operator(operator: str, value: Any, rule_value: Any) -> bool:
    if operator == "exists":
        return value is not None and value != ""
    if operator == "not_exists":
        return value is None or value == ""
    if value is None:
        return False
    if operator == "eq":
        return value == rule_value
    if operator == "neq":
        return value != rule_value
    if operator == "gt":
        return float(value) > float(rule_value)
    if operator == "gte":
        return float(value) >= float(rule_value)
    if operator == "lt":
        return float(value) < float(rule_value)
    if operator == "lte":
        return float(value) <= float(rule_value)
    if operator == "contains":
        return str(rule_value).lower() in str(value).lower()
    if operator == "not_contains":
        return str(rule_value).lower() not in str(value).lower()
    if operator == "contains_any":
        return any(str(v).lower() in str(value).lower() for v in rule_value)
    if operator == "not_contains_any":
        return not any(str(v).lower() in str(value).lower() for v in rule_value)
    return False


class RuleEngine:
    """Evaluates rules loaded from config/filters.yaml."""

    def __init__(self, rules: list[dict[str, Any]]) -> None:
        """rules: the list under the 'filters' key in filters.yaml."""
        self._rules = self._validate_rules(rules)

    def _validate_rules(self, rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        validated = []
        for rule in rules:
            name = rule.get("name")
            operator = rule.get("operator")
            if not name:
                raise ConfigError("filters.yaml", "Rule missing 'name' field")
            if not operator:
                raise ConfigError("filters.yaml", f"Rule '{name}' missing 'operator' field")
            if operator not in _OPERATORS:
                raise ConfigError(
                    "filters.yaml", f"Rule '{name}' has unknown operator '{operator}'"
                )
            validated.append(rule)
        return validated

    def evaluate(self, record: NormalisedRecord) -> tuple[bool, float, list[str]]:
        """Evaluate all rules. Returns (passes_required, score_delta, signals)."""
        passes_required = True
        score_delta = 0.0
        signals: list[str] = []

        for rule in self._rules:
            name: str = rule["name"]
            field: str = rule.get("field", "")
            operator: str = rule["operator"]
            rule_value: Any = rule.get("value")
            required: bool = rule.get("required", False)
            penalty: float = float(rule.get("penalty", 0.0))
            bonus: float = float(rule.get("bonus", 0.0))

            field_value = _get_field(record, field)
            matched = _apply_operator(operator, field_value, rule_value)

            if required and not matched:
                passes_required = False
                log.debug("rule_required_failed", rule=name, company=record.company_name)
                continue

            if matched:
                if bonus:
                    score_delta += bonus
                    signals.append(name)
                    log.debug("rule_bonus", rule=name, bonus=bonus, company=record.company_name)
            else:
                if penalty:
                    score_delta -= penalty
                    signals.append(name)
                    log.debug("rule_penalty", rule=name, penalty=penalty, company=record.company_name)

        return passes_required, score_delta, signals
