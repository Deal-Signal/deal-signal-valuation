"""Audit log + RentCast usage counter.

Vercel's disk is read-only, so runs are saved to a Supabase table (valuation_runs) over
Supabase's REST API. With no SUPABASE_URL set (local development) it falls back to a
local runs.jsonl file instead.

Owner personal data (names, phones, demographics, liens) is stripped from the saved raw
BatchData responses. Only the property, sale, valuation and building data stay.
"""
import copy
import json
import logging
import os
from datetime import datetime, timezone

import httpx

log = logging.getLogger("store")
TABLE = "valuation_runs"
SENSITIVE_KEYS = ("owner", "demographics", "propertyOwnerProfile", "mortgageHistory",
                  "deedHistory", "openLien", "involuntaryLien", "intel")


def scrub_raw(raw):
    """Remove owner-level personal data from saved raw API responses."""
    cleaned = copy.deepcopy(raw)
    for item in cleaned:
        props = ((item.get("response") or {}).get("results") or {}).get("properties") or []
        for p in props:
            for k in SENSITIVE_KEYS:
                p.pop(k, None)
    return cleaned


class Store:
    def __init__(self, url, key, request=None, local_file=None):
        self.url = (url or "").rstrip("/")
        self.key = key
        self._request = request or httpx.request
        self.local_file = local_file or os.getenv("AUDIT_FILE", "runs.jsonl")

    @property
    def remote(self):
        return bool(self.url and self.key)

    def _headers(self, **extra):
        h = {"apikey": self.key, "Content-Type": "application/json"}
        # Old-style keys are JWTs (start with "eyJ") and go in Authorization too.
        # New-style secret keys (sb_secret_...) are not JWTs, so they go in apikey only.
        if (self.key or "").startswith("eyJ"):
            h["Authorization"] = f"Bearer {self.key}"
        h.update(extra)
        return h

    def rentcast_calls_this_month(self, now=None):
        """How many runs used RentCast this month, or None if it can't be determined."""
        now = now or datetime.now(timezone.utc)
        start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
        if not self.remote:
            return self._local_count(start)
        try:
            r = self._request(
                "GET", f"{self.url}/rest/v1/{TABLE}",
                headers=self._headers(Prefer="count=exact"),
                params={"select": "id", "limit": "1", "rentcast_called": "eq.true",
                        "created_at": f"gte.{start.isoformat()}"},
                timeout=20,
            )
        except httpx.HTTPError as e:
            log.warning("Supabase count failed: %s", e)
            return None
        if r.status_code not in (200, 206):
            log.warning("Supabase count HTTP %s: %s", r.status_code, r.text[:150])
            return None
        total = r.headers.get("content-range", "").split("/")[-1]
        return int(total) if total.isdigit() else None

    def check(self):
        """Connection check for the /diagnose page. Never returns the key."""
        key = self.key or ""
        out = {
            "configured": self.remote,
            "url_host": self.url.replace("https://", "").replace("http://", "").split("/")[0] or None,
            "key_style": "jwt" if key.startswith("eyJ") else ("sb_secret" if key.startswith("sb_secret_") else ("unknown" if key else "missing")),
        }
        if not self.remote:
            return out
        try:
            r = self._request("GET", f"{self.url}/rest/v1/{TABLE}", headers=self._headers(),
                              params={"select": "id", "limit": "1"}, timeout=20)
            out["status"] = r.status_code
            if r.status_code >= 300:
                out["detail"] = r.text[:200]
        except httpx.HTTPError as e:
            out["error"] = str(e)[:200]
        return out

    def _local_count(self, start):
        try:
            with open(self.local_file, encoding="utf-8") as f:
                n = 0
                for line in f:
                    e = json.loads(line)
                    if e.get("rentcast_called") and e.get("time", "") >= start.isoformat():
                        n += 1
                return n
        except FileNotFoundError:
            return 0
        except (OSError, ValueError):
            return None

    def save_run(self, entry):
        """Save one run. Never raises, so a logging problem can't break a valuation."""
        entry = dict(entry, raw_api_responses=scrub_raw(entry.get("raw_api_responses", [])))
        if self.remote:
            row = {k: entry.get(k) for k in
                   ("contact_id", "inputs", "raw_api_responses", "result", "write_status", "rentcast_called")}
            try:
                r = self._request("POST", f"{self.url}/rest/v1/{TABLE}",
                                  headers=self._headers(Prefer="return=minimal"), json=row, timeout=20)
                if r.status_code < 300:
                    return True
                log.warning("Supabase save HTTP %s: %s", r.status_code, r.text[:150])
            except httpx.HTTPError as e:
                log.warning("Supabase save failed: %s", e)
            return False
        try:
            entry.setdefault("time", datetime.now(timezone.utc).isoformat())
            with open(self.local_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, default=str) + "\n")
            return True
        except OSError as e:
            log.warning("Could not write local audit log: %s", e)
            return False