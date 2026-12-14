"""Ask the deployed server to call OWNER_PHONE.

    PUBLIC_BASE_URL=https://your-app.up.railway.app ADMIN_TOKEN=... python scripts/call_me.py
"""
import os
import sys

import httpx

base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
token = os.environ.get("ADMIN_TOKEN", "")
if not base or not token:
    sys.exit("Set PUBLIC_BASE_URL and ADMIN_TOKEN first.")

r = httpx.post(f"{base}/admin/call", json={}, headers={"Authorization": f"Bearer {token}"}, timeout=20)
print(r.status_code, r.text)
