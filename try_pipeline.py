import json
import os

from dotenv import load_dotenv

import pipeline
import valuation
from batchdata_client import BatchDataClient

load_dotenv()
cfg = valuation.load_config()
client = BatchDataClient(os.getenv("BATCHDATA_API_TOKEN"), cfg)

address = {"street": "1037 S Paxon St", "city": "Philadelphia", "state": "PA", "zip": "19143"}
answers = {
    "roof": "Replace", "hvac": "Good", "kitchen": "Dated", "baths": "Updated",
    "major_issues": "No", "systems_issues": "No", "occupancy": "Vacant",
    "mortgage_balance": 90000, "asking_price": 145000,
}

result = pipeline.run_valuation(address, answers, cfg, client, rentcast_high=None)
print(json.dumps(result, indent=2, default=str))