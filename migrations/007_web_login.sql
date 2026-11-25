-- Website login. Only ADDS tables.
--
-- web_login_links : the one-time link the bot sends for /weblogin. Valid a few minutes, usable once. Only the SHA-256
--                   hash of the secret is stored, so a copy of the database cannot be used to log in.
-- web_sessions    : who is logged in on which browser. The cookie holds a random secret; only its hash is stored here.
--                   Deleting a row logs that browser out; deleting a user logs them out everywhere (ON DELETE CASCADE).
--                   `csrf` is the secret the website's forms must send back, so another site cannot make the browser act.

CREATE TABLE web_login_links (
    token_hash  TEXT PRIMARY KEY,
    telegram_id BIGINT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,
    used_at     TIMESTAMPTZ
);

CREATE TABLE web_sessions (
    token_hash   TEXT PRIMARY KEY,
    telegram_id  BIGINT NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    csrf         TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL
);
CREATE INDEX web_sessions_user ON web_sessions (telegram_id);
