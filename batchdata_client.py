"""BatchData client for Deal Signal.

- lookup_subject(): full property record for the subject (sqft, type, lat/lon, confidence score)
- search_comps():   comparable sales around the subject (Property Search with compAddress)
- normalize_*():    turn BatchData JSON into the plain dicts valuation.py expects

Field paths come from BatchData's comps guide and the sandbox response. Sandbox data is
fake, so re-check every value against a production token before trusting prices.
"""
import math
from datetime import date, timedelta

import httpx


class BatchDataError(Exception):
    pass


def haversine_miles(lat1, lon1, lat2, lon2):
    r = 3958.8  # earth radius in miles
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _get(d, path, default=None):
    cur = d
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return default if cur is None else cur


def _first(d, *paths):
    for p in paths:
        v = _get(d, p)
        if v is not None:
            return v
    return None


def normalize_subject(prop):
    ptype = _first(prop, "building.buildingType", "general.propertyTypeDetail", "general.propertyTypeCategory")
    ptype_norm = "single_family" if ptype and "single" in str(ptype).lower() and "family" in str(ptype).lower() else ptype
    return {
        "sqft": _get(prop, "building.livingAreaSquareFeet"),
        "beds": _get(prop, "building.bedroomCount"),
        "baths": _get(prop, "building.bathroomCount"),
        "year_built": _get(prop, "building.yearBuilt"),
        "property_type": ptype_norm,
        "county": _get(prop, "address.county"),
        "lat": _get(prop, "address.latitude"),
        "lon": _get(prop, "address.longitude"),
        "confidence_score": _get(prop, "valuation.confidenceScore"),
        "estimated_value": _get(prop, "valuation.estimatedValue"),
    }


def normalize_comp(prop, subject):
    street, city = _get(prop, "address.street", ""), _get(prop, "address.city", "")
    state, zipc = _get(prop, "address.state", ""), _get(prop, "address.zip", "")
    lat, lon = _get(prop, "address.latitude"), _get(prop, "address.longitude")
    dist = None
    if None not in (lat, lon, subject.get("lat"), subject.get("lon")):
        dist = round(haversine_miles(subject["lat"], subject["lon"], lat, lon), 2)
    doc = _get(prop, "sale.lastSale.documentType", "") or ""
    txn = _get(prop, "sale.lastSale.transactionType", "") or ""
    return {
        "address": f"{street}, {city}, {state} {zipc}".strip(", "),
        "sale_price": _get(prop, "sale.lastSale.price"),
        "sale_date": _get(prop, "sale.lastSale.saleDate"),
        "sqft": _get(prop, "building.livingAreaSquareFeet"),
        "distance_miles": dist,
        "sale_type": f"{doc} {txn}".strip(),
        "flip_length_days": _get(prop, "sale.flipLength"),  # unit assumed to be days; verify
        "prior_sale_price": _get(prop, "sale.priorSale.price"),
    }


class BatchDataClient:
    def __init__(self, token, cfg, post=None):
        self.token, self.cfg = token, cfg
        self._post = post or self._http_post

    def _http_post(self, path, body):
        bd = self.cfg["batchdata"]
        try:
            r = httpx.post(
                bd["base_url"] + path,
                headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
                json=body,
                timeout=60,
            )
        except httpx.HTTPError as e:
            raise BatchDataError(f"Network error: {e}")
        if r.status_code != 200:
            raise BatchDataError(f"HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    def lookup_subject(self, address):
        data = self._post(self.cfg["batchdata"]["lookup_path"], {"requests": [{"address": address}]})
        props = _get(data, "results.properties", [])
        if not props:
            raise BatchDataError("Address not found")
        return normalize_subject(props[0])

    def search_comps(self, address, subject, radius_miles, today=None):
        c, bd = self.cfg["comps"], self.cfg["batchdata"]
        today = today or date.today()
        body = {
            "searchCriteria": {
                "query": f"{address['city']}, {address['state']}",
                "compAddress": address,
                "sale": {"lastSaleDate": {"minDate": (today - timedelta(days=c["sold_within_days"])).isoformat()}},
            },
            "options": {
                "useDistance": True, "distanceMiles": radius_miles,
                "useBedrooms": True, "minBedrooms": -c["beds_tolerance"], "maxBedrooms": c["beds_tolerance"],
                "useBathrooms": True, "minBathrooms": -c["baths_tolerance"], "maxBathrooms": c["baths_tolerance"],
                "useYearBuilt": True, "minYearBuilt": -c["year_built_tolerance"], "maxYearBuilt": c["year_built_tolerance"],
                "useArea": True, "minAreaPercent": -int(c["sqft_tolerance"] * 100), "maxAreaPercent": int(c["sqft_tolerance"] * 100),
                "take": bd["comps_take"],
                "datasets": bd["comps_datasets"],
            },
        }
        data = self._post(bd["search_path"], body)
        props = _get(data, "results.properties", [])
        return [normalize_comp(p, subject) for p in props]