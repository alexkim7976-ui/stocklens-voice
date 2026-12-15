-- Week 3: alert calls.
-- Which kind of outbound call a job is, and what it is about (JSON, e.g. the alerts that fired).
ALTER TABLE outbound_jobs ADD COLUMN mode TEXT NOT NULL DEFAULT 'outbound_test';
ALTER TABLE outbound_jobs ADD COLUMN context TEXT;

-- Retry bookkeeping for unanswered alert calls.
ALTER TABLE alerts ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE alerts ADD COLUMN next_attempt_at REAL;
ALTER TABLE alerts ADD COLUMN last_result TEXT;

-- Demo "market events" set by the admin (e.g. NVDA -6.2% for 30 minutes). The simulated
-- market never moves more than 2.5% a day on its own, so this is how an alert fires in a demo.
-- Everyone sees the same override, in tools and in the watcher, so a call and its follow-up agree.
CREATE TABLE IF NOT EXISTS market_overrides (
    symbol      TEXT PRIMARY KEY,
    change_pct  REAL NOT NULL CHECK (change_pct BETWEEN -30 AND 30),
    expires_at  REAL NOT NULL,
    created_at  REAL NOT NULL
);
