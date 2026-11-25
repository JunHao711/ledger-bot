"""Website login without passwords. The person proves who they are in Telegram: /weblogin makes a one-time link, the link
turns into a session (a cookie), and every page checks the session. Nothing secret is stored: only SHA-256 hashes.

    token = create_login_link(telegram_id)      # bot: put it in a link
    telegram_id = consume_login_link(token)     # website: the person pressed "Log in" (works once, a few minutes)
    cookie, csrf = create_session(telegram_id)  # website: set the cookie
    session = get_session(cookie)               # website: every request; None = not logged in
"""
import hashlib
import secrets

from core.database import db_cursor

LINK_MINUTES = 5
SESSION_DAYS = 30


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_login_link(telegram_id: int) -> str:
    """A new one-time secret for this user. Older unused links of theirs stay valid until they expire (a few minutes)."""
    token = secrets.token_urlsafe(32)
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM web_login_links WHERE expires_at < now() - interval '1 day'")          # tidy up
        cur.execute("INSERT INTO web_login_links (token_hash, telegram_id, expires_at) "
                    "VALUES (%s, %s, now() + make_interval(mins => %s))", (_hash(token), telegram_id, LINK_MINUTES))
    return token


def link_is_valid(token: str) -> bool:
    """Is this link still usable? (Does not use it up: the confirmation page asks this before showing the button.)"""
    with db_cursor() as cur:
        cur.execute("SELECT 1 FROM web_login_links l JOIN users u USING (telegram_id) "
                    "WHERE l.token_hash = %s AND l.used_at IS NULL AND l.expires_at > now() AND u.approved",
                    (_hash(token or ""),))
        return cur.fetchone() is not None


def consume_login_link(token: str):
    """Use the link up. Returns the telegram_id, or None when it is unknown, expired, used already, or the user is no
    longer approved. One atomic statement, so two clicks at the same moment cannot both succeed."""
    with db_cursor(commit=True) as cur:
        cur.execute("UPDATE web_login_links l SET used_at = now() FROM users u "
                    "WHERE l.token_hash = %s AND l.used_at IS NULL AND l.expires_at > now() "
                    "AND u.telegram_id = l.telegram_id AND u.approved RETURNING l.telegram_id", (_hash(token or ""),))
        row = cur.fetchone()
        return row[0] if row else None


def create_session(telegram_id: int):
    """-> (cookie value, csrf secret). The cookie value is shown once; only its hash is kept."""
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM web_sessions WHERE expires_at < now()")
        cur.execute("INSERT INTO web_sessions (token_hash, telegram_id, csrf, expires_at) "
                    "VALUES (%s, %s, %s, now() + make_interval(days => %s))", (_hash(token), telegram_id, csrf, SESSION_DAYS))
    return token, csrf


def get_session(token: str):
    """{"telegram_id", "csrf"} for a live session of an approved user, else None. A user who was rejected or removed
    is logged out at once (their sessions are gone or the join fails)."""
    if not token:
        return None
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT s.telegram_id, s.csrf FROM web_sessions s JOIN users u USING (telegram_id) "
                    "WHERE s.token_hash = %s AND s.expires_at > now() AND u.approved", (_hash(token),))
        row = cur.fetchone()
        if not row:
            return None
        cur.execute("UPDATE web_sessions SET last_seen_at = now() WHERE token_hash = %s "
                    "AND last_seen_at < now() - interval '1 hour'", (_hash(token),))
        return {"telegram_id": row[0], "csrf": row[1]}


def delete_session(token: str):
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM web_sessions WHERE token_hash = %s", (_hash(token or ""),))


def delete_all_sessions(telegram_id: int) -> int:
    """Log the user out everywhere. Returns how many browsers were logged out."""
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM web_sessions WHERE telegram_id = %s", (telegram_id,))
        return cur.rowcount
