-- "Call me back in 10 minutes", asked on a call we placed: one more call about the same alerts, to the
-- same person. No phone number here: the owner's comes from the settings, a guest's from verified_phones.
CREATE TABLE callbacks (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id),
    alerts     TEXT NOT NULL,
    due_at     REAL NOT NULL,
    guest      INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
