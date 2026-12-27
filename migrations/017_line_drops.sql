-- The stocks of a call that is still going on, so the call can go on after a server restart. Emptied when it ends.
ALTER TABLE calls ADD COLUMN live_symbols TEXT;
