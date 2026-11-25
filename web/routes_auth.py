"""Login and logout. There is no password: /weblogin in Telegram makes a one-time link, the link opens a page with ONE
button, and pressing it starts the session. (A page that needs a press, not just a visit, so a link preview or a
virus scanner that merely fetches the link cannot use it up.)"""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

import config
from core import web_auth
from web.deps import SESSION_COOKIE, Who, auth, render

router = APIRouter()

EXPIRED = ("This login link has expired or was already used. Send /weblogin to the bot for a new one.\n"
           "登录链接已过期或已使用，请在 Telegram 里重新发送 /weblogin。")


@router.get("/login")
def login_page(request: Request):
    if web_auth.get_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", None)


@router.get("/login/{token}")
def login_confirm(request: Request, token: str):
    if not web_auth.link_is_valid(token):
        return render(request, "login_expired.html", None, status_code=410, text=EXPIRED)
    return render(request, "login_confirm.html", None, token=token)


@router.post("/login/{token}")
def login_do(request: Request, token: str):
    telegram_id = web_auth.consume_login_link(token)
    if telegram_id is None:
        return render(request, "login_expired.html", None, status_code=410, text=EXPIRED)
    cookie, _ = web_auth.create_session(telegram_id)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(SESSION_COOKIE, cookie, max_age=web_auth.SESSION_DAYS * 86400, httponly=True,
                        secure=config.WEB_COOKIE_SECURE, samesite="lax", path="/")
    return response


@router.post("/logout-all")
def logout_everywhere(request: Request, who: Who = Depends(auth)):
    """Every browser of this person is logged out (the website's twin of /weblogout in Telegram)."""
    web_auth.delete_all_sessions(who.telegram_id)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.post("/logout")
def logout(request: Request, who: Who = Depends(auth)):
    web_auth.delete_session(request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
