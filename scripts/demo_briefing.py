"""Live demo of the morning briefing call, against the deployed server.

    export PUBLIC_BASE_URL=https://your-app.up.railway.app ADMIN_TOKEN=...
    python scripts/demo_briefing.py

Asks the server to place the briefing call to OWNER_PHONE now, whatever the time of day and
whether or not BRIEFING_ENABLED is on. It still counts toward the daily outbound limit.
"""
import os
import sys

import httpx

base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
token = os.environ.get("ADMIN_TOKEN", "")
if not base or not token:
    sys.exit("Set PUBLIC_BASE_URL and ADMIN_TOKEN first.")
r = httpx.post(f"{base}/admin/briefing/call-now", headers={"Authorization": f"Bearer {token}"}, timeout=30)
print(r.status_code, r.text)
sys.exit(0 if r.status_code == 200 else 1)
