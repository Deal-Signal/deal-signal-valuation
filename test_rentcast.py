import os, json, httpx
from dotenv import load_dotenv
load_dotenv()

r = httpx.get(
    "https://api.rentcast.io/v1/avm/value",
    params={"address": "1037 S Paxon St, Philadelphia, PA 19143"},
    headers={"X-Api-Key": os.getenv("RENTCAST_API_KEY")},
    timeout=30,
)
print(r.status_code)
print(json.dumps(r.json(), indent=2)[:1500])