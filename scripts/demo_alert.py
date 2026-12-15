"""Live demo of an alert call, against the deployed server.

    PUBLIC_BASE_URL=https://your-app.up.railway.app ADMIN_TOKEN=... python scripts/demo_alert.py NVDA -6.2
    ... python scripts/demo_alert.py --clear

1. Sets a simulated market event (e.g. NVDA -6.2% for 30 minutes).
2. Runs the alert watcher once, ignoring quiet hours, so the call goes out now.
The owner needs a matching armed alert first (say "Alert me if Nvidia drops 5 percent",
then "yes", on a call from OWNER_PHONE via scripts/call_me.py).
"""
import os
import sys

import httpx

base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
token = os.environ.get("ADMIN_TOKEN", "")
if not base or not token:
    sys.exit("Set PUBLIC_BASE_URL and ADMIN_TOKEN first.")
h = {"Authorization": f"Bearer {token}"}

if sys.argv[1:] == ["--clear"]:
    print(httpx.delete(f"{base}/admin/market", headers=h, timeout=20).text)
    sys.exit()
if len(sys.argv) != 3:
    sys.exit("usage: demo_alert.py SYMBOL CHANGE_PCT   (e.g. NVDA -6.2)   or   demo_alert.py --clear")

symbol, change = sys.argv[1], float(sys.argv[2])
r = httpx.post(f"{base}/admin/market", json={"symbol": symbol, "change_pct": change, "minutes": 30},
               headers=h, timeout=20)
print("market event:", r.status_code, r.text)
r = httpx.post(f"{base}/admin/alerts/check-now?force=true", headers=h, timeout=30)
print("watcher:", r.status_code, r.text)
