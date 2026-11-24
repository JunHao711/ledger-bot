"""The user's WhatsApp address book: people (a number) and groups (a group id), each with a one-word name.
`resolve` turns what the user typed in a command (a saved name OR a number) into (target, label).

Both the Telegram bot now and the website later call these functions; the rules live in the database (migration 006)
and here. A saved contact is only a shortcut: a reminder stores its own copy of the target when it is saved."""
from dataclasses import dataclass

import psycopg2.errors
from psycopg2.extras import RealDictCursor

from core import whatsapp
from core.database import get_conn

NAME_HELP = ("A name is one word (no spaces), up to 30 characters, and is not just digits. Examples: Mom, 家人群, Boss.\n"
             "名字要一个词（不能有空格），最多 30 个字，不能只是数字。")


ME = "me"         # the contact a WhatsApp reminder goes to when it names nobody ("remind ME on WhatsApp")


@dataclass(frozen=True)
class Recipient:
    target: str       # digits, or a group id ending in @g.us
    label: str        # shown to the user: "Mom (+60123456789)", "家人群 (group)", "+60123456789"
    name: str = None  # the saved contact it came from, if any


def label_for(name, kind, target) -> str:
    shown = "group" if kind == "group" else f"+{target}"
    return f"{name} ({shown})" if name else shown


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not name or len(name) > 30 or any(c.isspace() for c in name) or name.strip("0123456789+()-") == "":
        raise ValueError(NAME_HELP)
    return name


def add(telegram_id: int, name: str, target: str, kind: str = "person") -> None:
    """Save a contact. `target` is digits for a person (use whatsapp.normalize_number first), a group id for a group."""
    name = check_name(name)
    conn = get_conn()
    try:
        cur = conn.cursor()
        try:
            cur.execute("INSERT INTO contacts (telegram_id, name, kind, target) VALUES (%s, %s, %s, %s)",
                        (telegram_id, name, kind, target))
            conn.commit()
        except psycopg2.errors.UniqueViolation:
            conn.rollback()
            raise ValueError(f"You already have a contact called {name}. Delete it first with /delcontact {name}.\n"
                             f"你已经有一个叫 {name} 的联系人。") from None
        except psycopg2.errors.CheckViolation:
            conn.rollback()
            raise ValueError("That is not a valid WhatsApp number or group.\n这不是有效的 WhatsApp 号码或群。") from None
    finally:
        conn.close()


def list_for(telegram_id: int) -> list:
    """The user's contacts, people first, then groups, each by name."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT name, kind, target FROM contacts WHERE telegram_id = %s "
                    "ORDER BY kind DESC, lower(name)", (telegram_id,))      # 'person' sorts after 'group', so DESC = people first
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def find(telegram_id: int, name: str):
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT name, kind, target FROM contacts WHERE telegram_id = %s AND lower(name) = lower(%s)",
                    (telegram_id, (name or "").strip()))
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def remove(telegram_id: int, name: str) -> bool:
    """Delete a contact. Reminders that already use its number keep it (they stored their own copy)."""
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM contacts WHERE telegram_id = %s AND lower(name) = lower(%s)",
                    (telegram_id, (name or "").strip()))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def resolve(telegram_id: int, text: str, allow_number: bool = True) -> Recipient:
    """What the user typed -> who to send to. A saved name wins; otherwise it must be a phone number (unless
    allow_number is False: the natural-language path only ever accepts SAVED names, never a number the AI read out).
    Raises ValueError with a message for the user when it is neither."""
    text = (text or "").strip()
    contact = find(telegram_id, text)
    if contact:
        return Recipient(contact["target"], label_for(contact["name"], contact["kind"], contact["target"]), contact["name"])
    if not allow_number:
        raise ValueError(f"There is no contact called {text}. Save one with /addcontact <name> <number>.\n"
                         f"没有叫 {text} 的联系人。请先 /addcontact <名字> <号码>。")
    try:
        number = whatsapp.normalize_number(text)
    except ValueError:
        raise ValueError(f"There is no contact called {text}, and it is not a phone number either.\n"
                         f"Save one with /addcontact <name> <number>, or write the number.\n"
                         f"没有叫 {text} 的联系人，它也不是手机号码。请先 /addcontact <名字> <号码>，或直接写号码。") from None
    return Recipient(number, label_for(None, "person", number))
