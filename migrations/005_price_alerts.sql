-- Price-level alerts ("call me when Nvidia reaches 150 dollars") next to percent-move alerts.
--   kind='pct'   : threshold_pct is set (1-50), target_price is NULL. Re-armed each day.
--   kind='price' : target_price is set (> 0), threshold_pct is NULL, direction up or down.
--                  Fires once, then stays 'triggered' until deleted or reset for a demo.
-- SQLite can't change a CHECK constraint in place, so the table is rebuilt and the rows copied.
CREATE TABLE alerts_new (
    id                INTEGER PRIMARY KEY,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    symbol            TEXT NOT NULL,
    direction         TEXT NOT NULL CHECK (direction IN ('up', 'down', 'either')),
    kind              TEXT NOT NULL DEFAULT 'pct' CHECK (kind IN ('pct', 'price')),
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
    CHECK ((kind = 'pct' AND threshold_pct BETWEEN 1 AND 50 AND target_price IS NULL)
        OR (kind = 'price' AND target_price > 0 AND threshold_pct IS NULL AND direction IN ('up', 'down')))
);
INSERT INTO alerts_new (id, user_id, symbol, direction, kind, threshold_pct, target_price, status, trigger_count,
                        last_triggered_at, last_checked_at, attempts, next_attempt_at, last_result, created_at, updated_at)
    SELECT id, user_id, symbol, direction, 'pct', threshold_pct, NULL, status, trigger_count,
           last_triggered_at, last_checked_at, attempts, next_attempt_at, last_result, created_at, updated_at
    FROM alerts;
DROP TABLE alerts;
ALTER TABLE alerts_new RENAME TO alerts;
CREATE INDEX IF NOT EXISTS idx_alerts_user ON alerts (user_id, status);
CREATE INDEX IF NOT EXISTS idx_alerts_status ON alerts (status, symbol);
