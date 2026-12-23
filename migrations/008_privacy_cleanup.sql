-- F11: per-caller rate-limit keys are now keyed hashes (app/privacy.py). Older rows hold the
-- caller's real number in the key: wipe them. Today's per-caller counts restart once, which
-- only loosens a demo limit for one day; the global and PIN limits keep their rows.
DELETE FROM rate_events WHERE key LIKE 'inbound:caller:+%';
