"""RentCast value cross-check. Returns priceRangeHigh, or None on ANY problem
(no key, inactive key, no data, network error). None makes confidence count as Low,
so deals fall back to human review instead of crashing."""
import logging

import httpx

log = logging.getLogger("rentcast")


def price_range_high(address_text, api_key, get=None):
    if not api_key:
        return None
    try:
        r = (get or httpx.get)(
            "https://api.rentcast.io/v1/avm/value",
            params={"address": address_text},
            headers={"X-Api-Key": api_key},
            timeout=30,
        )
        if r.status_code != 200:
            log.warning("RentCast returned HTTP %s: %s", r.status_code, r.text[:150])
            return None
        return r.json().get("priceRangeHigh")
    except (httpx.HTTPError, ValueError) as e:
        log.warning("RentCast call failed: %s", e)
        return None