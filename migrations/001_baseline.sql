-- Baseline: the five tables that existed before the migration runner.
-- Every statement is IF NOT EXISTS, so a database that already has them (e.g. production) just records this
-- version as applied and nothing changes.

CREATE TABLE IF NOT EXISTS users (
    telegram_id BIGINT PRIMARY KEY,
    username TEXT,
    full_name TEXT,
    approved BOOLEAN NOT NULL DEFAULT FALSE,
    sheet_id TEXT
);

CREATE TABLE IF NOT EXISTS recurring_items (
    id SERIAL PRIMARY KEY,
    telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    amount NUMERIC(10,2) NOT NULL,
    day INT NOT NULL,
    UNIQUE (telegram_id, name)
);

CREATE TABLE IF NOT EXISTS recurring_log_time (
    telegram_id BIGINT PRIMARY KEY REFERENCES users(telegram_id) ON DELETE CASCADE,
    log_time TEXT NOT NULL DEFAULT '00:00'
);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    date DATE NOT NULL,
    notified_3days BOOLEAN NOT NULL DEFAULT FALSE,
    notified_1day BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS weekly_reminders (
    id TEXT PRIMARY KEY,
    seq BIGSERIAL,
    telegram_id BIGINT REFERENCES users(telegram_id) ON DELETE CASCADE,
    message TEXT NOT NULL,
    weekdays SMALLINT[] NOT NULL,
    hour_utc SMALLINT NOT NULL,
    minute_utc SMALLINT NOT NULL
);
