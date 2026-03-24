"""Unit tests for core/models.py."""

import pytest
from core.models import CompanyRecord, NormalisedRecord, RawRecord, HttpResponse, ScoreResult


def test_company_record_defaults():
    record = CompanyRecord(source="google_maps", company_name="Acme")
    assert record.status == "new"
    assert record.signals == []
    assert record.raw_data == {}
    assert record.score is None
    assert record.id is not None


def test_company_record_unique_ids():
    r1 = CompanyRecord(source="test", company_name="A")
    r2 = CompanyRecord(source="test", company_name="B")
    assert r1.id != r2.id


def test_normalised_record_extra_defaults_empty():
    nr = NormalisedRecord(source_id="test")
    assert nr.extra == {}
    assert nr.raw_data == {}


def test_raw_record_preserves_data():
    data = {"name": "X", "nested": {"a": 1}}
    raw = RawRecord(source_id="src", data=data)
    assert raw.data == data


def test_http_response_defaults():
    resp = HttpResponse(status_code=200)
    assert resp.text == ""
    assert resp.json_data is None
    assert resp.headers == {}


def test_score_result_signals_default_empty():
    sr = ScoreResult(score=1.2, fit_reason="Good.")
    assert sr.signals == []
