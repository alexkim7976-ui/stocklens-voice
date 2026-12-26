-- Did the phone network vouch for this call's caller ID (STIR/SHAKEN level A)? Without that, a
-- number proves nothing, so nothing said earlier is repeated to it.
ALTER TABLE calls ADD COLUMN attested INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_calls_created ON calls (created_at);
