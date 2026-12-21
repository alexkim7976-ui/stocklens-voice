-- Watchlist: the stocks a user follows (the morning briefing reads the owner's first).
CREATE TABLE IF NOT EXISTS watchlist (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    symbol      TEXT NOT NULL,
    created_at  REAL NOT NULL,
    UNIQUE (user_id, symbol)
);

-- Watchlist changes go through the same confirm-before-write operations as alerts, so the
-- operations kind list grows. SQLite can't change a CHECK constraint in place: rebuild.
CREATE TABLE operations_new (
    id            TEXT PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    call_sid      TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('create_alert', 'delete_alert', 'watch_add', 'watch_remove')),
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
