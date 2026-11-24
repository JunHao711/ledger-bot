-- Who a WhatsApp reminder is sent to. Only ADDS things; no existing row changes meaning.
--
-- contacts : a person (number) or a WhatsApp group (id like 120363...@g.us) the user has given a short name.
-- reminder_rules.recipient       : where the reminder goes (digits, or a group id). A SNAPSHOT taken when the user
--                                  pressed Save, so editing or deleting a contact later never redirects a reminder
--                                  that was already confirmed. NULL for Telegram reminders (they go to the user).
-- reminder_rules.recipient_label : what to show in previews and lists, e.g. "Mom (+60123456789)".
-- The old users.whatsapp_number column stays (unused) until a later cleanup migration.

CREATE TABLE contacts (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    telegram_id BIGINT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    name        TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 30
                                     AND name !~ '\s'                 -- one word, so "/remindwa Mom 2026-12-01 ..." is unambiguous
                                     AND name !~ '^[0-9+()-]+$'),     -- never looks like a number: a name is never mistaken for one
    kind        TEXT NOT NULL CHECK (kind IN ('person', 'group')),
    target      TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((kind = 'person' AND target ~ '^[0-9]{8,15}$')
        OR (kind = 'group'  AND target ~ '^[0-9]+(-[0-9]+)?@g\.us$'))
);
CREATE UNIQUE INDEX contacts_name_per_user ON contacts (telegram_id, lower(name));   -- "mom" and "Mom" are the same contact

ALTER TABLE reminder_rules
    ADD COLUMN recipient       TEXT CHECK (recipient ~ '^[0-9]{8,15}$' OR recipient ~ '^[0-9]+(-[0-9]+)?@g\.us$'),
    ADD COLUMN recipient_label TEXT;

-- Reminders made before this migration were sent to the user's own number: keep that.
UPDATE reminder_rules r
   SET recipient = u.whatsapp_number, recipient_label = '+' || u.whatsapp_number
  FROM users u
 WHERE r.telegram_id = u.telegram_id AND r.channel = 'whatsapp' AND u.whatsapp_number IS NOT NULL;

-- A WhatsApp reminder must say who gets it. NOT VALID = enforced for every NEW row, old rows are not re-checked
-- (a finished test reminder from before this migration must not make the migration fail).
ALTER TABLE reminder_rules
    ADD CONSTRAINT whatsapp_needs_recipient CHECK (channel <> 'whatsapp' OR recipient IS NOT NULL) NOT VALID;
