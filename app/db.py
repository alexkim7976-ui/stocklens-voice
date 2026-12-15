"""SQLite access. Each call opens its own short-lived connection in a worker thread.

WAL mode + busy_timeout keep the alert loop and web requests from blocking each other.
Every query uses parameter binding.
"""
import asyncio
import contextlib
import re
import sqlite3
import time
from pathlib import Path

from app.config import get_settings

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def _connect() -> sqlite3.Connection:
    path = get_settings().db_path
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextlib.contextmanager
def tx(conn: sqlite3.Connection):
    """Write transaction that takes the write lock up front (avoids lock upgrades)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _run(fn, *args):
    conn = _connect()
    try:
        return fn(conn, *args)
    finally:
        conn.close()


async def run(fn, *args):
    return await asyncio.to_thread(_run, fn, *args)


# ---------- schema ----------

def _migrate(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (name TEXT PRIMARY KEY, applied_at REAL)")
    done = {r["name"] for r in conn.execute("SELECT name FROM schema_version")}
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if f.name in done:
            continue
        sql = re.sub(r"--[^\n]*", "", f.read_text())  # drop comments (they may contain ';')
        with tx(conn):
            for stmt in sql.split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            conn.execute("INSERT INTO schema_version VALUES (?, ?)", (f.name, time.time()))


def migrate():
    _run(_migrate)


# ---------- calls ----------

def _register_call(conn, call_sid, direction, mode, job_token):
    with tx(conn):
        conn.execute(
            "INSERT OR IGNORE INTO calls (call_sid, direction, mode, job_token, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (call_sid, direction, mode, job_token, time.time()),
        )


async def register_call(call_sid: str, direction: str, mode: str, job_token: str | None = None):
    await run(_register_call, call_sid, direction, mode, job_token)


async def get_call(call_sid: str):
    def q(conn, sid):
        row = conn.execute("SELECT * FROM calls WHERE call_sid = ?", (sid,)).fetchone()
        return dict(row) if row else None
    return await run(q, call_sid)


async def finish_call(call_sid, turns, interrupts, p50, p95, end_reason):
    def q(conn):
        with tx(conn):
            conn.execute(
                "UPDATE calls SET ended_at=?, turns=?, interrupts=?, p50_first_token_ms=?, "
                "p95_first_token_ms=?, end_reason=? WHERE call_sid=? AND ended_at IS NULL",
                (time.time(), turns, interrupts, p50, p95, end_reason, call_sid),
            )
    await run(q)


# ---------- outbound jobs ----------

async def create_job(token: str, to_number: str):
    def q(conn):
        now = time.time()
        with tx(conn):
            conn.execute(
                "INSERT INTO outbound_jobs (token, to_number, state, created_at, updated_at) "
                "VALUES (?, ?, 'queued', ?, ?)", (token, to_number, now, now))
    await run(q)


async def claim_job(token: str, call_sid: str, new_state: str) -> bool:
    """Atomically move a queued job to answered/machine. Returns False if unknown or already used."""
    def q(conn):
        with tx(conn):
            cur = conn.execute(
                "UPDATE outbound_jobs SET state=?, call_sid=?, updated_at=? "
                "WHERE token=? AND state='queued'",
                (new_state, call_sid, time.time(), token))
            return cur.rowcount == 1
    return await run(q)


async def set_job_state(token: str, state: str):
    def q(conn):
        with tx(conn):
            conn.execute("UPDATE outbound_jobs SET state=?, updated_at=? WHERE token=?",
                         (state, time.time(), token))
    await run(q)


async def job_state(token: str):
    def q(conn):
        row = conn.execute("SELECT state FROM outbound_jobs WHERE token=?", (token,)).fetchone()
        return row["state"] if row else None
    return await run(q)


# ---------- rate limits ----------

async def rate_allow(key: str, limit: int, window_s: int) -> bool:
    """Count-and-record in one write transaction so concurrent requests can't both slip through."""
    def q(conn):
        now = time.time()
        with tx(conn):
            n = conn.execute("SELECT COUNT(*) FROM rate_events WHERE key=? AND created_at>?",
                             (key, now - window_s)).fetchone()[0]
            if n >= limit:
                return False
            conn.execute("INSERT INTO rate_events (key, created_at) VALUES (?, ?)", (key, now))
            return True
    return await run(q)


async def ping() -> bool:
    return await run(lambda c: c.execute("SELECT 1").fetchone()[0] == 1)


# ---------- users ----------

async def owner_user(phone: str) -> int:
    def q(conn):
        with tx(conn):
            conn.execute("INSERT OR IGNORE INTO users (kind, phone, created_at) VALUES ('owner', ?, ?)",
                         (phone, time.time()))
            return conn.execute("SELECT id FROM users WHERE phone=?", (phone,)).fetchone()["id"]
    return await run(q)


async def guest_user(call_sid: str) -> int:
    """Each inbound demo call gets its own throwaway user, so callers never see
    each other's alerts and caller ID (which can be spoofed) grants nothing."""
    def q(conn):
        with tx(conn):
            conn.execute("INSERT OR IGNORE INTO users (kind, guest_call, created_at) VALUES ('guest', ?, ?)",
                         (call_sid, time.time()))
            return conn.execute("SELECT id FROM users WHERE guest_call=?", (call_sid,)).fetchone()["id"]
    return await run(q)


# ---------- alerts ----------

# Alerts the user still has (shown, counted toward the limit, deletable).
ACTIVE = "('armed', 'calling', 'triggered')"


async def user_kind(user_id: int) -> str | None:
    def q(conn):
        r = conn.execute("SELECT kind FROM users WHERE id=?", (user_id,)).fetchone()
        return r["kind"] if r else None
    return await run(q)


async def alerts_to_watch() -> list[dict]:
    """Armed alerts that may place a phone call. Policy: only the owner's alerts.
    Guests have no stored phone number, and the demo never calls numbers it
    hasn't verified, so guest alerts are saved and listed but never dial out."""
    def q(conn):
        rows = conn.execute(
            "SELECT a.id, a.user_id, a.symbol, a.direction, a.threshold_pct, a.trigger_count, "
            "a.last_triggered_at, u.phone FROM alerts a JOIN users u ON u.id = a.user_id "
            "WHERE a.status='armed' AND u.kind='owner' AND u.phone IS NOT NULL ORDER BY a.id").fetchall()
        return [dict(r) for r in rows]
    return await run(q)

async def list_alerts(user_id: int) -> list[dict]:
    def q(conn):
        rows = conn.execute(
            "SELECT id, symbol, direction, threshold_pct FROM alerts "
            f"WHERE user_id=? AND status IN {ACTIVE} ORDER BY id", (user_id,)).fetchall()
        return [dict(r) for r in rows]
    return await run(q)


# ---------- operations (confirm-before-write) ----------

async def create_operation(op_id, user_id, call_sid, kind, payload_json, turn, ttl_s=300):
    def q(conn):
        now = time.time()
        with tx(conn):
            # Only one pending proposal per call: a new one replaces the old.
            conn.execute("UPDATE operations SET state='cancelled' WHERE call_sid=? AND state='proposed'",
                         (call_sid,))
            conn.execute(
                "INSERT INTO operations (id, user_id, call_sid, kind, payload, proposed_turn, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (op_id, user_id, call_sid, kind, payload_json, turn, now, now + ttl_s))
    await run(q)


async def commit_operation(op_id: str, user_id: int, call_sid: str, current_turn: int, max_alerts: int):
    """Atomically apply a proposed operation. Returns (status, details).

    The proposal must belong to this user and call, be unexpired, and have been
    made in an EARLIER turn than the confirmation, so the model can't propose and
    confirm in the same breath without the caller saying yes."""
    import json

    def q(conn):
        now = time.time()
        with tx(conn):
            op = conn.execute("SELECT * FROM operations WHERE id=? AND user_id=? AND call_sid=?",
                              (op_id, user_id, call_sid)).fetchone()
            if op is None:
                return "not_found", None
            if op["state"] != "proposed":
                return f"already_{op['state']}", None
            if op["expires_at"] < now:
                conn.execute("UPDATE operations SET state='cancelled' WHERE id=?", (op_id,))
                return "expired", None
            if current_turn <= op["proposed_turn"]:
                return "needs_caller_confirmation", None
            p = json.loads(op["payload"])
            if op["kind"] == "create_alert":
                n = conn.execute(f"SELECT COUNT(*) FROM alerts WHERE user_id=? AND status IN {ACTIVE}",
                                 (user_id,)).fetchone()[0]
                if n >= max_alerts:
                    return "alert_limit_reached", {"max": max_alerts}
                cur = conn.execute(
                    "INSERT INTO alerts (user_id, symbol, direction, threshold_pct, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (user_id, p["symbol"], p["direction"], p["threshold_pct"], now, now))
                details = {"alert_id": cur.lastrowid, **p}
            else:  # delete_alert
                cur = conn.execute("UPDATE alerts SET status='deleted', updated_at=? "
                                   f"WHERE id=? AND user_id=? AND status IN {ACTIVE}",
                                   (now, p["alert_id"], user_id))
                if cur.rowcount != 1:
                    return "not_found", None
                details = {"alert_id": p["alert_id"]}
            conn.execute("UPDATE operations SET state='committed' WHERE id=?", (op_id,))
            return "committed", details
    return await run(q)


async def cancel_operation(op_id: str, user_id: int, call_sid: str) -> bool:
    def q(conn):
        with tx(conn):
            cur = conn.execute("UPDATE operations SET state='cancelled' WHERE id=? AND user_id=? "
                               "AND call_sid=? AND state='proposed'", (op_id, user_id, call_sid))
            return cur.rowcount == 1
    return await run(q)


async def pending_operation(user_id: int, call_sid: str):
    """The one proposal still open in this call (a new proposal cancels older ones)."""
    def q(conn):
        r = conn.execute("SELECT id, kind, payload FROM operations WHERE user_id=? AND call_sid=? "
                         "AND state='proposed' ORDER BY created_at DESC LIMIT 1", (user_id, call_sid)).fetchone()
        return dict(r) if r else None
    return await run(q)


async def get_alert(alert_id: int, user_id: int):
    def q(conn):
        r = conn.execute("SELECT id, symbol, direction, threshold_pct FROM alerts "
                         f"WHERE id=? AND user_id=? AND status IN {ACTIVE}", (alert_id, user_id)).fetchone()
        return dict(r) if r else None
    return await run(q)
