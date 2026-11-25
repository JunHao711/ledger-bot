"""Talking to WAHA, the WhatsApp gateway that runs next to the bot (docker-compose.prod.yml, service `waha`).

Everything here is a plain blocking function: call it with asyncio.to_thread from the bot. One WhatsApp number is
linked to one WAHA session called "default".

Session states WAHA reports: NOT_CREATED (ours: no such session yet), STOPPED, STARTING, SCAN_QR_CODE (waiting for
someone to scan), WORKING (linked and ready), FAILED.
"""
import asyncio
import json
import random
import re
import time
import urllib.error
import urllib.request
import urllib.parse

import config

SESSION = "default"
TIMEOUT = 10        # seconds; WAHA is on the same machine, so anything slower means something is wrong


class WhatsAppError(Exception):
    """WAHA could not be reached or refused the request."""


NOT_CONFIGURED_TEXT = "⚠️ WhatsApp is not set up on this server yet.\n这台服务器还没有设置 WhatsApp。"
NOT_LINKED_TEXT = ("⚠️ WhatsApp is not linked yet. Link it first (the WhatsApp page, or /linkwhatsapp in Telegram).\n"
                   "WhatsApp 还没有连接，请先连接（网站的 WhatsApp 页面，或 Telegram 的 /linkwhatsapp）。")


class NotConfigured(WhatsAppError):
    """WAHA_URL / WAHA_API_KEY are not set."""


def configured() -> bool:
    return bool(config.WAHA_URL and config.WAHA_API_KEY)


def _call(method: str, path: str, body: dict = None, accept: str = "application/json"):
    """-> (http status, raw bytes). An HTTP error status is returned, not raised; only 'cannot talk to WAHA' raises."""
    if not configured():
        raise NotConfigured("WhatsApp gateway is not configured")
    headers = {"X-Api-Key": config.WAHA_API_KEY, "Accept": accept}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(config.WAHA_URL.rstrip("/") + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:             # refused, DNS, timeout ...
        raise WhatsAppError(f"cannot reach the WhatsApp gateway: {e}") from e


def _json(raw: bytes) -> dict:
    try:
        return json.loads(raw or b"{}")
    except ValueError:
        return {}


def status() -> dict:
    """{"state": ..., "number": "60123456789" or None, "name": WhatsApp profile name or None}"""
    code, raw = _call("GET", f"/api/sessions/{SESSION}")
    if code == 404:
        return {"state": "NOT_CREATED", "number": None, "name": None}
    if code == 401:
        raise WhatsAppError("the WhatsApp gateway rejected our API key")
    if code != 200:
        raise WhatsAppError(f"unexpected answer from the gateway (HTTP {code})")
    data = _json(raw)
    me = data.get("me") or {}
    number = (me.get("id") or "").split("@")[0] or None
    return {"state": data.get("status", "UNKNOWN"), "number": number, "name": me.get("pushName")}


def ensure_started() -> dict:
    """Make sure the session exists and is running (so it shows a QR code, or is already linked). Returns status()."""
    current = status()
    if current["state"] == "NOT_CREATED":
        code, _ = _call("POST", "/api/sessions", {"name": SESSION, "start": True})
    elif current["state"] == "STOPPED":
        code, _ = _call("POST", f"/api/sessions/{SESSION}/start")
    elif current["state"] == "FAILED":          # e.g. a QR code nobody scanned in time. /start does nothing for it
        code, _ = _call("POST", f"/api/sessions/{SESSION}/restart")   # (checked against the real WAHA); /restart works
    else:
        return current
    if code not in (200, 201):
        raise WhatsAppError(f"could not start the WhatsApp session (HTTP {code})")
    return status()


def logout() -> dict:
    """Unlink the current number (WAHA forgets the login and restarts the session, which then shows a QR code for the next
    number). Returns status(). Reminders that are still waiting fail until a number is linked again."""
    code, _ = _call("POST", f"/api/sessions/{SESSION}/logout")
    if code not in (200, 201, 404):                   # 404 = there was no session to log out
        raise WhatsAppError(f"could not disconnect (HTTP {code})")
    return status()


def qr_png() -> bytes:
    """The current QR code as a PNG. It changes every few seconds, and only exists while the state is SCAN_QR_CODE."""
    code, raw = _call("GET", f"/api/{SESSION}/auth/qr", accept="image/png")
    if code != 200 or not raw.startswith(b"\x89PNG"):
        raise WhatsAppError(f"no QR code available right now (HTTP {code})")
    return raw


NUMBER_HELP = ("⚠️ I couldn't read that number. Use digits with the country code, e.g. 60123456789 or +60 12-345 6789 "
               "(a leading 0 means Malaysia).\n号码格式不对。请写国家区号开头的数字，例如 60123456789；0 开头视为马来西亚。")


def normalize_number(text, default_country: str = "60") -> str:
    """'+60 12-345 6789' / '012-345 6789' / '60123456789' -> '60123456789'. Raises ValueError with a helpful message."""
    digits = re.sub(r"[\s\-().]", "", str(text or ""))
    if not re.fullmatch(r"\+?\d+", digits):
        raise ValueError(NUMBER_HELP)
    if digits.startswith("+"):
        digits = digits[1:]
    elif digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):                      # a local number: 0123456789 -> 60123456789
        digits = default_country + digits[1:]
    if not 8 <= len(digits) <= 15:
        raise ValueError(NUMBER_HELP)
    return digits


def check_number(number: str) -> bool:
    """Is this number registered on WhatsApp? (Sending to a number that is not would only fail later.)"""
    query = urllib.parse.urlencode({"phone": number, "session": SESSION})
    code, raw = _call("GET", f"/api/contacts/check-exists?{query}")
    if code == 422:
        raise WhatsAppError("WhatsApp is not connected right now. Run /linkwhatsapp first.")
    if code != 200:
        raise WhatsAppError(f"could not check the number (HTTP {code})")
    return bool(_json(raw).get("numberExists"))


def list_groups() -> list:
    """The WhatsApp groups the linked number is in: [{"id": "1203...@g.us", "name": ..., "members": N}], by name.
    (WAHA lists exactly the groups the linked number has joined, so a group must add the dedicated number first.)"""
    code, raw = _call("GET", f"/api/{SESSION}/groups")
    if code == 422:
        raise WhatsAppError("WhatsApp is not connected right now. Run /linkwhatsapp first.")
    if code != 200:
        raise WhatsAppError(f"could not list the groups (HTTP {code})")
    try:
        data = json.loads(raw or b"[]")
    except ValueError:
        raise WhatsAppError("the gateway sent a group list we could not read") from None
    items = data.values() if isinstance(data, dict) else data        # a list; some WAHA versions key it by group id
    groups = []
    for g in items:
        gid = g.get("id")
        gid = gid.get("_serialized") if isinstance(gid, dict) else gid
        if isinstance(gid, str) and gid.endswith("@g.us"):
            groups.append({"id": gid, "name": (g.get("subject") or g.get("name") or "(no name)").strip(),
                           "members": len(g.get("participants") or [])})
    return sorted(groups, key=lambda g: g["name"].lower())


def _typing_pause(text: str) -> float:
    """How long a person would take to type this (1 to 4 s) plus a little randomness: we never answer instantly."""
    return min(1.0 + len(text) / 40, 4.0) + random.uniform(0.0, 1.0)


def chat_id_for(recipient: str) -> str:
    """A group id (1203...@g.us) is already a chat id; a phone number (digits) becomes 60123456789@c.us."""
    return recipient if recipient.endswith("@g.us") else f"{recipient}@c.us"


def send_text(recipient: str, text: str):
    """Send a WhatsApp text to a phone number (digits only) or a group id. Shows 'typing...' first, as WAHA recommends
    against bans; that part is best effort: if it fails the message is still sent."""
    chat_id = chat_id_for(recipient)
    try:
        _call("POST", "/api/startTyping", {"session": SESSION, "chatId": chat_id})
        time.sleep(_typing_pause(text))
        _call("POST", "/api/stopTyping", {"session": SESSION, "chatId": chat_id})
    except WhatsAppError:
        pass
    code, raw = _call("POST", "/api/sendText", {"session": SESSION, "chatId": chat_id, "text": text})
    if code in (200, 201):
        return
    if code == 422:
        raise WhatsAppError("WhatsApp is not connected (the session is not linked or not running). Run /linkwhatsapp.")
    raise WhatsAppError(f"WhatsApp refused the message (HTTP {code}): {raw[:120].decode('utf-8', 'replace')}")


MIN_GAP = 5.0               # seconds between two WhatsApp sends: a person does not send messages back to back
_last_send = 0.0


async def send_throttled(number: str, text: str):
    """What the reminder engine calls to deliver on WhatsApp: keeps a minimum gap between sends, then send_text.
    `number` is a phone number or a group id (the engine calls every sender with (recipient, text))."""
    global _last_send
    if not number:
        raise WhatsAppError("this reminder has no recipient")
    wait = MIN_GAP - (time.monotonic() - _last_send)
    if wait > 0:
        await asyncio.sleep(wait)
    try:
        await asyncio.to_thread(send_text, number, text)
    finally:
        _last_send = time.monotonic()
