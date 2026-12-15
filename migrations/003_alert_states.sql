-- Week 3 prep: states an alert moves through once a worker watches prices and calls.
--   armed     -> waiting for its condition
--   calling   -> condition met, outbound call in progress (claimed by one worker)
--   triggered -> call placed today; re-armed by the worker on a later trading day
--   disabled  -> stopped by the system (for example repeated failed calls)
--   deleted   -> removed by the user
-- SQLite can't change a CHECK constraint in place, so the table is rebuilt and the rows copied.
CREATE TABLE alerts_new (
    id                INTEGER PRIMARY KEY,
    user_id           INTEGER NOT NULL REFERENCES users(id),
    symbol            TEXT NOT NULL,
    direction         TEXT NOT NULL CHECK (direction IN ('up', 'down', 'either')),
    threshold_pct     REAL NOT NULL CHECK (threshold_pct BETWEEN 1 AND 50),
    status            TEXT NOT NULL DEFAULT 'armed'
                      CHECK (status IN ('armed', 'calling', 'triggered', 'disabled', 'deleted')),
    trigger_count     INTEGER NOT NULL DEFAULT 0,
    last_triggered_at REAL,
    last_checked_at   REAL,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL
);
INSERT INTO alerts_new (id, user_id, symbol, direction, threshold_pct, status, created_at, updated_at)
    SELECT id, user_id, symbol, direction, threshold_pct, status, created_at, updated_at FROM alerts;
DROP TABLE alerts;
ALTER TABLE alerts_new RENAME TO alerts;
CREATE INDEX IF NOT EXISTS idx_alerts_user ON alerts (user_id, status);
CREATE INDEX IF NOT EXISTS idx_alerts_status ON alerts (status, symbol);
