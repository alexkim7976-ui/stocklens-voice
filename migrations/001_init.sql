-- Week 1 schema: calls, outbound jobs, rate limit events.
CREATE TABLE IF NOT EXISTS calls (
    call_sid        TEXT PRIMARY KEY,
    direction       TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    mode            TEXT NOT NULL,
    job_token       TEXT,
    created_at      REAL NOT NULL,
    ended_at        REAL,
    turns           INTEGER NOT NULL DEFAULT 0,
    interrupts      INTEGER NOT NULL DEFAULT 0,
    p50_first_token_ms REAL,
    p95_first_token_ms REAL,
    end_reason      TEXT
);

CREATE TABLE IF NOT EXISTS outbound_jobs (
    token       TEXT PRIMARY KEY,
    to_number   TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN ('queued', 'answered', 'machine', 'failed', 'completed')),
    call_sid    TEXT UNIQUE,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS rate_events (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rate_key_time ON rate_events (key, created_at);
