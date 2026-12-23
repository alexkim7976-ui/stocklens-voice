-- Relative alerts, resuming a dropped call, and verified phones for guests.

-- A caller's keyed hash (app/privacy.py), kept only while the call is live, and the stocks a
-- resumed call starts with.
ALTER TABLE calls ADD COLUMN caller_key TEXT;
ALTER TABLE calls ADD COLUMN resume_symbols TEXT;

CREATE TABLE resume_points (
    caller_key TEXT PRIMARY KEY,
    symbols    TEXT NOT NULL,
    expires_at REAL NOT NULL
);

-- Phones whose owner typed a Twilio Verify code. The only guest numbers ever stored, deleted
-- when they expire or when the person opts out.
CREATE TABLE verified_phones (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id),
    phone       TEXT NOT NULL UNIQUE,
    verified_at REAL NOT NULL,
    expires_at  REAL NOT NULL
);

-- "Stop calling me": a keyed hash, so we can honor it without keeping the number.
CREATE TABLE opt_outs (
    phone_key  TEXT PRIMARY KEY,
    created_at REAL NOT NULL
);

-- 'relative': the move against the S and P 500. SQLite can't change a CHECK in place: rebuild.
CREATE TABLE alerts_new (
    id                INTEGER PRIMARY KEY,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    symbol            TEXT NOT NULL,
    direction         TEXT NOT NULL CHECK (direction IN ('up', 'down', 'either')),
    kind              TEXT NOT NULL DEFAULT 'pct' CHECK (kind IN ('pct', 'price', 'earnings', 'relative')),
    threshold_pct     REAL,
    target_price      REAL,
    status            TEXT NOT NULL DEFAULT 'armed'
                      CHECK (status IN ('armed', 'calling', 'triggered', 'disabled', 'deleted')),
    trigger_count     INTEGER NOT NULL DEFAULT 0,
    last_triggered_at REAL,
    last_checked_at   REAL,
    attempts          INTEGER NOT NULL DEFAULT 0,
    next_attempt_at   REAL,
    last_result       TEXT,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL,
    paused_until      REAL,
    CHECK ((kind IN ('pct', 'relative') AND threshold_pct BETWEEN 1 AND 50 AND target_price IS NULL)
        OR (kind = 'price' AND target_price > 0 AND threshold_pct IS NULL AND direction IN ('up', 'down'))
        OR (kind = 'earnings' AND threshold_pct IS NULL AND target_price IS NULL))
);
INSERT INTO alerts_new (id, user_id, symbol, direction, kind, threshold_pct, target_price, status, trigger_count,
                        last_triggered_at, last_checked_at, attempts, next_attempt_at, last_result, created_at,
                        updated_at, paused_until)
    SELECT id, user_id, symbol, direction, kind, threshold_pct, target_price, status, trigger_count,
           last_triggered_at, last_checked_at, attempts, next_attempt_at, last_result, created_at,
           updated_at, paused_until
    FROM alerts;
DROP TABLE alerts;
ALTER TABLE alerts_new RENAME TO alerts;
CREATE INDEX IF NOT EXISTS idx_alerts_user ON alerts (user_id, status);
CREATE INDEX IF NOT EXISTS idx_alerts_status ON alerts (status, symbol);

CREATE TABLE operations_new (
    id            TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    call_sid      TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('create_alert', 'delete_alert', 'watch_add', 'watch_remove',
                                                'update_alert', 'pause_alerts', 'holding_set', 'holding_remove',
                                                'set_pref', 'schedule_briefing', 'run_demo', 'verify_phone')),
    payload       TEXT NOT NULL,
    state         TEXT NOT NULL DEFAULT 'proposed' CHECK (state IN ('proposed', 'committed', 'cancelled')),
    proposed_turn INTEGER NOT NULL,
    created_at    REAL NOT NULL,
    expires_at    REAL NOT NULL
);
INSERT INTO operations_new SELECT id, user_id, call_sid, kind, payload, state, proposed_turn, created_at, expires_at
    FROM operations;
DROP TABLE operations;
ALTER TABLE operations_new RENAME TO operations;
