import os, httpx
from dotenv import load_dotenv
load_dotenv()

headers = {"Authorization": f"Bearer {os.getenv('BATCHDATA_API_TOKEN')}",
           "Content-Type": "application/json"}
body = {"requests": [{"address": {"street": "1037 S Paxon St", "city": "Philadelphia",
                                  "state": "PA", "zip": "19143"}}]}

for path in ["/api/v1/property/lookup/all-attributes",
             "/api/v2/property/lookup/all-attributes",
             "/api/v1/property/lookup",
             "/api/v2/property/lookup"]:
    r = httpx.post("https://api.batchdata.com" + path, headers=headers, json=body, timeout=60)
    print(path, "->", r.status_code, "|", r.text[:150].replace("\n", " "))