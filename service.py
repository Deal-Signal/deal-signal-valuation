"""Deal Signal valuation webhook (runs on Vercel, or locally with uvicorn).

GHL workflow (tag 'ai_call_completed' on a Deal Signal lead) -> POST /valuate -> this service
runs the valuation -> writes the 12 ds_ fields and ONE routing tag back to the contact.

Safety defaults:
  * Requests need the X-Webhook-Secret header to match WEBHOOK_SECRET.
  * DRY_RUN defaults to true: the valuation runs and is logged, but NOTHING is written to GHL
    until DRY_RUN=false is set.
  * RentCast is capped at RENTCAST_MONTHLY_LIMIT (default 50, the free plan) so no paid
    overage can happen. Past the cap RentCast is skipped and the deal goes to review.
  * Every run is saved to Supabase (or runs.jsonl locally) with owner personal data removed.
"""
import hmac
import logging
import os
import re

from dotenv import load_dotenv
from fastapi import Body, FastAPI, Header, HTTPException

import pipeline
import valuation
from batchdata_client import BatchDataClient
from ghl_client import GHLClient, GHLError
from rentcast_client import price_range_high
from store import Store

load_dotenv()
log = logging.getLogger("service")
app = FastAPI(title="Deal Signal valuation")


def build_deps():
    cfg = valuation.load_config()
    rc_key = os.getenv("RENTCAST_API_KEY")
    return {
        "cfg": cfg,
        "bd": BatchDataClient(os.getenv("BATCHDATA_API_TOKEN"), cfg),
        "ghl": GHLClient(os.getenv("GHL_API_TOKEN"), os.getenv("GHL_LOCATION_ID")),
        "rentcast_enabled": bool(rc_key),
        "rentcast": lambda address_text: price_range_high(address_text, rc_key),
        "store": Store(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_KEY")),
    }


ADDRESS_RE = re.compile(
    r"^\s*(?P<street>.+?)\s*,\s*(?P<city>[^,]+?)\s*,\s*(?P<state>[A-Za-z]{2})\s+(?P<zip>\d{5})(?:-\d{4})?\s*$"
)


def parse_property_address(text):
    """'1423 Mentor Ave, Dallas, TX 75216' -> {street, city, state, zip}, or None if unreadable."""
    m = ADDRESS_RE.match(str(text))
    if not m:
        return None
    return {"street": m["street"], "city": m["city"], "state": m["state"].upper(), "zip": m["zip"]}


def parse_money(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    cleaned = re.sub(r"[^0-9.\-]", "", str(value))
    if cleaned in ("", "-", "."):
        return None
    return float(cleaned)


def _check_secret(x_webhook_secret):
    secret = os.getenv("WEBHOOK_SECRET")
    if not secret or not hmac.compare_digest(x_webhook_secret or "", secret):
        raise HTTPException(status_code=401, detail="Bad or missing webhook secret")


def _record_raw(bd_client, store_list):
    """Wrap the BatchData client so every raw response lands in `store_list` for the audit log."""
    original = bd_client._post

    def recording(path, body):
        data = original(path, body)
        store_list.append({"path": path, "response": data})
        return data

    bd_client._post = recording
    return original


def _rentcast_limit():
    try:
        return int(os.getenv("RENTCAST_MONTHLY_LIMIT", "50"))
    except ValueError:
        return 50

@app.get("/")
def root():
    return {"status": "running"}

@app.get("/health")
def health():
    return {"ok": True, "dry_run": os.getenv("DRY_RUN", "true").lower() != "false"}


@app.get("/usage")
def usage(x_webhook_secret: str = Header(default=None)):
    """RentCast checks used this month. Tell the boss when this nears the limit."""
    _check_secret(x_webhook_secret)
    used = build_deps()["store"].rentcast_calls_this_month()
    return {"rentcast_used_this_month": used, "rentcast_limit": _rentcast_limit()}


@app.post("/valuate")
def valuate_endpoint(payload: dict = Body(...), x_webhook_secret: str = Header(default=None)):
    _check_secret(x_webhook_secret)

    contact_id = payload.get("contact_id")
    combined = (payload.get("property_address") or "").strip() or (payload.get("seller_property_address") or "").strip()
    if combined:
        # Deal Signal fills property_address; the website form fills seller_property_address
        address = parse_property_address(combined)
        if address is None:
            raise HTTPException(status_code=400, detail="Could not read the property address: expected 'street, city, ST 12345'")
    else:
        address = {
            "street": (payload.get("address") or "").strip(),
            "city": (payload.get("city") or "").strip(),
            "state": (payload.get("state") or "").strip(),
            "zip": (payload.get("zip") or "").strip(),
        }
    missing = [k for k, v in {"contact_id": contact_id, **address}.items() if not v]
    if missing:
        raise HTTPException(status_code=400, detail="Missing fields: " + ", ".join(missing))

    answers = {
        "roof": payload.get("roof"), "hvac": payload.get("hvac"),
        "kitchen": payload.get("kitchen"), "baths": payload.get("baths"),
        "major_issues": payload.get("major_issues"), "systems_issues": payload.get("systems_issues"),
        "occupancy": payload.get("occupancy"),
        "mortgage_balance": parse_money(payload.get("mortgage_balance")),
        "asking_price": parse_money(payload.get("asking_price")),
    }

    deps = build_deps()
    cfg, bd, ghl, store = deps["cfg"], deps["bd"], deps["ghl"], deps["store"]
    address_text = f"{address['street']}, {address['city']}, {address['state']} {address['zip']}"
    dry_run = os.getenv("DRY_RUN", "true").lower() != "false"
    limit = _rentcast_limit()
    rc = {"called": False, "used": None, "note": None}

    def rentcast_fn():
        """Called by the pipeline only after BatchData found comps."""
        if not deps["rentcast_enabled"]:
            rc["note"] = "RentCast key not set; RentCast skipped"
            return None
        used = store.rentcast_calls_this_month()
        rc["used"] = used
        if used is None:
            rc["note"] = "RentCast usage unknown; RentCast skipped to avoid overage"
            return None
        if used >= limit:
            rc["note"] = f"RentCast monthly limit of {limit} reached; RentCast skipped"
            return None
        rc["called"] = True
        return deps["rentcast"](address_text)

    raw = []
    original_post = _record_raw(bd, raw)
    try:
        result = pipeline.run_valuation(address, answers, cfg, bd, rentcast_fn=rentcast_fn)
    finally:
        bd._post = original_post

    used_now = None
    if rc["used"] is not None:
        used_now = rc["used"] + (1 if rc["called"] else 0)
    if rc["called"] and used_now is not None and used_now >= limit - 5 and not rc["note"]:
        rc["note"] = f"RentCast usage is {used_now} of {limit} this month"

    write_status = "dry_run"
    if not dry_run:
        try:
            values = {key: result.get(key) for key in cfg["ghl_fields"].values()}
            ghl.update_fields(contact_id, values)
            routing_tags = [cfg["tags"][k] for k in
                            ("data_error", "review", "creative", "nurture", "negotiate", "auto_offer")]
            ghl.set_routing_tag(contact_id, result["tag"], routing_tags)
            write_status = "written"
        except GHLError as e:
            write_status = f"ghl_error: {e}"

    store.save_run({
        "contact_id": contact_id,
        "inputs": {"address": address, "answers": answers, "rentcast_high": result.get("ds_rentcast_high")},
        "raw_api_responses": raw, "result": result, "write_status": write_status,
        "rentcast_called": rc["called"],
    })

    body = {
        "ok": not write_status.startswith("ghl_error"),
        "write_status": write_status,
        "rentcast": {"called": rc["called"], "used_this_month": used_now, "limit": limit, "note": rc["note"]},
        "result": result,
    }
    if not body["ok"]:
        raise HTTPException(status_code=502, detail=body)
    return body