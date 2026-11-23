-- Expenses move from Google Sheets into Postgres. One row per user per day, exactly like one row of the old sheet.
-- This migration only ADDS a table. Total and Status are NOT stored: they are always calculated from the four
-- amounts (total = their sum, status = thresholds in config.py), so they can never disagree with the data.

CREATE TABLE expenses (
    -- RESTRICT, not CASCADE: rejecting/deleting a user must never silently delete their money history.
    telegram_id BIGINT        NOT NULL REFERENCES users(telegram_id) ON DELETE RESTRICT,
    day         DATE          NOT NULL,
    breakfast   NUMERIC(10,2) NOT NULL DEFAULT 0 CHECK (breakfast >= 0),
    lunch       NUMERIC(10,2) NOT NULL DEFAULT 0 CHECK (lunch >= 0),
    dinner      NUMERIC(10,2) NOT NULL DEFAULT 0 CHECK (dinner >= 0),
    other       NUMERIC(10,2) NOT NULL DEFAULT 0 CHECK (other >= 0),
    remarks     TEXT          NOT NULL DEFAULT '',     -- free text; convention "Name(amount)" or "Lunch:Name(amount)"
    updated_at  TIMESTAMPTZ   NOT NULL DEFAULT now(),
    PRIMARY KEY (telegram_id, day)
);
