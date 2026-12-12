"""Check the live Vercel service: python check_live.py
Reads WEBHOOK_URL and WEBHOOK_SECRET from .env (the URL ends in /valuate)."""
import json
import os

import httpx
from dotenv import load_dotenv

load_dotenv()
url = os.getenv("WEBHOOK_URL", "")
if not url:
    raise SystemExit("Add WEBHOOK_URL=https://YOUR-ADDRESS.vercel.app/valuate to .env first")
base = url.rsplit("/valuate", 1)[0].rstrip("/")
headers = {"X-Webhook-Secret": os.getenv("WEBHOOK_SECRET", "")}

for path in ("/health", "/diagnose", "/usage"):
    try:
        r = httpx.get(base + path, headers=headers, timeout=60)
        try:
            body = json.dumps(r.json(), indent=2)
        except ValueError:
            body = r.text[:300]
        print(f"\n{path} -> {r.status_code}\n{body}")
    except httpx.HTTPError as e:
        print(f"\n{path} -> failed: {e}")