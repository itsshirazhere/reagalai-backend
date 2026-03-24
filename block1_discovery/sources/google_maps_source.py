"""
GoogleMapsSource — ISource using Google Places API (Text Search + Place Details).

No scraping. Uses the official Places API endpoints.
API key loaded from environment via config. Never hardcoded.

Text Search: up to 20 results per page, paginated via next_page_token.
Place Details: called once per result to enrich with all available fields.

Data collected per business:
  Standard:  name, website, phone, address, rating, review_count
  Extra:     international_phone, hours, open_now, price_level, description,
             lat, lng, postcode, city, country, google_maps_url,
             business_status, business_types, vicinity, plus_code
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog

from core.exceptions import ParseError, RateLimitError, SourceAuthError
from core.interfaces import IHttpClient
from core.models import RawRecord
from sources.base_source import BaseSource

log = structlog.get_logger(__name__)

_TEXT_SEARCH_URL  = "https://maps.googleapis.com/maps/api/place/textsearch/json"
_PLACE_DETAILS_URL = "https://maps.googleapis.com/maps/api/place/details/json"

# Every billable field we want. Already paying for Contact + Atmosphere SKUs,
# so include all useful fields within those categories at no extra cost.
_DETAILS_FIELDS = ",".join([
    # Basic (free)
    "name", "place_id", "business_status", "types",
    "formatted_address", "vicinity", "plus_code",
    "geometry", "address_components", "url",
    # Contact SKU (charged per call, not per field)
    "website", "formatted_phone_number", "international_phone_number",
    "opening_hours",
    # Atmosphere SKU
    "rating", "user_ratings_total", "price_level", "editorial_summary",
])


def _flatten_result(result: dict[str, Any]) -> dict[str, Any]:
    """
    Flatten all nested Google Maps structures into a single-level dict.
    This lets the normaliser and AI scorer access every field without
    navigating nested objects.
    """
    flat: dict[str, Any] = {k: v for k, v in result.items()}

    # ── opening_hours ─────────────────────────────────────────────────
    oh = flat.pop("opening_hours", None)
    if isinstance(oh, dict):
        flat["open_now"]       = oh.get("open_now")
        weekdays               = oh.get("weekday_text", [])
        flat["business_hours"] = " | ".join(weekdays) if weekdays else None

    # ── geometry → lat/lng ────────────────────────────────────────────
    geo = flat.pop("geometry", None)
    if isinstance(geo, dict):
        loc            = geo.get("location", {})
        flat["lat"]    = loc.get("lat")
        flat["lng"]    = loc.get("lng")

    # ── address_components → postcode, city, country ──────────────────
    components = flat.pop("address_components", None)
    if isinstance(components, list):
        for comp in components:
            comp_types = comp.get("types", [])
            if "postal_code" in comp_types:
                flat["postcode"] = comp.get("long_name")
            elif "locality" in comp_types or "postal_town" in comp_types:
                flat.setdefault("city", comp.get("long_name"))
            elif "administrative_area_level_2" in comp_types:
                flat.setdefault("region", comp.get("long_name"))
            elif "country" in comp_types:
                flat["country"]      = comp.get("long_name")
                flat["country_code"] = comp.get("short_name")

    # ── editorial_summary → description ───────────────────────────────
    summary = flat.pop("editorial_summary", None)
    if isinstance(summary, dict):
        flat["description"] = summary.get("overview") or summary.get("overview")

    # ── plus_code → single string ─────────────────────────────────────
    pc = flat.pop("plus_code", None)
    if isinstance(pc, dict):
        flat["plus_code"] = pc.get("global_code")

    # ── types list → comma-separated string ───────────────────────────
    types = flat.pop("types", None)
    if isinstance(types, list):
        flat["business_types"] = ", ".join(types)

    # ── use international_phone_number as fallback for phone ──────────
    if not flat.get("formatted_phone_number") and flat.get("international_phone_number"):
        flat["formatted_phone_number"] = flat["international_phone_number"]

    # rename google maps URL key to avoid collision with `website`
    if "url" in flat:
        flat["google_maps_url"] = flat.pop("url")

    return flat


class GoogleMapsSource(BaseSource):
    """Fetches business listings via Google Places Text Search + Place Details."""

    source_id = "google_maps"

    def __init__(self, http_client: IHttpClient, config: dict[str, Any]) -> None:
        super().__init__(http_client, config)
        self._api_key: str = ""

    def _validate_config(self) -> None:
        api_key = self._config.get("api_key") or ""
        if not api_key:
            raise SourceAuthError(self.source_id, "GOOGLE_PLACES_API_KEY is not set")
        self._api_key = api_key

    async def _do_fetch(self, params: dict[str, Any]) -> list[RawRecord]:
        """Run Text Search for each keyword×location pair, enrich via Place Details."""
        query_cfg   = self._config.get("query", {})
        radius      = params.get("radius_meters") or query_cfg.get("radius_meters", 20000)
        max_results = params.get("max_results")  or query_cfg.get("max_results", 50)

        # Support multiple search terms and locations (populated from project profile)
        categories: list[str] = (
            params.get("categories")
            or query_cfg.get("categories")
            or [params.get("category") or query_cfg.get("category", "")]
        )
        locations: list[str] = (
            params.get("locations")
            or query_cfg.get("locations")
            or [params.get("location") or query_cfg.get("location", "")]
        )
        exclude_keywords: list[str] = self._config.get("exclude_keywords", [])

        seen_ids: set[str] = set()
        records:  list[RawRecord] = []

        for category in categories:
            for location in locations:
                query = f"{category} in {location}"
                log.info(
                    "source_fetch_start",
                    source=self.source_id,
                    params={"category": category, "location": location,
                            "radius_meters": radius, "max_results": max_results},
                )
                place_ids = await self._text_search(query, radius, max_results)
                log.info("places_found", count=len(place_ids), query=query)

                for place_id in place_ids:
                    if place_id in seen_ids:
                        continue
                    seen_ids.add(place_id)
                    try:
                        detail = await self._place_details(place_id)
                        # Apply exclude-keyword filter early (saves Place Details API calls)
                        name = detail.get("name", "")
                        if exclude_keywords and any(
                            kw.lower() in name.lower() for kw in exclude_keywords
                        ):
                            log.debug("place_excluded", name=name)
                            continue
                        records.append(RawRecord(source_id=self.source_id, data=detail))
                    except (RateLimitError, SourceAuthError):
                        raise
                    except Exception as exc:
                        log.warning("details_fetch_failed", place_id=place_id, error=str(exc))

        return records

    # ------------------------------------------------------------------
    # Text Search (paginated)
    # ------------------------------------------------------------------

    async def _text_search(self, query: str, radius: int, max_results: int) -> list[str]:
        """Return a list of place_ids via paginated Text Search."""
        place_ids: list[str] = []
        next_page_token: str | None = None

        while len(place_ids) < max_results:
            is_pagination = bool(next_page_token)
            if next_page_token:
                params: dict[str, Any] = {"pagetoken": next_page_token, "key": self._api_key}
                # Google requires a short delay before a next_page_token becomes valid
                await asyncio.sleep(3.0)
            else:
                params = {"query": query, "key": self._api_key}

            resp = await self._http.get(_TEXT_SEARCH_URL, params=params)

            if resp.status_code in (401, 403):
                raise SourceAuthError(self.source_id, f"HTTP {resp.status_code}")

            data = resp.json_data
            if not isinstance(data, dict):
                import json as _json
                try:
                    data = _json.loads(resp.text)
                except Exception:
                    raise ParseError(self.source_id, "Non-dict response from Text Search", resp.text)

            api_status = data.get("status", "")
            if api_status == "REQUEST_DENIED":
                raise SourceAuthError(self.source_id, data.get("error_message", "REQUEST_DENIED"))
            if api_status == "INVALID_REQUEST" and is_pagination:
                log.warning("pagination_token_invalid", collected=len(place_ids))
                break
            if api_status not in ("OK", "ZERO_RESULTS"):
                raise ParseError(self.source_id, f"Unexpected API status: {api_status}", data)

            for result in data.get("results", []):
                pid = result.get("place_id")
                if pid:
                    place_ids.append(pid)
                if len(place_ids) >= max_results:
                    break

            next_page_token = data.get("next_page_token")
            if not next_page_token:
                break

        return place_ids[:max_results]

    # ------------------------------------------------------------------
    # Place Details (full enrichment)
    # ------------------------------------------------------------------

    async def _place_details(self, place_id: str) -> dict[str, Any]:
        """Fetch and flatten all Place Details for a single place_id."""
        params = {
            "place_id": place_id,
            "fields":   _DETAILS_FIELDS,
            "key":      self._api_key,
        }
        resp = await self._http.get(_PLACE_DETAILS_URL, params=params)
        data = resp.json_data
        if not isinstance(data, dict):
            raise ParseError(self.source_id, "Place Details returned non-dict", data)

        api_status = data.get("status", "")
        if api_status == "REQUEST_DENIED":
            raise SourceAuthError(self.source_id, data.get("error_message", "REQUEST_DENIED"))
        if api_status != "OK":
            raise ParseError(self.source_id, f"Place Details status: {api_status}", data)

        result = data.get("result", {})
        result["place_id"] = place_id  # ensure always present
        return _flatten_result(result)
