-- A simulated market move that only one caller sees (the judges' tour), so it doesn't disturb
-- other callers. ring_once: the caller asked for this call just now, so it may ring once in
-- their quiet hours.
CREATE TABLE user_events (
    user_id    INTEGER NOT NULL REFERENCES users(id),
    symbol     TEXT NOT NULL,
    change_pct REAL NOT NULL,
    expires_at REAL NOT NULL,
    ring_once  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, symbol)
);
