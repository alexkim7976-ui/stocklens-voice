-- Two random words that prove an alert call is really ours. Kept readable because the server has to say
-- them; they open nothing. Deleted with the phone they belong to.
CREATE TABLE safe_words (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id),
    words      TEXT NOT NULL,
    created_at REAL NOT NULL
);
