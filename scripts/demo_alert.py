"""Live demo of an alert call, against the deployed server.

    export PUBLIC_BASE_URL=https://your-app.up.railway.app ADMIN_TOKEN=...
    python scripts/demo_alert.py NVDA -6.2            # market event + check now -> alert call
    python scripts/demo_alert.py NVDA -6.2 --reset    # re-arm a fired NVDA alert first (repeat the demo)
    python scripts/demo_alert.py --reset NVDA         # only re-arm
    python scripts/demo_alert.py --clear              # remove market events

The owner needs a matching armed alert first (say "Alert me if Nvidia drops 5 percent",
then "yes", on a call to OWNER_PHONE placed with scripts/call_me.py).
"""
import os
import sys

import httpx

base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
token = os.environ.get("ADMIN_TOKEN", "")
if not base or not token:
    sys.exit("Set PUBLIC_BASE_URL and ADMIN_TOKEN first.")
h = {"Authorization": f"Bearer {token}"}
args = sys.argv[1:]
USAGE = ("usage: demo_alert.py SYMBOL CHANGE_PCT [--reset]  |  demo_alert.py --reset SYMBOL  |  "
         "demo_alert.py --clear")


def post(path: str, body: dict | None = None) -> None:
    r = httpx.post(f"{base}{path}", json=body or {}, headers=h, timeout=30)
    print(path, r.status_code, r.text)
    if r.status_code >= 400:
        sys.exit(1)


if args == ["--clear"]:
    print(httpx.delete(f"{base}/admin/market", headers=h, timeout=20).text)
    sys.exit()

reset = "--reset" in args
rest = [a for a in args if a != "--reset"]
if reset and len(rest) == 1:                    # --reset SYMBOL
    post("/admin/alerts/reset", {"symbol": rest[0]})
    sys.exit()
if len(rest) != 2:
    sys.exit(USAGE)

symbol, change = rest[0], float(rest[1])
if reset:
    post("/admin/alerts/reset", {"symbol": symbol})
post("/admin/market", {"symbol": symbol, "change_pct": change, "minutes": 30})
post("/admin/alerts/check-now?force=true")
