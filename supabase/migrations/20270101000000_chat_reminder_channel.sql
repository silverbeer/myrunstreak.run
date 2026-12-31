-- =====================================================
-- Two chat apps per user, reminders in one (SB-2339)
-- =====================================================

-- Slack identifies a person (U...) and the conversation with them (D...)
-- separately, and only the second can be edited in. Telegram uses one id for both.
ALTER TABLE chat_links ADD COLUMN address TEXT;
UPDATE chat_links SET address = external_id;
ALTER TABLE chat_links ALTER COLUMN address SET NOT NULL;
COMMENT ON COLUMN chat_links.address IS 'Where messages to this account are sent';

ALTER TABLE chat_links ADD COLUMN reminders BOOLEAN NOT NULL DEFAULT FALSE;
COMMENT ON COLUMN chat_links.reminders IS
    'TRUE when the user chose this app for scheduled messages. With no choice, Telegram gets them, then Slack';

-- Nothing scheduled may arrive twice.
CREATE UNIQUE INDEX one_reminder_channel_per_user ON chat_links (user_id) WHERE reminders;
