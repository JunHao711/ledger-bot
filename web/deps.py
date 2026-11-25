"""What every page needs: who is logged in, the CSRF check for anything that changes data, and how pages are drawn.

The website is thin on purpose. It never decides rules; it calls the same core/ functions the Telegram bot calls
(core.expense_store, core.reminders.service, core.contacts, core.whatsapp), so both doors always agree."""
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

import config
from core import users, web_auth
from core.reminders import service
from core.reminders.schedule import MYT

SESSION_COOKIE = "session"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
HERE = Path(__file__).resolve().parent

templates = Jinja2Templates(directory=str(HERE / "templates"))


def _money(value) -> str:
    return f"RM {float(value or 0):,.2f}"


templates.env.filters["money"] = _money

# ── language and icons ────────────────────────────────────────────────────────────────────────────────────────────
# Every visible text is written twice, in English and Chinese: <span class="en">..</span><span class="zh">..</span>.
# Which one shows (or both) is decided in the browser by <html data-lang> (see /static/theme.js), so the server never
# needs to know the language and the page can be switched instantly.
CJK = re.compile(r"[㐀-鿿　-〿＀-￯]")


def t(en: str, zh: str) -> Markup:
    return Markup('<span class="en">{}</span><span class="zh">{}</span>').format(en, zh)


def bi(text) -> Markup:
    """Split a bilingual message (two lines, or "English. / 中文") into its two languages. Messages are shared with
    the Telegram bot, which shows both lines. A segment is Chinese when most of its characters are Chinese, so a Chinese
    name inside an English sentence stays English."""
    text = str(text or "")
    en, zh = [], []
    for part in re.split(r"\n| / ", text):
        stripped = part.strip()
        if not stripped:
            continue
        letters = [c for c in stripped if not c.isspace()]
        (zh if sum(1 for c in letters if CJK.match(c)) / len(letters) > 0.3 else en).append(stripped)
    if not zh:
        return Markup("{}").format(" ".join(en))
    if not en:
        return Markup('<span class="en">{0}</span><span class="zh">{0}</span>').format(" ".join(zh))
    return t(" ".join(en), " ".join(zh))


ICON_DIR = HERE / "static" / "icons"
_ICONS = {}
for _file in ICON_DIR.glob("*.svg"):
    _svg = re.sub(r"<!--.*?-->", "", _file.read_text(encoding="utf-8"), flags=re.S)
    _ICONS[_file.stem] = _svg[_svg.index(">", _svg.index("<svg")) + 1:_svg.rindex("</svg>")].strip()


def icon(name: str, size: str = "w-5 h-5") -> Markup:
    """A Lucide icon drawn inline (so it takes the text colour and needs no request). `size` = Tailwind classes."""
    return Markup('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
                  'stroke-linecap="round" stroke-linejoin="round" class="{} shrink-0" aria-hidden="true">{}</svg>').format(size, Markup(_ICONS[name]))


templates.env.globals.update(t=t, icon=icon, today_iso=lambda: datetime.now(MYT).date().isoformat(),
                             weekday_short=lambda iso: date.fromisoformat(str(iso)).strftime("%a"))
templates.env.filters["bi"] = bi
templates.env.globals["now_myt"] = lambda: datetime.now(MYT)


class NotLoggedIn(Exception):
    """No (valid) session: the app answers with a redirect to /login."""


@dataclass
class Who:
    telegram_id: int
    csrf: str
    name: str
    is_admin: bool
    whatsapp: bool          # may this person use the WhatsApp features (the dedicated number)?

    @property
    def initials(self) -> str:
        words = (self.name or "?").split()
        return "".join(w[0] for w in words[:2]).upper() or "?"


async def optional_who(request: Request):
    """Who is logged in, or None. Used by the error pages, so they can show the menu and say who you are."""
    session = await run_in_threadpool(web_auth.get_session, request.cookies.get(SESSION_COOKIE))
    if not session:
        return None
    info = await run_in_threadpool(users.get_user, session["telegram_id"]) or {}
    telegram_id = session["telegram_id"]
    return Who(telegram_id, session["csrf"], info.get("full_name") or "you", telegram_id == config.ADMIN_TELEGRAM_ID,
               service.whatsapp_allowed(telegram_id))


async def auth(request: Request) -> Who:
    """Dependency of every page except the login pages. Also rejects any change (POST...) that does not carry the
    session's CSRF secret, so a page on another site cannot make the browser act for the person."""
    session = await run_in_threadpool(web_auth.get_session, request.cookies.get(SESSION_COOKIE))
    if not session:
        raise NotLoggedIn
    if request.method not in SAFE_METHODS:
        sent = request.headers.get("x-csrf-token") or (await request.form()).get("csrf") or ""
        if not secrets.compare_digest(str(sent), session["csrf"]):
            raise HTTPException(403, "Your page is out of date. Reload it and try again. / 页面已过期，请刷新后再试。")
    info = await run_in_threadpool(users.get_user, session["telegram_id"]) or {}
    telegram_id = session["telegram_id"]
    return Who(telegram_id, session["csrf"], info.get("full_name") or "you", telegram_id == config.ADMIN_TELEGRAM_ID,
               service.whatsapp_allowed(telegram_id))


def admin_only(who: Who) -> Who:
    if not who.is_admin:
        raise HTTPException(403, "Admin only. / 仅限管理员。")
    return who


def whatsapp_only(who: Who) -> Who:
    if not who.whatsapp:
        raise HTTPException(403, "WhatsApp features are only available to the admin for now. / WhatsApp 功能暂时只有管理员可用。")
    return who


def render(request: Request, template: str, who: Who = None, status_code: int = 200, **context):
    """Draw a page. `active` (in context) highlights the menu item."""
    base = {"who": who, "csrf": who.csrf if who else "", "active": context.pop("active", "")}
    return templates.TemplateResponse(request, template, {**base, **context}, status_code=status_code)
