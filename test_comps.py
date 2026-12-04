import os, json, httpx
from datetime import date, timedelta
from dotenv import load_dotenv
load_dotenv()

min_date = (date.today() - timedelta(days=180)).isoformat()

body = {
    "searchCriteria": {
        "query": "Philadelphia, PA",
        "compAddress": {
            "street": "1037 S Paxon St",
            "city": "Philadelphia",
            "state": "PA",
            "zip": "19143",
        },
        "sale": {"lastSaleDate": {"minDate": min_date}},
    },
    "options": {
        "useDistance": True, "distanceMiles": 0.5,
        "useBedrooms": True, "minBedrooms": -1, "maxBedrooms": 1,
        "useBathrooms": True, "minBathrooms": -1, "maxBathrooms": 1,
        "useYearBuilt": True, "minYearBuilt": -15, "maxYearBuilt": 15,
        "useArea": True, "minAreaPercent": -20, "maxAreaPercent": 20,
        "aggComparablesMetrics": True,
        "take": 10,
        "datasets": ["basic", "comps"],
    },
}

r = httpx.post(
    "https://api.batchdata.com/api/v1/property/search",
    headers={
        "Authorization": f"Bearer {os.getenv('BATCHDATA_API_TOKEN')}",
        "Content-Type": "application/json",
    },
    json=body,
    timeout=60,
)
print("STATUS:", r.status_code)
if r.status_code != 200:
    print(r.text[:1500])
else:
    data = r.json()
    meta = data.get("results", {}).get("meta", {}).get("results", {})
    print("AGG:", meta.get("aggComparablesMetrics"))
    props = data.get("results", {}).get("properties", [])
    print("COMP COUNT:", len(props))
    for p in props[:3]:
        print(json.dumps({
            "sale": p.get("sale"),
            "building": p.get("building"),
            "valuation": p.get("valuation"),
        }, indent=2)[:800])