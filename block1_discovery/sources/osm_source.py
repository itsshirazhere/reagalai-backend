"""
OSMSource — ISource using OpenStreetMap (Overpass API) + Nominatim geocoder.

Completely free — no API key required.

Nominatim TOS: max 1 req/s, must include a descriptive User-Agent.
Overpass public server: keep queries under 30s, avoid hammering.

Strategy:
  1. Geocode `location` string → bounding box via Nominatim.
  2. Run two Overpass queries in one request:
       a. All named offices/shops/companies in bbox (business type signal)
       b. All named nodes with a `website` tag in bbox (highest-quality leads)
  3. Deduplicate by OSM id.
  4. Client-side keyword filter on category term.
  5. Extract every useful OSM tag: website, phone, email, social links,
     address parts, opening hours, description, companies house ref, etc.

Data collected per business:
  Standard:  name, website, phone, location
  Extra:     email, postcode, city, country, office_type, shop_type,
             opening_hours, description, facebook, instagram, twitter,
             linkedin, companies_house_ref, wikidata, wikipedia,
             osm_id, osm_type, lat, lng
"""

from __future__ import annotations

from typing import Any

import structlog

from core.exceptions import ParseError
from core.interfaces import IHttpClient
from core.models import RawRecord
from sources.base_source import BaseSource

log = structlog.get_logger(__name__)

_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
_OVERPASS_URL  = "https://overpass-api.de/api/interpreter"

# Nominatim requires a meaningful User-Agent per their usage policy
_UA = "ReagalAI/0.1 (sales-discovery-tool; contact=reagalai@example.com)"


def _build_overpass_query(s: float, w: float, n: float, e: float) -> str:
    """
    Two complementary Overpass QL queries in one request:
      • Named office/shop/company nodes  → business-type signal
      • Named nodes with website tag     → high-quality leads (they self-listed)
    Ways included to catch multi-building businesses.
    """
    bb = f"{s},{w},{n},{e}"
    return (
        f"[out:json][timeout:30];\n"
        f"(\n"
        # ── Office / professional services ────────────────────────────
        f'  node["office"]["name"]({bb});\n'
        f'  way["office"]["name"]({bb});\n'
        # ── Shops / retail ────────────────────────────────────────────
        f'  node["shop"]["name"]({bb});\n'
        f'  way["shop"]["name"]({bb});\n'
        # ── Any named place that bothered to list a website ───────────
        # (high intent: if they added it to OSM they're digitally aware)
        f'  node["name"]["website"]({bb});\n'
        f'  way["name"]["website"]({bb});\n'
        # ── Coworking / studios ───────────────────────────────────────
        f'  node["amenity"~"^(coworking_space|studio)$"]["name"]({bb});\n'
        f");\n"
        f"out body center;"
    )


def _extract_tags(elem: dict[str, Any]) -> dict[str, Any]:
    """
    Extract every useful field from an OSM element's tags dict.
    Returns a flat dict ready for the normaliser.
    """
    tags = elem.get("tags", {})

    # ── Core contact ──────────────────────────────────────────────────
    website = (
        tags.get("website")
        or tags.get("contact:website")
        or tags.get("url")
        or tags.get("contact:url")
    )
    phone = (
        tags.get("phone")
        or tags.get("contact:phone")
        or tags.get("telephone")
    )
    email = (
        tags.get("email")
        or tags.get("contact:email")
    )

    # ── Address ───────────────────────────────────────────────────────
    address = ", ".join(filter(None, [
        tags.get("addr:housenumber"),
        tags.get("addr:street"),
        tags.get("addr:city") or tags.get("addr:town") or tags.get("addr:village"),
        tags.get("addr:postcode"),
        tags.get("addr:country"),
    ]))

    # ── Social media ──────────────────────────────────────────────────
    facebook  = tags.get("contact:facebook")  or tags.get("facebook")
    instagram = tags.get("contact:instagram") or tags.get("instagram")
    twitter   = tags.get("contact:twitter")   or tags.get("twitter")
    linkedin  = tags.get("contact:linkedin")  or tags.get("linkedin")

    # ── Coordinates (Overpass returns center for ways) ────────────────
    center = elem.get("center", {})
    lat = center.get("lat") or elem.get("lat")
    lng = center.get("lon") or elem.get("lon")

    return {
        # identifiers
        "osm_id":              elem.get("id"),
        "osm_type":            elem.get("type"),
        # standard fields (mapped in field_mapping)
        "name":                tags.get("name", "").strip() or None,
        "website":             website,
        "phone":               phone,
        "address":             address or None,
        # contact extras
        "email":               email,
        "facebook":            facebook,
        "instagram":           instagram,
        "twitter":             twitter,
        "linkedin":            linkedin,
        # address parts
        "postcode":            tags.get("addr:postcode"),
        "city":                tags.get("addr:city") or tags.get("addr:town"),
        "country":             tags.get("addr:country"),
        # business classification
        "office_type":         tags.get("office"),
        "shop_type":           tags.get("shop"),
        "amenity_type":        tags.get("amenity"),
        # description / hours
        "description":         tags.get("description") or tags.get("note"),
        "opening_hours":       tags.get("opening_hours"),
        "start_date":          tags.get("start_date"),
        # external references
        "companies_house_ref": tags.get("ref:GB:companies-house"),
        "wikidata":            tags.get("wikidata"),
        "wikipedia":           tags.get("wikipedia"),
        "brand":               tags.get("brand"),
        "operator":            tags.get("operator"),
        # coordinates
        "lat":                 lat,
        "lng":                 lng,
    }


class OSMSource(BaseSource):
    """Fetches business data from OpenStreetMap via Nominatim + Overpass."""

    source_id = "osm"

    def _validate_config(self) -> None:
        pass  # No API key required

    async def _do_fetch(self, params: dict[str, Any]) -> list[RawRecord]:
        q           = self._config.get("query", {})
        category    = params.get("category")    or q.get("category", "")
        location    = params.get("location")    or q.get("location", "")
        max_results = int(params.get("max_results") or q.get("max_results", 50))

        bbox = await self._geocode(location)
        if not bbox:
            log.warning("osm_geocode_failed", location=location)
            return []

        elements = await self._overpass_query(*bbox)
        log.info("osm_elements_raw", total=len(elements))

        # Deduplicate by OSM id (same business may appear in multiple query branches)
        seen: set[int] = set()
        unique_elements: list[dict[str, Any]] = []
        for elem in elements:
            oid = elem.get("id")
            if oid not in seen:
                seen.add(oid)
                unique_elements.append(elem)

        log.info("osm_elements_unique", total=len(unique_elements))

        # Keyword filter
        keywords = [
            kw.lower().strip()
            for kw in category.replace(",", " ").split()
            if kw.strip()
        ]

        records: list[RawRecord] = []
        for elem in unique_elements:
            flat = _extract_tags(elem)

            name = flat.get("name")
            if not name:
                continue

            if keywords:
                haystack = " ".join(filter(None, [
                    name,
                    flat.get("office_type", ""),
                    flat.get("shop_type", ""),
                    flat.get("amenity_type", ""),
                    flat.get("description", ""),
                    flat.get("brand", ""),
                    flat.get("operator", ""),
                ])).lower()
                if not any(kw in haystack for kw in keywords):
                    continue

            records.append(RawRecord(source_id=self.source_id, data=flat))
            if len(records) >= max_results:
                break

        log.info("osm_records_after_filter", count=len(records))
        return records

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _geocode(
        self, location: str
    ) -> tuple[float, float, float, float] | None:
        """Return (south, west, north, east) bounding box for *location*."""
        try:
            resp = await self._http.get(
                _NOMINATIM_URL,
                params={"q": location, "format": "json", "limit": "1"},
                headers={"User-Agent": _UA},
            )
        except Exception as exc:
            log.warning("nominatim_failed", error=str(exc))
            return None

        data = resp.json_data
        if not isinstance(data, list) or not data:
            return None

        # Nominatim boundingbox: [min_lat, max_lat, min_lon, max_lon]
        bbox = data[0].get("boundingbox")
        if not bbox or len(bbox) < 4:
            return None
        try:
            s, n, w, e = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
            return s, w, n, e
        except (ValueError, IndexError):
            return None

    async def _overpass_query(
        self, s: float, w: float, n: float, e: float
    ) -> list[dict[str, Any]]:
        """Execute Overpass QL query and return raw elements."""
        query = _build_overpass_query(s, w, n, e)
        try:
            resp = await self._http.get(
                _OVERPASS_URL,
                params={"data": query},
                headers={"User-Agent": _UA},
            )
        except Exception as exc:
            raise ParseError(self.source_id, f"Overpass request failed: {exc}") from exc

        if resp.status_code != 200:
            raise ParseError(
                self.source_id,
                f"Overpass returned HTTP {resp.status_code}",
                resp.text[:500],
            )

        data = resp.json_data
        if not isinstance(data, dict):
            raise ParseError(self.source_id, "Overpass returned non-dict", resp.text[:200])

        if "remark" in data:
            log.warning("overpass_remark", remark=data["remark"])

        return data.get("elements", [])
