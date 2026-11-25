-- Two small tables that let the website (a separate container) and the bot (which owns the Telegram connection and the
-- scheduled jobs) work together. Only ADDS tables.
--
-- app_settings : named settings that must survive restarts and be shared: which AI model is used, and the bot's own
--                "heartbeat" (so the website can show whether the bot is alive). Replaces writing the model into .env,
--                which did not survive a rebuild on the server.
-- bot_tasks    : a mailbox from the website to the bot for things only the bot can do: approve or remove a person (the bot
--                messages them and schedules their jobs) and reschedule a person's monthly-bills job. The bot looks every
--                few seconds, does each task once, and writes down when it finished or why it failed.

CREATE TABLE app_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE bot_tasks (
    id         BIGSERIAL PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('approve', 'reject', 'reschedule_recurring')),
    payload    JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,                  -- taken by the bot (a task taken but never finished is retried after 2 minutes)
    done_at    TIMESTAMPTZ,
    error      TEXT
);
CREATE INDEX bot_tasks_open ON bot_tasks (id) WHERE done_at IS NULL;
