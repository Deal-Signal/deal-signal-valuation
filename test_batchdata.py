import os, json, httpx
from dotenv import load_dotenv
load_dotenv()

r = httpx.post(
    "https://api.batchdata.com/api/v1/property/search",
    headers={
        "Authorization": f"Bearer {os.getenv('BATCHDATA_API_TOKEN')}",
        "Content-Type": "application/json",
    },
    json={
        "searchCriteria": {"query": "1037 S Paxon St, Philadelphia, PA 19143"},
        "options": {"skip": 0, "take": 1},
    },
    timeout=30,
)
print(r.status_code)
print(json.dumps(r.json(), indent=2)[:2000])
