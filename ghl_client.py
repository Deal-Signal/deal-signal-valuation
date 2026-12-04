"""Minimal GoHighLevel v2 client: write custom fields and routing tags to a contact.

Endpoints used (Version header 2021-07-28, per HighLevel's docs):
  GET    /locations/{locationId}/customFields   -> map field key to field id
  PUT    /contacts/{contactId}                  -> update customFields (each needs the field id)
  POST   /contacts/{contactId}/tags             -> add a tag
  DELETE /contacts/{contactId}/tags             -> remove tags

Keep the Version value in one place (GHL_VERSION) in case HighLevel changes it.
"""
import httpx

GHL_BASE = "https://services.leadconnectorhq.com"
GHL_VERSION = "2021-07-28"


class GHLError(Exception):
    pass


class GHLClient:
    def __init__(self, token, location_id, request=None):
        self.token, self.location_id = token, location_id
        self._request = request or self._http_request
        self._ids = None

    def _http_request(self, method, path, json=None):
        try:
            r = httpx.request(
                method, GHL_BASE + path,
                headers={"Authorization": f"Bearer {self.token}", "Version": GHL_VERSION,
                         "Accept": "application/json", "Content-Type": "application/json"},
                json=json, timeout=30,
            )
        except httpx.HTTPError as e:
            raise GHLError(f"Network error: {e}")
        if r.status_code >= 300:
            raise GHLError(f"HTTP {r.status_code} on {method} {path}: {r.text[:200]}")
        return r.json() if r.text else {}

    def field_ids(self):
        """Map field key (for example 'ds_arv') to its GHL field id. Cached."""
        if self._ids is None:
            data = self._request("GET", f"/locations/{self.location_id}/customFields")
            ids = {}
            for f in data.get("customFields", []):
                key = (f.get("fieldKey") or "").replace("contact.", "")
                if key and f.get("id"):
                    ids[key] = f["id"]
            self._ids = ids
        return self._ids

    def update_fields(self, contact_id, values):
        """values: {'ds_arv': 300000, ...}. None values are skipped."""
        ids = self.field_ids()
        fields, missing = [], []
        for key, val in values.items():
            if val is None:
                continue
            if key not in ids:
                missing.append(key)
                continue
            fields.append({"id": ids[key], "field_value": val})
        if missing:
            raise GHLError("Custom fields not found in GHL: " + ", ".join(missing))
        if fields:
            self._request("PUT", f"/contacts/{contact_id}", {"customFields": fields})

    def set_routing_tag(self, contact_id, tag, all_routing_tags):
        """Add the new routing tag first, then remove any other routing tags from earlier runs."""
        self._request("POST", f"/contacts/{contact_id}/tags", {"tags": [tag]})
        stale = [t for t in all_routing_tags if t != tag]
        if stale:
            self._request("DELETE", f"/contacts/{contact_id}/tags", {"tags": stale})