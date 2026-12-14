"""SQLite access. Each call opens its own short-lived connection in a worker thread.

WAL mode + busy_timeout keep the alert loop and web requests from blocking each other.
Every query uses parameter binding.
"""
import asyncio
import contextlib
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
        with tx(conn):
            for stmt in f.read_text().split(";"):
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
