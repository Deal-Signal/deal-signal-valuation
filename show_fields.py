import os, httpx
from dotenv import load_dotenv
load_dotenv()

body = {
    "searchCriteria": {
        "query": "Philadelphia, PA",
        "compAddress": {"street": "1037 S Paxon St", "city": "Philadelphia",
                        "state": "PA", "zip": "19143"},
    },
    "options": {"take": 1, "datasets": ["basic", "comps"]},
}
r = httpx.post(
    "https://api.batchdata.com/api/v1/property/search",
    headers={"Authorization": f"Bearer {os.getenv('BATCHDATA_API_TOKEN')}",
             "Content-Type": "application/json"},
    json=body, timeout=60,
)
print("STATUS:", r.status_code)

def paths(obj, prefix="", depth=0):
    for k, val in obj.items():
        p = f"{prefix}.{k}" if prefix else k
        if isinstance(val, dict) and depth < 3:
            paths(val, p, depth + 1)
        elif isinstance(val, (dict, list)):
            print(p, "->", type(val).__name__)
        else:
            print(p, "->", type(val).__name__, "|", str(val)[:40])

props = r.json().get("results", {}).get("properties", [])
if props:
    paths(props[0])
else:
    print(r.text[:1500])