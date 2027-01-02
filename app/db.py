"""SQLite access. Each call opens its own short-lived connection in a worker thread.

WAL mode + busy_timeout keep the alert loop and web requests from blocking each other.
Every query uses parameter binding.
"""
import asyncio
import contextlib
import json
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
    conn.execute("PRAGMA secure_delete=ON")     # a deleted number is overwritten, not just unlinked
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


async def patiently(work, waits: tuple[float, ...] = (0.3, 1.0)):
    """`work()` again after a short wait if the database had a hiccup. Only for work that is done whole or not at all."""
    for wait in waits:
        try:
            return await work()
        except sqlite3.OperationalError:
            await asyncio.sleep(wait)
    return await work()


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

def _register_call(conn, call_sid, direction, mode, job_token, caller_key, resume_symbols, attested,
                   from_browser):
    with tx(conn):
        conn.execute(
            "INSERT OR IGNORE INTO calls (call_sid, direction, mode, job_token, created_at, caller_key, "
            "resume_symbols, attested, from_browser) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (call_sid, direction, mode, job_token, time.time(), caller_key,
             json.dumps(resume_symbols) if resume_symbols else None, int(attested), int(from_browser)),
        )


async def register_call(call_sid: str, direction: str, mode: str, job_token: str | None = None,
                        caller_key: str | None = None, resume_symbols: list[str] | None = None,
                        attested: bool = False, from_browser: bool = False):
    await run(_register_call, call_sid, direction, mode, job_token, caller_key, resume_symbols, attested,
              from_browser)


async def take_resume(caller_key: str, now: float) -> list[str]:
    """What this caller was talking about when their last call dropped. Read once."""
    def q(conn):
        with tx(conn):
            conn.execute("DELETE FROM resume_points WHERE expires_at <= ?", (now,))
            r = conn.execute("DELETE FROM resume_points WHERE caller_key=? RETURNING symbols", (caller_key,)).fetchone()
            return json.loads(r["symbols"]) if r else []
    return await run(q)


async def close_resume(call_sid: str, symbols: list[str], expires_at: float) -> None:
    """The call ended: remember its stocks (if any) for a call back, and drop the caller's key
    from the call row either way."""
    def q(conn):
        with tx(conn):
            r = conn.execute("SELECT caller_key FROM calls WHERE call_sid=?", (call_sid,)).fetchone()
            if r is None or r["caller_key"] is None:
                return
            conn.execute("UPDATE calls SET caller_key=NULL WHERE call_sid=?", (call_sid,))
            if symbols:
                conn.execute("INSERT OR REPLACE INTO resume_points (caller_key, symbols, expires_at) VALUES (?, ?, ?)",
                             (r["caller_key"], json.dumps(symbols), expires_at))
    await run(q)


async def get_call(call_sid: str):
    def q(conn, sid):
        row = conn.execute("SELECT * FROM calls WHERE call_sid = ?", (sid,)).fetchone()
        return dict(row) if row else None
    return await run(q, call_sid)


async def save_live_symbols(call_sid: str, symbols: list[str]) -> None:
    """What the call is about right now, so it can go on after a server restart. finish_call empties it."""
    await run(lambda c: c.execute("UPDATE calls SET live_symbols=? WHERE call_sid=? AND ended_at IS NULL",
                                  (json.dumps(symbols), call_sid)))


async def finish_call(call_sid, turns, interrupts, p50, p95, end_reason, prefetch_hits=None):
    def q(conn):
        with tx(conn):
            conn.execute(
                "UPDATE calls SET ended_at=?, turns=?, interrupts=?, p50_first_token_ms=?, "
                "p95_first_token_ms=?, end_reason=?, prefetch_hits=?, live_symbols=NULL WHERE call_sid=? AND ended_at IS NULL",
                (time.time(), turns, interrupts, p50, p95, end_reason, prefetch_hits, call_sid),
            )
    await run(q)


async def calls_since(since: float, limit: int = 5000) -> list[dict]:
    """Call rows for the dashboard. The table holds no phone numbers."""
    def q(conn):
        rows = conn.execute(
            "SELECT call_sid, direction, mode, created_at, ended_at, turns, interrupts, p50_first_token_ms, "
            "p95_first_token_ms, end_reason, prefetch_hits FROM calls WHERE created_at >= ? ORDER BY created_at "
            "DESC LIMIT ?",
            (since, limit)).fetchall()
        return [dict(r) for r in rows]
    return await run(q)


async def inbound_seconds(now: float, max_call_s: int) -> float:
    """Talk time of the last 24 hours' incoming calls. A row that never closed is a caller who hung up
    before the conversation began (or a server restart): it counts as a minute, not a full call, so
    quick hang-ups can't use up the day."""
    def q(conn):
        return conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN ended_at IS NULL AND created_at < ? THEN 60 "
            "ELSE MIN(?, MAX(0, COALESCE(ended_at, ?) - created_at)) END), 0) FROM calls "
            "WHERE direction='inbound' AND created_at > ?",
            (now - max_call_s - 60, max_call_s, now, now - 86_400)).fetchone()[0]
    return await run(q)


async def alert_counts() -> dict[str, int]:
    def q(conn):
        return {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) AS n FROM alerts WHERE status != 'deleted' GROUP BY status")}
    return await run(q)


# ---------- outbound jobs ----------

async def create_job(token: str, to_number: str, mode: str = "outbound_test", context: dict | None = None):
    def q(conn):
        now = time.time()
        with tx(conn):
            conn.execute(
                "INSERT INTO outbound_jobs (token, to_number, state, mode, context, created_at, updated_at) "
                "VALUES (?, ?, 'queued', ?, ?, ?, ?)",
                (token, to_number, mode, json.dumps(context) if context is not None else None, now, now))
    await run(q)


async def get_job(token: str) -> dict | None:
    def q(conn):
        r = conn.execute("SELECT token, state, mode, context, call_sid, created_at FROM outbound_jobs WHERE token=?",
                         (token,)).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["context"] = json.loads(d["context"]) if d["context"] else {}
        return d
    return await run(q)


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


async def start_screening(call_sid: str) -> None:
    await run(lambda c: c.execute("UPDATE calls SET screening=1 WHERE call_sid=?", (call_sid,)))


async def end_screening(call_sid: str) -> None:
    await run(lambda c: c.execute("UPDATE calls SET screening=2 WHERE call_sid=? AND screening=1", (call_sid,)))


async def save_verdict(call_sid: str, token: str, answered_by: str) -> bool:
    """Twilio's "person or voicemail?" for a call we placed. False if that call isn't this job's."""
    def q(conn):
        with tx(conn):
            return conn.execute("UPDATE calls SET answered_by=? WHERE call_sid=? AND job_token=?",
                                (answered_by[:40], call_sid, token)).rowcount == 1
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


async def rate_count(key: str, window_s: int) -> int:
    def q(conn):
        return conn.execute("SELECT COUNT(*) FROM rate_events WHERE key=? AND created_at>?",
                            (key, time.time() - window_s)).fetchone()[0]
    return await run(q)


async def rate_refund(key: str) -> None:
    """Give back one use. For guesses: take a try first (rate_allow, atomic), give it back if the
    guess was right. Checking the count first and recording a failure afterwards would let many
    guesses sent at the same moment all see a low count."""
    def q(conn):
        with tx(conn):
            conn.execute("DELETE FROM rate_events WHERE rowid = (SELECT MAX(rowid) FROM rate_events WHERE key=?)", (key,))
    await run(q)


async def rate_record(key: str) -> None:
    def q(conn):
        with tx(conn):
            conn.execute("INSERT INTO rate_events (key, created_at) VALUES (?, ?)", (key, time.time()))
    await run(q)


async def last_placed(key: str, window_s: int) -> float | None:
    """When we last called this phone, by its code. `key` is rate_key("placed")."""
    return await run(lambda c: c.execute("SELECT MAX(created_at) FROM rate_events WHERE key=? AND created_at>?",
                                         (key, time.time() - window_s)).fetchone()[0])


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


async def alerts_to_watch(now: float | None = None) -> list[dict]:
    """Armed alerts that may place a phone call. Policy: only the owner's alerts.
    Guests have no stored phone number, and the demo never calls numbers it
    hasn't verified, so guest alerts are saved and listed but never dial out.
    Alerts waiting out a retry delay, or paused by the owner, are skipped."""
    now = time.time() if now is None else now

    def q(conn):
        rows = conn.execute(
            "SELECT a.id, a.user_id, a.symbol, a.direction, a.threshold_pct, a.kind, a.target_price, a.trigger_count, "
            "a.attempts, a.last_triggered_at, u.phone FROM alerts a JOIN users u ON u.id = a.user_id "
            "WHERE a.status='armed' AND u.kind='owner' AND u.phone IS NOT NULL "
            "AND (a.next_attempt_at IS NULL OR a.next_attempt_at <= ?) "
            "AND (a.paused_until IS NULL OR a.paused_until <= ?) "
            "AND (u.calls_paused_until IS NULL OR u.calls_paused_until <= ?) ORDER BY a.id",
            (now, now, now)).fetchall()
        return [dict(r) for r in rows]
    return await run(q)


async def claim_alerts(ids: list[int]) -> list[int]:
    """armed -> calling, atomically. Returns the ids this caller won (others were taken)."""
    def q(conn):
        won = []
        now = time.time()
        with tx(conn):
            for i in ids:
                cur = conn.execute("UPDATE alerts SET status='calling', updated_at=? "
                                   "WHERE id=? AND status='armed'", (now, i))
                if cur.rowcount == 1:
                    won.append(i)
        return won
    return await run(q)


async def claim_alerts_with_job(fired: list[dict], token: str, to_number: str,
                                guest_user_id: int | None = None) -> list[dict]:
    """armed -> calling AND create the alert call's job, in ONE transaction.

    If these were separate, a late callback from an older call could arrive after the
    claim but before the new job exists, see no newer job, and close the NEW claim.
    Returns the fired alerts this caller won; the job is created only if it won any."""
    def q(conn):
        now = time.time()
        with tx(conn):
            won = [a for a in fired if conn.execute(
                "UPDATE alerts SET status='calling', updated_at=? WHERE id=? AND status='armed'",
                (now, a["id"])).rowcount == 1]
            if won:
                context = {"alerts": [{k: a.get(k) for k in ("id", "symbol", "direction", "threshold_pct", "kind", "target_price",
                                                           "change_pct", "price", "earnings_date", "days_until",
                                                           "spy_change_pct", "market_pct")}
                                      for a in won],
                           **({"guest": True, "user_id": guest_user_id} if guest_user_id is not None else {})}
                conn.execute(
                    "INSERT INTO outbound_jobs (token, to_number, state, mode, context, created_at, updated_at) "
                    "VALUES (?, ?, 'queued', 'alert', ?, ?, ?)", (token, to_number, json.dumps(context), now, now))
            return won
    return await run(q)


async def list_watchlist(user_id: int) -> list[str]:
    def q(conn):
        return [r["symbol"] for r in conn.execute("SELECT symbol FROM watchlist WHERE user_id=? ORDER BY created_at, id",
                                                  (user_id,))]
    return await run(q)


async def owner_watchlist_symbols(owner_phone: str) -> list[str]:
    def q(conn):
        return [r["symbol"] for r in conn.execute(
            "SELECT w.symbol FROM watchlist w JOIN users u ON u.id = w.user_id WHERE u.kind='owner' AND u.phone=? "
            "ORDER BY w.created_at, w.id", (owner_phone,))]
    return await run(q)


async def owner_alert_symbols(owner_phone: str) -> list[str]:
    """Stocks the owner has alerts on, oldest alert first (for the morning briefing)."""
    def q(conn):
        rows = conn.execute(
            "SELECT a.symbol FROM alerts a JOIN users u ON u.id = a.user_id WHERE u.kind='owner' AND u.phone=? "
            f"AND a.status IN {ACTIVE} ORDER BY a.id", (owner_phone,)).fetchall()
        return list(dict.fromkeys(r["symbol"] for r in rows))
    return await run(q)


async def claim_briefing_job(token: str, to_number: str, context: dict, now: float, day_start: float,
                             max_attempts: int, retry_s: float, stuck_s: float) -> bool:
    """Create today's briefing job if a call is due, in ONE transaction. Not due when:
    today's briefing was already answered; a briefing call is ringing; an alert call is in
    progress (the phone would be busy); today's attempts are used up; or the last attempt
    was less than retry_s ago. Everything is measured from the jobs' created_at against the
    caller's `now`, so the decision doesn't depend on when callbacks arrive."""
    def q(conn):
        with tx(conn):
            jobs = conn.execute("SELECT state, created_at FROM outbound_jobs WHERE mode='briefing' "
                                "AND created_at >= ? ORDER BY created_at", (day_start,)).fetchall()
            if any(j["state"] in ("answered", "completed") for j in jobs):
                return False
            if any(j["state"] == "queued" and j["created_at"] > now - stuck_s for j in jobs):
                return False
            if len(jobs) >= max_attempts or (jobs and jobs[-1]["created_at"] + retry_s > now):
                return False
            if conn.execute("SELECT 1 FROM alerts WHERE status='calling' LIMIT 1").fetchone():
                return False
            conn.execute(
                "INSERT INTO outbound_jobs (token, to_number, state, mode, context, created_at, updated_at) "
                "VALUES (?, ?, 'queued', 'briefing', ?, ?, ?)", (token, to_number, json.dumps(context), now, now))
            return True
    return await run(q)


async def finish_alert_call(ids: list[int], answered: bool, max_attempts: int, retry_s: float,
                            job_token: str | None = None) -> None:
    """Close out an alert call. Answered -> triggered for today. Not answered -> retry
    later, or give up for today after max_attempts.

    Only touches alerts still 'calling', so a repeated status callback changes nothing.
    With job_token, it also skips an alert that a NEWER alert job already covers: this
    callback is then a late one from an older call (for example after a demo reset).
    "Newer" uses the jobs table's insertion order (rowid), not clock time, so equal
    timestamps or a clock that steps backwards can't confuse old and new calls.
    rowid stays increasing because purge_old always keeps the newest job and the app never
    runs VACUUM (it may renumber rowids in tables without an INTEGER PRIMARY KEY).
    The new job is created in the same transaction as the claim (claim_alerts_with_job),
    so there is no moment where an alert is 'calling' without its newer job existing."""
    def q(conn):
        now = time.time()
        with tx(conn):
            job_row = None
            if job_token is not None:
                r = conn.execute("SELECT rowid FROM outbound_jobs WHERE token=?", (job_token,)).fetchone()
                job_row = r[0] if r else None
            for i in ids:
                row = conn.execute("SELECT attempts FROM alerts WHERE id=? AND status='calling'", (i,)).fetchone()
                if row is None:
                    continue
                if job_row is not None and conn.execute(
                        "SELECT 1 FROM outbound_jobs j, json_each(j.context, '$.alerts') e "
                        "WHERE j.mode='alert' AND j.rowid > ? AND json_extract(e.value, '$.id') = ? LIMIT 1",
                        (job_row, i)).fetchone():
                    continue
                if answered:
                    conn.execute("UPDATE alerts SET status='triggered', trigger_count=trigger_count+1, "
                                 "last_triggered_at=?, attempts=0, next_attempt_at=NULL, "
                                 "last_result='answered', updated_at=? WHERE id=?", (now, now, i))
                elif row["attempts"] + 1 < max_attempts:
                    conn.execute("UPDATE alerts SET status='armed', attempts=attempts+1, next_attempt_at=?, "
                                 "last_result='no_answer', updated_at=? WHERE id=?", (now + retry_s, now, i))
                else:
                    conn.execute("UPDATE alerts SET status='triggered', last_triggered_at=?, attempts=0, "
                                 "next_attempt_at=NULL, last_result='gave_up', updated_at=? WHERE id=?",
                                 (now, now, i))
    await run(q)


async def reset_demo_alerts(owner_phone: str, symbol: str | None = None,
                            alert_id: int | None = None) -> dict:
    """Make the owner's fired alerts watch again, so a demo can be repeated.

    Narrow on purpose: only the owner's alerts (matched by OWNER_PHONE), only the given
    symbol or alert id, and only alerts that already fired or are waiting to retry.
    An alert in 'calling' is left alone, since a call for it is in progress. Every alert
    here runs on simulated data (there is no live market source), so all of them are
    demo alerts. If a real data source is added, add a demo flag and filter on it."""
    def q(conn):
        now = time.time()
        cond, args = "u.phone=? AND u.kind='owner'", [owner_phone]
        if alert_id is not None:
            cond += " AND a.id=?"
            args.append(alert_id)
        if symbol is not None:
            cond += " AND a.symbol=?"
            args.append(symbol)
        with tx(conn):
            rows = conn.execute(f"SELECT a.id, a.status, a.attempts FROM alerts a JOIN users u ON u.id=a.user_id "
                                f"WHERE {cond}", args).fetchall()
            reset, skipped = [], []
            for r in rows:
                if r["status"] == "triggered" or (r["status"] == "armed" and r["attempts"] > 0):
                    conn.execute("UPDATE alerts SET status='armed', attempts=0, next_attempt_at=NULL, "
                                 "updated_at=? WHERE id=?", (now, r["id"]))
                    reset.append(r["id"])
                elif r["status"] == "calling":
                    skipped.append(r["id"])
            return {"reset": reset, "skipped_calling": skipped}
    return await run(q)


async def rearm_alerts(day_start: float, stuck_before: float) -> int:
    """Start of a new day: triggered alerts watch again. Also recover alerts stuck in
    'calling' (the server restarted, or Twilio's final callback never reached us).

    A stuck alert is closed by what its latest call job shows: if the owner picked up
    (job 'answered' or 'completed'), the alert counts as delivered for today, so a lost
    callback can't cause a second call. Otherwise it is re-armed as an unanswered attempt."""
    def q(conn):
        now = time.time()
        with tx(conn):
            # Price alerts fire once: they are not re-armed (see migration 005).
            a = conn.execute("UPDATE alerts SET status='armed', attempts=0, next_attempt_at=NULL, updated_at=? "
                             "WHERE status='triggered' AND kind IN ('pct', 'relative') AND last_triggered_at < ?",
                             (now, day_start)).rowcount
            stuck = conn.execute("SELECT id FROM alerts WHERE status='calling' AND updated_at < ?",
                                 (stuck_before,)).fetchall()
            for r in stuck:
                job = conn.execute(
                    "SELECT j.state FROM outbound_jobs j, json_each(j.context, '$.alerts') e "
                    "WHERE j.mode='alert' AND json_extract(e.value, '$.id') = ? ORDER BY j.rowid DESC LIMIT 1",
                    (r["id"],)).fetchone()
                if job is not None and job["state"] in ("answered", "completed"):
                    conn.execute("UPDATE alerts SET status='triggered', trigger_count=trigger_count+1, "
                                 "last_triggered_at=?, attempts=0, next_attempt_at=NULL, "
                                 "last_result='answered', updated_at=? WHERE id=?", (now, now, r["id"]))
                else:
                    conn.execute("UPDATE alerts SET status='armed', attempts=attempts+1, updated_at=? "
                                 "WHERE id=?", (now, r["id"]))
            return a + len(stuck)
    return await run(q)

async def alert_status(alert_id: int) -> dict | None:
    def q(conn):
        r = conn.execute("SELECT id, status, attempts, trigger_count, last_result, next_attempt_at "
                         "FROM alerts WHERE id=?", (alert_id,)).fetchone()
        return dict(r) if r else None
    return await run(q)


# ---------- demo market overrides ----------

async def set_override(symbol: str, change_pct: float, minutes: int) -> None:
    def q(conn):
        now = time.time()
        with tx(conn):
            conn.execute("INSERT INTO market_overrides (symbol, change_pct, expires_at, created_at) "
                         "VALUES (?, ?, ?, ?) ON CONFLICT(symbol) DO UPDATE SET "
                         "change_pct=excluded.change_pct, expires_at=excluded.expires_at, "
                         "created_at=excluded.created_at", (symbol, change_pct, now + minutes * 60, now))
    await run(q)


async def clear_overrides() -> None:
    def q(conn):
        with tx(conn):
            conn.execute("DELETE FROM market_overrides")
    await run(q)


async def ring_once_symbols(now: float) -> set[str]:
    """Stocks of a voice-requested demo that hasn't rung yet."""
    def q(conn):
        return {r["symbol"] for r in conn.execute(
            "SELECT symbol FROM market_overrides WHERE ring_once=1 AND expires_at > ?", (now,))}
    return await run(q)


async def clear_ring_once(symbols: list[str]) -> None:
    def q(conn):
        with tx(conn):
            conn.executemany("UPDATE market_overrides SET ring_once=0 WHERE symbol=?", [(s,) for s in symbols])
    await run(q)


async def active_overrides(user_id: int | None = None) -> dict[str, float]:
    """The demo market events in force: everyone's, plus the ones only this caller sees."""
    def q(conn):
        now = time.time()
        rows = conn.execute("SELECT symbol, change_pct FROM market_overrides WHERE expires_at > ?", (now,)).fetchall()
        if user_id is not None:
            rows += conn.execute("SELECT symbol, change_pct FROM user_events WHERE user_id=? AND expires_at > ?",
                                 (user_id, now)).fetchall()
        return {r["symbol"]: r["change_pct"] for r in rows}
    return await run(q)


async def event_times(user_id: int | None, tour_s: float) -> dict[str, float]:
    """When each demo event in force was set off. A tour's own event keeps only its end, `tour_s` later."""
    def q(conn):
        now = time.time()
        out = {r["symbol"]: r["created_at"] for r in conn.execute(
            "SELECT symbol, created_at FROM market_overrides WHERE expires_at > ?", (now,))}
        if user_id is not None:
            out.update({r["symbol"]: r["expires_at"] - tour_s for r in conn.execute(
                "SELECT symbol, expires_at FROM user_events WHERE user_id=? AND expires_at > ?", (user_id, now))})
        return out
    return await run(q)


async def list_alerts(user_id: int) -> list[dict]:
    def q(conn):
        rows = conn.execute(
            "SELECT id, symbol, direction, kind, threshold_pct, target_price FROM alerts "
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


async def cancel_open_operations(call_sid: str) -> None:
    """Nothing this call asked before is waiting for an answer any more."""
    await run(lambda c: c.execute("UPDATE operations SET state='cancelled' WHERE call_sid=? AND state='proposed'", (call_sid,)))


async def commit_operation(op_id: str, user_id: int, call_sid: str, current_turn: int, max_alerts: int,
                           max_watchlist: int = 10, max_holdings: int = 10):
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
            if current_turn > op["proposed_turn"] + 1:
                # Consent must be the caller's very next turn after hearing the proposal.
                # A "yes" two turns later answers something else ("want the news?").
                conn.execute("UPDATE operations SET state='cancelled' WHERE id=?", (op_id,))
                return "stale", None
            p = json.loads(op["payload"])
            if op["kind"] == "create_alert":
                n = conn.execute(f"SELECT COUNT(*) FROM alerts WHERE user_id=? AND status IN {ACTIVE}",
                                 (user_id,)).fetchone()[0]
                if n >= max_alerts:
                    return "alert_limit_reached", {"max": max_alerts}
                if p.get("event") == "earnings":
                    kind = "earnings"
                elif p.get("target_price") is not None:
                    kind = "price"
                else:
                    kind = "relative" if p.get("versus") == "market" else "pct"
                cur = conn.execute(
                    "INSERT INTO alerts (user_id, symbol, direction, kind, threshold_pct, target_price, created_at, "
                    "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (user_id, p["symbol"], p["direction"], kind, p.get("threshold_pct"), p.get("target_price"),
                     now, now))
                details = {"alert_id": cur.lastrowid, **p}
            elif op["kind"] == "watch_add":
                n = conn.execute("SELECT COUNT(*) FROM watchlist WHERE user_id=?", (user_id,)).fetchone()[0]
                if n >= max_watchlist:
                    return "watch_limit_reached", {"max": max_watchlist}
                conn.execute("INSERT OR IGNORE INTO watchlist (user_id, symbol, created_at) VALUES (?, ?, ?)",
                             (user_id, p["symbol"], now))
                details = {"symbol": p["symbol"]}
            elif op["kind"] == "update_alert":
                kind = ("price" if p.get("target_price") is not None
                        else "relative" if p.get("versus") == "market" else "pct")
                # An edited alert watches again from scratch, even if the old one fired today.
                cur = conn.execute(
                    "UPDATE alerts SET direction=?, kind=?, threshold_pct=?, target_price=?, status='armed', "
                    "attempts=0, next_attempt_at=NULL, updated_at=? "
                    "WHERE id=? AND user_id=? AND status IN ('armed', 'triggered')",
                    (p["direction"], kind, p.get("threshold_pct"), p.get("target_price"), now, p["alert_id"],
                     user_id))
                if cur.rowcount != 1:
                    return "not_found", None
                details = dict(p)
            elif op["kind"] == "pause_alerts":
                until = p["until"] if p["action"] == "pause" else None
                if p.get("symbol"):
                    conn.execute(f"UPDATE alerts SET paused_until=?, updated_at=? WHERE user_id=? AND symbol=? "
                                 f"AND status IN {ACTIVE}", (until, now, user_id, p["symbol"]))
                else:
                    conn.execute("UPDATE users SET calls_paused_until=? WHERE id=?", (until, user_id))
                    if until is None:
                        conn.execute("UPDATE alerts SET paused_until=NULL WHERE user_id=?", (user_id,))
                details = {"action": p["action"], "symbol": p.get("symbol"), "until": until}
            elif op["kind"] == "holding_set":
                exists = conn.execute("SELECT 1 FROM holdings WHERE user_id=? AND symbol=?",
                                      (user_id, p["symbol"])).fetchone()
                n = conn.execute("SELECT COUNT(*) FROM holdings WHERE user_id=?", (user_id,)).fetchone()[0]
                if not exists and n >= max_holdings:
                    return "holding_limit_reached", {"max": max_holdings}
                conn.execute("INSERT INTO holdings (user_id, symbol, shares, created_at, updated_at) "
                             "VALUES (?, ?, ?, ?, ?) ON CONFLICT(user_id, symbol) DO UPDATE SET "
                             "shares=excluded.shares, updated_at=excluded.updated_at",
                             (user_id, p["symbol"], p["shares"], now, now))
                details = {"symbol": p["symbol"], "shares": p["shares"]}
            elif op["kind"] == "holding_remove":
                conn.execute("DELETE FROM holdings WHERE user_id=? AND symbol=?", (user_id, p["symbol"]))
                details = {"symbol": p["symbol"]}
            elif op["kind"] == "set_pref":
                conn.execute(
                    "INSERT INTO owner_prefs (user_id, brevity, favorite, updated_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(user_id) DO UPDATE SET "
                    "brevity=COALESCE(excluded.brevity, owner_prefs.brevity), "
                    "favorite=COALESCE(excluded.favorite, owner_prefs.favorite), "
                    "updated_at=excluded.updated_at",
                    (user_id, p.get("brevity"), p.get("favorite"), now))
                details = {k: v for k, v in p.items() if v is not None}
            elif op["kind"] == "schedule_briefing":
                if p["action"] == "cancel":
                    conn.execute("UPDATE scheduled_briefings SET state='cancelled' WHERE user_id=? "
                                 "AND state='pending'", (user_id,))
                    details = {"action": "cancel"}
                else:
                    conn.execute("UPDATE scheduled_briefings SET state='cancelled' WHERE user_id=? "
                                 "AND state='pending'", (user_id,))      # one scheduled call at a time
                    conn.execute("INSERT INTO scheduled_briefings (user_id, fire_at, label, created_at) "
                                 "VALUES (?, ?, ?, ?)", (user_id, p["fire_at"], p["label"], now))
                    details = {"action": "schedule", "label": p["label"]}
            elif op["kind"] == "run_demo":
                sym, pct = p["symbol"], p["change_pct"]
                # Only an alert this move really fires counts; otherwise the phone would never ring.
                match = [r["id"] for r in conn.execute(
                    f"SELECT id FROM alerts WHERE user_id=? AND symbol=? AND kind='pct' AND status IN {ACTIVE} "
                    "AND threshold_pct <= ? AND direction IN (?, 'either')",
                    (user_id, sym, abs(pct), "down" if pct < 0 else "up"))]
                n = conn.execute(f"SELECT COUNT(*) FROM alerts WHERE user_id=? AND status IN {ACTIVE}",
                                 (user_id,)).fetchone()[0]
                if not match and n >= max_alerts:
                    return "alert_limit_reached", {"max": max_alerts}
                conn.execute("INSERT INTO market_overrides (symbol, change_pct, expires_at, created_at, ring_once) "
                             "VALUES (?, ?, ?, ?, 1) ON CONFLICT(symbol) DO UPDATE SET "
                             "change_pct=excluded.change_pct, expires_at=excluded.expires_at, "
                             "created_at=excluded.created_at, ring_once=1", (sym, pct, now + 1800, now))
                for i in match:
                    conn.execute("UPDATE alerts SET paused_until=NULL, next_attempt_at=NULL WHERE id=?", (i,))
                created = False
                if not match:
                    conn.execute("INSERT INTO alerts (user_id, symbol, direction, kind, threshold_pct, "
                                 "created_at, updated_at) VALUES (?, ?, ?, 'pct', ?, ?, ?)",
                                 (user_id, sym, "down" if pct < 0 else "up",
                                  float(max(1, min(5, int(abs(pct))))), now, now))
                    created = True
                # Re-arm fired alerts for this stock so the demo repeats (a live call is left alone).
                conn.execute("UPDATE alerts SET status='armed', attempts=0, next_attempt_at=NULL, updated_at=? "
                             "WHERE user_id=? AND symbol=? AND status='triggered'", (now, user_id, sym))
                details = {"symbol": sym, "change_pct": pct, "alert_created": created}
            elif op["kind"] == "verify_phone":
                details = {}                     # the session sends the code (CallSession._send_code)
            elif op["kind"] == "watch_remove":
                conn.execute("DELETE FROM watchlist WHERE user_id=? AND symbol=?", (user_id, p["symbol"]))
                details = {"symbol": p["symbol"]}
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


async def cancel_turn_operations(user_id: int, call_sid: str, turns: list[int]) -> int:
    """Cancel open proposals made in the given caller turns (turns whose reply was cut off,
    so the caller never heard the change read back in full)."""
    if not turns:
        return 0

    def q(conn):
        marks = ",".join("?" * len(turns))
        with tx(conn):
            return conn.execute(f"UPDATE operations SET state='cancelled' WHERE user_id=? AND call_sid=? "
                                f"AND state='proposed' AND proposed_turn IN ({marks})",
                                (user_id, call_sid, *turns)).rowcount
    return await run(q)


async def cancel_stale_operations(user_id: int, call_sid: str, current_turn: int) -> int:
    """Cancel proposals the caller didn't answer on the very next turn."""
    def q(conn):
        with tx(conn):
            return conn.execute("UPDATE operations SET state='cancelled' WHERE user_id=? AND call_sid=? "
                                "AND state='proposed' AND proposed_turn < ?",
                                (user_id, call_sid, current_turn - 1)).rowcount
    return await run(q)


async def pending_operation(user_id: int, call_sid: str):
    """The one proposal still open in this call (a new proposal cancels older ones)."""
    def q(conn):
        r = conn.execute("SELECT id, kind, payload, proposed_turn FROM operations WHERE user_id=? AND call_sid=? "
                         "AND state='proposed' ORDER BY created_at DESC LIMIT 1", (user_id, call_sid)).fetchone()
        return dict(r) if r else None
    return await run(q)


async def get_alert(alert_id: int, user_id: int):
    def q(conn):
        r = conn.execute("SELECT id, symbol, direction, kind, threshold_pct, target_price FROM alerts "
                         f"WHERE id=? AND user_id=? AND status IN {ACTIVE}", (alert_id, user_id)).fetchone()
        return dict(r) if r else None
    return await run(q)


# ---------- pauses ----------

async def calls_paused(owner_phone: str, now: float) -> bool:
    """Has the owner paused every outbound call (alerts and the briefing) until after `now`?"""
    def q(conn):
        r = conn.execute("SELECT calls_paused_until FROM users WHERE kind='owner' AND phone=?",
                         (owner_phone,)).fetchone()
        return bool(r and r["calls_paused_until"] and r["calls_paused_until"] > now)
    return await run(q)


# ---------- missed alert calls ----------

async def record_missed(job_token: str) -> int:
    """An alert call that nobody answered: remember each alert it was about (once per call)."""
    def q(conn):
        r = conn.execute("SELECT context FROM outbound_jobs WHERE token=? AND mode='alert'", (job_token,)).fetchone()
        if r is None or not r["context"]:
            return 0
        n, now = 0, time.time()
        with tx(conn):
            for a in json.loads(r["context"]).get("alerts", []):
                owner = conn.execute("SELECT user_id FROM alerts WHERE id=?", (a["id"],)).fetchone()
                if owner is None:
                    continue
                n += conn.execute("INSERT OR IGNORE INTO missed_alerts (user_id, alert_id, job_token, symbol, detail, "
                                  "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                                  (owner["user_id"], a["id"], job_token, a["symbol"], json.dumps(a), now)).rowcount
        return n
    return await run(q)


async def alerts_heard(alert_ids: list[int]) -> None:
    """An alert call for these alerts was answered: what was missed before is now heard."""
    if not alert_ids:
        return

    def q(conn):
        marks = ",".join("?" * len(alert_ids))
        with tx(conn):
            conn.execute(f"UPDATE missed_alerts SET heard_at=? WHERE heard_at IS NULL AND alert_id IN ({marks})",
                         (time.time(), *alert_ids))
    await run(q)


async def unheard_missed(user_id: int, since: float) -> list[dict]:
    def q(conn):
        rows = conn.execute("SELECT id, alert_id, symbol, detail, created_at FROM missed_alerts WHERE user_id=? "
                            "AND heard_at IS NULL AND created_at >= ? ORDER BY id", (user_id, since)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]
    return await run(q)


async def mark_missed_heard(ids: list[int]) -> None:
    if not ids:
        return

    def q(conn):
        marks = ",".join("?" * len(ids))
        with tx(conn):
            conn.execute(f"UPDATE missed_alerts SET heard_at=? WHERE id IN ({marks})", (time.time(), *ids))
    await run(q)


# ---------- call timeline ----------

async def save_events(call_sid: str, events: list[dict]) -> None:
    def q(conn):
        with tx(conn):
            conn.executemany("INSERT INTO call_events (call_sid, t_ms, kind, detail) VALUES (?, ?, ?, ?)",
                             [(call_sid, e["t_ms"], e["kind"], json.dumps(e["detail"]) if e["detail"] else None)
                              for e in events])
    await run(q)


async def find_call(suffix: str) -> dict | None:
    """The newest call whose id ends with `suffix` (the dashboard shows the last six characters)."""
    def q(conn):
        r = conn.execute("SELECT call_sid, direction, mode, created_at, ended_at FROM calls WHERE call_sid LIKE ? "
                         "ORDER BY created_at DESC LIMIT 1", ("%" + suffix,)).fetchone()
        return dict(r) if r else None
    return await run(q)


async def call_events(call_sid: str) -> list[dict]:
    def q(conn):
        rows = conn.execute("SELECT t_ms, kind, detail FROM call_events WHERE call_sid=? ORDER BY id",
                            (call_sid,)).fetchall()
        return [{"t_ms": r["t_ms"], "kind": r["kind"], "detail": json.loads(r["detail"]) if r["detail"] else {}}
                for r in rows]
    return await run(q)


# ---------- demo holdings ----------

async def list_holdings(user_id: int) -> list[dict]:
    def q(conn):
        return [dict(r) for r in conn.execute("SELECT symbol, shares FROM holdings WHERE user_id=? "
                                              "ORDER BY created_at, id", (user_id,))]
    return await run(q)


async def committed_operations(call_sid: str) -> list[dict]:
    """Changes saved during one call, oldest first (for the call summary email)."""
    def q(conn):
        return [dict(r) for r in conn.execute("SELECT kind, payload FROM operations WHERE call_sid=? "
                                              "AND state='committed' ORDER BY created_at", (call_sid,))]
    return await run(q)


async def ensure_demo_alert(user_id: int, symbol: str, direction: str, threshold_pct: float) -> bool:
    """For the admin demo button: give the owner an alert on `symbol` if they have none.
    Returns True if one was created."""
    def q(conn):
        now = time.time()
        with tx(conn):
            if conn.execute(f"SELECT 1 FROM alerts WHERE user_id=? AND symbol=? AND status IN {ACTIVE}",
                            (user_id, symbol)).fetchone():
                return False
            conn.execute("INSERT INTO alerts (user_id, symbol, direction, kind, threshold_pct, created_at, updated_at) "
                         "VALUES (?, ?, ?, 'pct', ?, ?, ?)", (user_id, symbol, direction, threshold_pct, now, now))
            return True
    return await run(q)


# ---------- owner preferences (G5) ----------

async def get_pref(user_id: int) -> dict | None:
    def q(conn):
        r = conn.execute("SELECT brevity, favorite FROM owner_prefs WHERE user_id=?", (user_id,)).fetchone()
        return dict(r) if r else None
    return await run(q)


# ---------- scheduled briefing calls (G3) ----------

async def pending_scheduled(user_id: int) -> dict | None:
    def q(conn):
        r = conn.execute("SELECT id, fire_at, label FROM scheduled_briefings WHERE user_id=? AND state='pending' "
                         "ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
        return dict(r) if r else None
    return await run(q)


async def claim_due_scheduled(now: float) -> list[dict]:
    """pending -> placed, atomically, so two watcher passes can never both dial."""
    def q(conn):
        with tx(conn):
            if conn.execute("SELECT 1 FROM alerts WHERE status='calling' LIMIT 1").fetchone():
                return []                      # the phone is busy with an alert call; a later pass rings
            rows = [dict(r) for r in conn.execute(
                "SELECT s.id, s.user_id, s.label, u.phone FROM scheduled_briefings s JOIN users u ON u.id=s.user_id "
                "WHERE s.state='pending' AND s.fire_at <= ? AND u.kind='owner'", (now,))]
            won = [r for r in rows if conn.execute(
                "UPDATE scheduled_briefings SET state='placed' WHERE id=? AND state='pending'",
                (r["id"],)).rowcount == 1]
            return won
    return await run(q)


# ---------- alert history (G4) ----------

async def alert_history(user_id: int, since: float) -> list[dict]:
    """Alerts of this user that fired in the window, newest first (deleted ones excluded)."""
    def q(conn):
        rows = conn.execute(
            "SELECT symbol, kind, direction, threshold_pct, target_price, last_result, last_triggered_at "
            "FROM alerts WHERE user_id=? AND status != 'deleted' AND last_triggered_at >= ? "
            "ORDER BY last_triggered_at DESC", (user_id, since)).fetchall()
        return [dict(r) for r in rows]
    return await run(q)


# ---------- verified guest phones ----------

async def guest_alerts_to_watch(now: float) -> list[dict]:
    """Armed alerts of guests who verified a phone and haven't expired."""
    def q(conn):
        rows = conn.execute(
            "SELECT a.id, a.user_id, a.symbol, a.direction, a.threshold_pct, a.kind, a.target_price, a.attempts, v.phone "
            "FROM alerts a JOIN verified_phones v ON v.user_id = a.user_id WHERE a.status='armed' AND v.expires_at > ? "
            "AND (a.next_attempt_at IS NULL OR a.next_attempt_at <= ?) "
            "AND (a.paused_until IS NULL OR a.paused_until <= ?) ORDER BY a.id", (now, now, now)).fetchall()
        return [dict(r) for r in rows]
    return await run(q)


async def is_verified(phone: str, now: float) -> bool:
    return await run(lambda c: c.execute("SELECT 1 FROM verified_phones WHERE phone=? AND expires_at > ?",
                                         (phone, now)).fetchone() is not None)


async def verified_phone(user_id: int) -> str | None:
    def q(conn):
        r = conn.execute("SELECT phone FROM verified_phones WHERE user_id=?", (user_id,)).fetchone()
        return r["phone"] if r else None
    return await run(q)


async def safe_words(user_id: int, fresh: str, replace: bool = False) -> str:
    """This person's safe words. `fresh` is kept if they have none yet, or want new ones."""
    def q(conn):
        with tx(conn):
            conn.execute(f"INSERT OR {'REPLACE' if replace else 'IGNORE'} INTO safe_words (user_id, words, created_at) "
                         "VALUES (?, ?, ?)", (user_id, fresh, time.time()))
            return conn.execute("SELECT words FROM safe_words WHERE user_id=?", (user_id,)).fetchone()["words"]
    return await run(q)


async def person_prefs(user_id: int) -> dict:
    def q(conn):
        r = conn.execute("SELECT slow, last_call_at FROM person_prefs WHERE user_id=?", (user_id,)).fetchone()
        return dict(r) if r else {"slow": 0, "last_call_at": None}
    return await run(q)


async def save_last_call(user_id: int, now: float) -> None:
    await run(lambda c: c.execute("INSERT INTO person_prefs (user_id, last_call_at) VALUES (?, ?) "
                                  "ON CONFLICT(user_id) DO UPDATE SET last_call_at=excluded.last_call_at", (user_id, now)))


async def save_slow(user_id: int, slow: bool) -> None:
    await run(lambda c: c.execute("INSERT INTO person_prefs (user_id, slow) VALUES (?, ?) "
                                  "ON CONFLICT(user_id) DO UPDATE SET slow=excluded.slow", (user_id, int(slow))))


def _forget_phone(conn, user_id: int) -> None:
    conn.execute("DELETE FROM person_prefs WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM safe_words WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM alerts WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM callbacks WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM verified_phones WHERE user_id=?", (user_id,))


async def verify_phone(user_id: int, phone: str, phone_key: str, now: float, expires_at: float) -> int:
    """The caller typed the right code. Alerts from an earlier verified call with this phone move
    to this caller. Returns how many alerts they have."""
    def q(conn):
        with tx(conn):
            conn.execute("DELETE FROM opt_outs WHERE phone_key=?", (phone_key,))
            old = conn.execute("SELECT user_id FROM verified_phones WHERE phone=? AND user_id != ?",
                               (phone, user_id)).fetchone()
            if old is not None:
                conn.execute("UPDATE alerts SET user_id=? WHERE user_id=?", (user_id, old["user_id"]))
                conn.execute("UPDATE OR REPLACE safe_words SET user_id=? WHERE user_id=?", (user_id, old["user_id"]))
                conn.execute("INSERT OR IGNORE INTO person_prefs (user_id, slow, last_call_at) "
                             "SELECT ?, slow, last_call_at FROM person_prefs WHERE user_id=?", (user_id, old["user_id"]))
                conn.execute("DELETE FROM person_prefs WHERE user_id=?", (old["user_id"],))
                conn.execute("DELETE FROM verified_phones WHERE user_id=?", (old["user_id"],))
            conn.execute("INSERT OR REPLACE INTO verified_phones (user_id, phone, verified_at, expires_at) "
                         "VALUES (?, ?, ?, ?)", (user_id, phone, now, expires_at))
            return conn.execute(f"SELECT COUNT(*) FROM alerts WHERE user_id=? AND status IN {ACTIVE}",
                                (user_id,)).fetchone()[0]
    return await run(q)


async def opt_out(phone: str, phone_key: str, remember: bool = True) -> None:
    """Stop calling this phone: delete the number and its alerts, and remember only its hash. Without
    `remember`, the calls stop but the phone can be verified again: used when only a caller ID,
    which can be faked, says who is asking."""
    def q(conn):
        now = time.time()
        with tx(conn):
            r = conn.execute("SELECT user_id FROM verified_phones WHERE phone=?", (phone,)).fetchone()
            if r is not None:
                _forget_phone(conn, r["user_id"])
            if remember:
                conn.execute("INSERT OR REPLACE INTO opt_outs (phone_key, created_at) VALUES (?, ?)", (phone_key, now))
    await run(q)


async def opted_out(phone_keys: str | list[str], since: float) -> bool:
    keys = [phone_keys] if isinstance(phone_keys, str) else phone_keys
    marks = ",".join("?" * len(keys))
    return await run(lambda c: c.execute(f"SELECT 1 FROM opt_outs WHERE phone_key IN ({marks}) AND created_at > ?",
                                         (*keys, since)).fetchone() is not None)


async def purge_expired(now: float) -> None:
    """Delete guest numbers whose time is up (with their alerts), old resume points, and the
    caller keys of calls that never closed."""
    def q(conn):
        with tx(conn):
            for r in conn.execute("SELECT user_id FROM verified_phones WHERE expires_at <= ?", (now,)).fetchall():
                _forget_phone(conn, r["user_id"])
            conn.execute("DELETE FROM resume_points WHERE expires_at <= ?", (now,))
            conn.execute("DELETE FROM user_events WHERE expires_at <= ?", (time.time(),))
            conn.execute("UPDATE calls SET caller_key=NULL WHERE caller_key IS NOT NULL AND created_at < ?", (now - 3600,))
    await run(q)


async def purge_old(now: float, days: int) -> None:
    """Records nobody needs any more: calls and their timelines, answered proposals, used counters,
    expired opt-outs, finished call jobs, and guests with everything they saved. The owner's own
    data and guests whose phone is still verified are kept."""
    old = now - days * 86_400
    guests = ("SELECT id FROM users WHERE kind='guest' AND created_at < ? "
              "AND id NOT IN (SELECT user_id FROM verified_phones)")

    def q(conn):
        with tx(conn):
            conn.execute("DELETE FROM call_events WHERE call_sid IN (SELECT call_sid FROM calls WHERE created_at < ?)", (old,))
            conn.execute("DELETE FROM calls WHERE created_at < ?", (old,))
            conn.execute("UPDATE calls SET live_symbols=NULL WHERE created_at < ? AND live_symbols IS NOT NULL", (now - 3600,))
            conn.execute("DELETE FROM operations WHERE created_at < ?", (old,))
            conn.execute("DELETE FROM missed_alerts WHERE created_at < ?", (old,))
            conn.execute("DELETE FROM opt_outs WHERE created_at < ?", (now - 30 * 86_400,))
            conn.execute("DELETE FROM rate_events WHERE created_at < ?", (now - 2 * 86_400,))   # limits look back one day
            # The newest job stays, so rowids keep growing (finish_alert_call orders jobs by them).
            conn.execute("DELETE FROM outbound_jobs WHERE created_at < ? AND state != 'queued' "
                         "AND rowid < (SELECT MAX(rowid) FROM outbound_jobs)", (old,))
            for table in ("alerts", "holdings", "watchlist", "user_events", "operations", "missed_alerts",
                          "owner_prefs", "scheduled_briefings", "callbacks", "safe_words", "person_prefs"):
                conn.execute(f"DELETE FROM {table} WHERE user_id IN ({guests})", (old,))
            conn.execute(f"DELETE FROM users WHERE id IN ({guests})", (old,))
    await run(q)


# ---------- "call me back later" ----------

async def schedule_callback(user_id: int, alerts: list[dict], due_at: float, guest: bool) -> None:
    """One waiting call back per person: asking again moves it."""
    def q(conn):
        with tx(conn):
            conn.execute("INSERT OR REPLACE INTO callbacks (user_id, alerts, due_at, guest, created_at) "
                         "VALUES (?, ?, ?, ?, ?)", (user_id, json.dumps(alerts), due_at, int(guest), time.time()))
            # A judge's own simulated move has to last until the second call.
            conn.execute("UPDATE user_events SET expires_at=MAX(expires_at, ?) WHERE user_id=?", (due_at + 900, user_id))
    await run(q)


async def callbacks_due(now: float) -> list[dict]:
    def q(conn):
        return [{**dict(r), "alerts": json.loads(r["alerts"])} for r in conn.execute(
            "SELECT user_id, alerts, due_at, guest FROM callbacks WHERE due_at <= ? ORDER BY due_at", (now,))]
    return await run(q)


async def take_callback(user_id: int, due_at: float) -> bool:
    """Claimed before dialing, so it rings once even if two passes overlap."""
    def q(conn):
        with tx(conn):
            return conn.execute("DELETE FROM callbacks WHERE user_id=? AND due_at=?", (user_id, due_at)).rowcount == 1
    return await run(q)


async def is_judge(user_id: int) -> bool:
    """On the judges' tour right now (their simulated move is still running)."""
    return await run(lambda c: c.execute("SELECT 1 FROM user_events WHERE user_id=?", (user_id,)).fetchone() is not None)


# ---------- the judges' tour ----------

async def arm_judge_demo(user_id: int, symbol: str, change_pct: float, threshold_pct: float, expires_at: float) -> None:
    """A move only this caller sees, and an armed alert of theirs that it fires."""
    def q(conn):
        now = time.time()
        with tx(conn):
            conn.execute("INSERT OR REPLACE INTO user_events (user_id, symbol, change_pct, expires_at, ring_once) "
                         "VALUES (?, ?, ?, ?, 1)", (user_id, symbol, change_pct, expires_at))
            direction = "down" if change_pct < 0 else "up"
            r = conn.execute(f"SELECT id FROM alerts WHERE user_id=? AND symbol=? AND kind='pct' AND status IN {ACTIVE} "
                             "AND threshold_pct <= ? AND direction IN (?, 'either') LIMIT 1",
                             (user_id, symbol, abs(change_pct), direction)).fetchone()
            if r is None:
                conn.execute("INSERT INTO alerts (user_id, symbol, direction, kind, threshold_pct, created_at, updated_at) "
                             "VALUES (?, ?, ?, 'pct', ?, ?, ?)", (user_id, symbol, direction, threshold_pct, now, now))
            else:
                conn.execute("UPDATE alerts SET status='armed', attempts=0, next_attempt_at=NULL, paused_until=NULL, "
                             "updated_at=? WHERE id=?", (now, r["id"]))
    await run(q)


async def show_judge_market(user_id: int, symbol: str, change_pct: float, expires_at: float) -> None:
    """The same move, for a tour that ends on the line: no alert is saved and nothing will ring."""
    def q(conn):
        with tx(conn):
            conn.execute("INSERT OR REPLACE INTO user_events (user_id, symbol, change_pct, expires_at, ring_once) "
                         "VALUES (?, ?, ?, ?, 0)", (user_id, symbol, change_pct, expires_at))
    await run(q)


async def judge_calls_due() -> dict[int, str]:
    """user_id -> stock, for tours whose call hasn't rung yet."""
    def q(conn):
        return {r["user_id"]: r["symbol"] for r in conn.execute(
            "SELECT user_id, symbol FROM user_events WHERE ring_once=1 AND expires_at > ?", (time.time(),))}
    return await run(q)


async def judge_call_rang(user_id: int) -> None:
    def q(conn):
        with tx(conn):
            conn.execute("UPDATE user_events SET ring_once=0 WHERE user_id=?", (user_id,))
    await run(q)
