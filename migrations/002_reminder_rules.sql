-- The unified reminder model. This migration only ADDS tables; the old `reminders` / `weekly_reminders` tables
-- keep working until the new engine takes over (see 003, and a later cleanup migration).
--
-- reminder_rules : one row per reminder (one-off, weekly or lunar). Times are Malaysia time.
-- deliveries     : one row per message the engine has to send (or has sent), so nothing is sent twice
--                  and nothing is lost when a send fails.

CREATE TABLE reminder_rules (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    telegram_id   BIGINT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('once', 'weekly', 'lunar')),
    message       TEXT NOT NULL,
    channel       TEXT NOT NULL DEFAULT 'telegram' CHECK (channel IN ('telegram', 'whatsapp')),
    time_of_day   TIME NOT NULL,                       -- local (Malaysia) time of day
    once_date     DATE,                                -- kind = once: the day the reminder is about
    weekdays      SMALLINT[],                          -- kind = weekly: 0=Mon .. 6=Sun
    lunar_days    SMALLINT[],                          -- kind = lunar: lunar day numbers, e.g. {1,15}
    lead_days     SMALLINT[] NOT NULL DEFAULT '{0}',   -- days BEFORE the event to remind; 0 = the day itself
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    next_fire_at  TIMESTAMPTZ,                         -- NULL = not scheduled yet (the engine fills it in)
    last_fired_at TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ,                         -- a one-off reminder that has no more fire times
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (kind <> 'once'   OR once_date IS NOT NULL),
    CHECK (kind <> 'weekly' OR (cardinality(weekdays) > 0 AND 0 <= ALL (weekdays) AND 6 >= ALL (weekdays))),
    CHECK (kind <> 'lunar'  OR (cardinality(lunar_days) > 0 AND 1 <= ALL (lunar_days) AND 30 >= ALL (lunar_days))),
    CHECK (cardinality(lead_days) > 0 AND 0 <= ALL (lead_days))
);

CREATE INDEX reminder_rules_due ON reminder_rules (next_fire_at) WHERE enabled AND next_fire_at IS NOT NULL;
CREATE INDEX reminder_rules_owner ON reminder_rules (telegram_id, created_at);

CREATE TABLE deliveries (
    id              BIGSERIAL PRIMARY KEY,
    rule_id         UUID NOT NULL REFERENCES reminder_rules(id) ON DELETE CASCADE,
    fire_at         TIMESTAMPTZ NOT NULL,              -- the moment this message was scheduled for
    channel         TEXT NOT NULL,
    recipient       TEXT NOT NULL,                     -- Telegram chat id (later also a WhatsApp number / group id)
    message         TEXT NOT NULL,                     -- the exact text that is sent
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed', 'skipped')),
    attempts        INT NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at         TIMESTAMPTZ,
    UNIQUE (rule_id, fire_at)                          -- the same reminder can never be queued twice for the same moment
);

CREATE INDEX deliveries_pending ON deliveries (next_attempt_at) WHERE status = 'pending';
