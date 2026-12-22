-- 007: alert edits, alert pauses, missed alerts, call timelines and demo holdings.

-- A pause on one alert, or on every outbound call to a user (alerts and the briefing).
ALTER TABLE alerts ADD COLUMN paused_until REAL;
ALTER TABLE users ADD COLUMN calls_paused_until REAL;

-- An alert call nobody answered (no answer, busy, voicemail). Read to the owner after the PIN.
CREATE TABLE IF NOT EXISTS missed_alerts (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    alert_id    INTEGER NOT NULL,
    job_token   TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    detail      TEXT NOT NULL,
    created_at  REAL NOT NULL,
    heard_at    REAL,
    UNIQUE (job_token, alert_id)
);

-- What happened in a call and when, as numbers and labels only. Never the caller's words.
CREATE TABLE IF NOT EXISTS call_events (
    id        INTEGER PRIMARY KEY,
    call_sid  TEXT NOT NULL,
    t_ms      INTEGER NOT NULL,
    kind      TEXT NOT NULL,
    detail    TEXT
);
CREATE INDEX IF NOT EXISTS call_events_sid ON call_events (call_sid, id);

-- Demo holdings ("I have 10 shares of Nvidia"), for today's simulated profit and loss.
CREATE TABLE IF NOT EXISTS holdings (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    symbol      TEXT NOT NULL,
    shares      REAL NOT NULL CHECK (shares > 0),
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    UNIQUE (user_id, symbol)
);

-- New confirm-before-write kinds. SQLite can't change a CHECK constraint in place: rebuild.
CREATE TABLE operations_new (
    id            TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    call_sid      TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('create_alert', 'delete_alert', 'watch_add', 'watch_remove',
                                                'update_alert', 'pause_alerts', 'holding_set', 'holding_remove')),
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
