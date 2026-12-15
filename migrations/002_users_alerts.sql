-- Week 2: users, alerts and confirm-before-write operations.
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('owner', 'guest')),
    phone       TEXT UNIQUE,              -- owner only; guests have no phone stored
    guest_call  TEXT UNIQUE,              -- the call that created a guest user
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    symbol        TEXT NOT NULL,
    direction     TEXT NOT NULL CHECK (direction IN ('up', 'down', 'either')),
    threshold_pct REAL NOT NULL CHECK (threshold_pct BETWEEN 1 AND 50),
    status        TEXT NOT NULL DEFAULT 'armed' CHECK (status IN ('armed', 'deleted')),
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_user ON alerts (user_id, status);

-- A write the model proposed. It becomes real only after the caller confirms
-- in a LATER turn (checked on the server, not by the model).
CREATE TABLE IF NOT EXISTS operations (
    id            TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    call_sid      TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('create_alert', 'delete_alert')),
    payload       TEXT NOT NULL,
    state         TEXT NOT NULL DEFAULT 'proposed' CHECK (state IN ('proposed', 'committed', 'cancelled')),
    proposed_turn INTEGER NOT NULL,
    created_at    REAL NOT NULL,
    expires_at    REAL NOT NULL
);
