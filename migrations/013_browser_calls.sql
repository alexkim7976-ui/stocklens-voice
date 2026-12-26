-- A call placed from the browser page. The page's fields reach us inside a request Twilio signs, so
-- none of them may say which phone is calling: such a call never has a phone number.
ALTER TABLE calls ADD COLUMN from_browser INTEGER NOT NULL DEFAULT 0;
