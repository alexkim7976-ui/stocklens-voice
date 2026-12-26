-- Calls we place start talking at once, while Twilio decides "person or voicemail?". screening:
-- 0 = nothing to wait for, 1 = the private part is still waiting, 2 = it was said (or refused).
ALTER TABLE calls ADD COLUMN screening INTEGER NOT NULL DEFAULT 0;
ALTER TABLE calls ADD COLUMN answered_by TEXT;
