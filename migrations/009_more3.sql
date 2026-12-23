-- G2/G3/G5/G10: earnings reminders, scheduled briefing calls, owner preferences, prefetch metric.

-- G10: how many early lookups each call reused (numbers only).
ALTER TABLE calls ADD COLUMN prefetch_hits INTEGER;

-- G9: a demo the owner asked for by voice may ring once in quiet hours.
ALTER TABLE market_overrides ADD COLUMN ring_once INTEGER NOT NULL DEFAULT 0;

-- G5: the owner's saved preferences. Two narrow fields on purpose; never conversation content.
CREATE TABLE IF NOT EXISTS owner_prefs (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id),
    brevity    TEXT CHECK (brevity IN ('brief', 'normal')),
    favorite   TEXT,
    updated_at REAL NOT NULL
);

-- G3: one-off briefing calls scheduled by voice ("Call me tomorrow at 8").
CREATE TABLE IF NOT EXISTS scheduled_briefings (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    fire_at    REAL NOT NULL,
    label      TEXT NOT NULL,
    state      TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'placed', 'cancelled')),
    created_at REAL NOT NULL
);

-- G2: a third alert kind: 'earnings' (no threshold, no price; fires the day before the
-- simulated earnings date, once). SQLite can't change a CHECK in place: rebuild alerts.
CREATE TABLE alerts_new (
    id                INTEGER PRIMARY KEY,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    symbol            TEXT NOT NULL,
    direction         TEXT NOT NULL CHECK (direction IN ('up', 'down', 'either')),
    kind              TEXT NOT NULL DEFAULT 'pct' CHECK (kind IN ('pct', 'price', 'earnings')),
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
    CHECK ((kind = 'pct' AND threshold_pct BETWEEN 1 AND 50 AND target_price IS NULL)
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

-- New confirm-before-write kinds (G3, G5, G9). Rebuild operations for the CHECK.
CREATE TABLE operations_new (
    id            TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    call_sid      TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('create_alert', 'delete_alert', 'watch_add', 'watch_remove',
                                                'update_alert', 'pause_alerts', 'holding_set', 'holding_remove',
                                                'set_pref', 'schedule_briefing', 'run_demo')),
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
