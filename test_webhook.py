import json
import os

import httpx
from dotenv import load_dotenv

load_dotenv()

payload = {
    "contact_id": "TEST_CONTACT_ID",
    "address": "1037 S Paxon St",
    "city": "Philadelphia",
    "state": "PA",
    "zip": "19143",
    "roof": "Replace",
    "hvac": "Good",
    "kitchen": "Dated",
    "baths": "Updated",
    "major_issues": "No",
    "systems_issues": "No",
    "occupancy": "Vacant",
    "mortgage_balance": "90000",
    "asking_price": "145000",
}

r = httpx.post(
    os.getenv("WEBHOOK_URL", "http://127.0.0.1:8000/valuate"),
    json=payload,
    headers={"X-Webhook-Secret": os.getenv("WEBHOOK_SECRET", "")},
    timeout=120,
)
print("STATUS:", r.status_code)
print(json.dumps(r.json(), indent=2)[:2500])