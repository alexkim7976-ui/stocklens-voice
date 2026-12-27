-- For people whose phone we call: speak slowly, and when we last talked ("what did I miss?").
CREATE TABLE person_prefs (
    user_id      INTEGER PRIMARY KEY REFERENCES users(id),
    slow         INTEGER NOT NULL DEFAULT 0,
    last_call_at REAL
);
