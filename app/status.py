"""Public status page (G8): is the demo up, and how fast does it answer? Aggregates only: no
token needed, and no phone numbers, call ids, stocks or per-call rows in it."""
import html
import os
import secrets
import statistics
import time

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, JSONResponse

from app import db

router = APIRouter()
STARTED_AT = time.time()
CACHE_S = 10.0           # public endpoint: at most one database read per 10 seconds
_cache: dict = {}


def commit() -> str:
    return os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "unknown"


async def snapshot() -> dict:
    now = time.monotonic()
    if _cache and now - _cache["at"] < CACHE_S:
        return _cache["data"]
    try:
        rows, service = await db.calls_since(time.time() - 86_400), "ok"
    except Exception:  # noqa: BLE001 - the page must load to say something is wrong
        rows, service = [], "degraded"
    p50s = [r["p50_first_token_ms"] for r in rows if r["p50_first_token_ms"] is not None]
    data = {"service": service, "commit": commit()[:7], "started_at": STARTED_AT, "calls_24h": len(rows),
            "median_first_words_ms": round(statistics.median(p50s)) if p50s else None, "data_mode": "simulated"}
    _cache.update(at=now, data=data)
    return data


@router.get("/status.json")
async def status_json():
    return JSONResponse(await snapshot(), headers={"Cache-Control": "no-store"})


@router.get("/status", response_class=HTMLResponse)
async def status_page():
    d = await snapshot()
    up = int(time.time() - d["started_at"])
    uptime = f"{up // 86400} d {up % 86400 // 3600} h" if up >= 86400 else f"{up // 3600} h {up % 3600 // 60} m"
    ms = d["median_first_words_ms"]
    rows = [("Service", "✓ Up" if d["service"] == "ok" else "▲ Degraded"), ("Running for", uptime),
            ("Calls, last 24 hours", str(d["calls_24h"])),
            ("Time to first words, typical", "No calls measured yet" if ms is None else f"{ms / 1000:.2f} s"),
            ("Version", d["commit"])]
    body = "".join(f"<div><dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd></div>" for k, v in rows)
    nonce = secrets.token_urlsafe(16)
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>StockLens Voice status</title>
<style nonce="{nonce}">
:root {{ color-scheme: light dark; --page:#f6f6f4; --card:#fff; --text:#191919; --muted:#666; --line:#e4e4e0; }}
@media (prefers-color-scheme: dark) {{ :root {{ --page:#101010; --card:#191919; --text:#efefef; --muted:#9c9c9c; --line:#2e2e2e; }} }}
body {{ margin:0; background:var(--page); color:var(--text); font:16px/1.5 system-ui,-apple-system,sans-serif; }}
main {{ max-width:560px; margin:0 auto; padding:32px 16px; }} h1 {{ font-size:22px; margin:0 0 16px; }}
dl {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:4px 16px; margin:0 0 16px; }}
dl div {{ display:flex; justify-content:space-between; gap:16px; padding:10px 0; border-bottom:1px solid var(--line); }}
dl div:last-child {{ border-bottom:0; }} dt,p {{ color:var(--muted); }} dd {{ margin:0; font-weight:600; text-align:right; }}
</style></head><body><main><h1>StockLens Voice status</h1><dl>{body}</dl>
<p>Market data in this demo is simulated. Totals only: no caller information is shown here. <a href="/privacy">Privacy</a></p></main></body></html>"""
    return HTMLResponse(page, headers={
        "Content-Security-Policy": f"default-src 'none'; style-src 'nonce-{nonce}'; base-uri 'none'; frame-ancestors 'none'",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})
