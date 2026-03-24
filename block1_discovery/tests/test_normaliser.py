"""Unit tests for pipeline/normaliser.py."""

import pytest
from pipeline.normaliser import Normaliser
from core.models import RawRecord
from core.exceptions import NormalisationError


GOOGLE_MAPS_CONFIG = {
    "field_mapping": {
        "company_name": "name",
        "website": "website",
        "phone": "formatted_phone_number",
        "location": "formatted_address",
        "rating": "rating",
        "review_count": "user_ratings_total",
    }
}


def make_normaliser() -> Normaliser:
    return Normaliser(source_configs={"google_maps": GOOGLE_MAPS_CONFIG})


def test_normalise_maps_standard_fields():
    normaliser = make_normaliser()
    raw = RawRecord(
        source_id="google_maps",
        data={
            "name": "Acme Web Design",
            "website": "https://acme.com",
            "formatted_phone_number": "+44 161 123 4567",
            "formatted_address": "Manchester, UK",
            "rating": 4.2,
            "user_ratings_total": 38,
        },
    )
    result = normaliser.normalise(raw, "google_maps")
    assert result.company_name == "Acme Web Design"
    assert result.website == "https://acme.com"
    assert result.phone == "+44 161 123 4567"
    assert result.location == "Manchester, UK"
    assert result.rating == 4.2
    assert result.review_count == 38


def test_normalise_unknown_fields_go_to_extra():
    normaliser = make_normaliser()
    raw = RawRecord(
        source_id="google_maps",
        data={
            "name": "Beta Studio",
            "website": "https://beta.io",
            "place_id": "ChIJabc123",
            "business_status": "OPERATIONAL",
        },
    )
    result = normaliser.normalise(raw, "google_maps")
    assert result.company_name == "Beta Studio"
    assert "place_id" in result.extra
    assert result.extra["place_id"] == "ChIJabc123"
    assert "business_status" in result.extra


def test_normalise_missing_source_raises():
    normaliser = make_normaliser()
    raw = RawRecord(source_id="unknown_source", data={"name": "X"})
    with pytest.raises(NormalisationError):
        normaliser.normalise(raw, "unknown_source")


def test_normalise_partial_data_no_crash():
    normaliser = make_normaliser()
    raw = RawRecord(source_id="google_maps", data={"name": "Solo Studio"})
    result = normaliser.normalise(raw, "google_maps")
    assert result.company_name == "Solo Studio"
    assert result.website is None
    assert result.rating is None


def test_normalise_rating_coerced_to_float():
    normaliser = make_normaliser()
    raw = RawRecord(
        source_id="google_maps",
        data={"name": "Studio", "rating": "3.8"},
    )
    result = normaliser.normalise(raw, "google_maps")
    assert isinstance(result.rating, float)
    assert result.rating == 3.8


def test_normalise_raw_data_preserved():
    normaliser = make_normaliser()
    original_data = {"name": "Studio", "website": "https://x.com", "place_id": "xyz"}
    raw = RawRecord(source_id="google_maps", data=original_data)
    result = normaliser.normalise(raw, "google_maps")
    assert result.raw_data == original_data
