"""The website: python -m uvicorn web.app:app. One FastAPI app; every page is a small function in web/routes_*.py.

Pages are drawn on the server (Jinja2) and updated in place with HTMX, so there is no JavaScript build step. All
scripts and styles come from /static (nothing from other sites), which lets the Content-Security-Policy below forbid
everything else."""
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

import config
from core.database import init_db
from web import deps
from web.deps import NotLoggedIn, render

mimetypes.add_type("font/woff2", ".woff2")        # so the font is served with its proper type
STATIC = Path(__file__).resolve().parent / "static"

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'")


@asynccontextmanager
async def lifespan(app):
    init_db()            # same migrations as the bot (they take a lock, so starting together is safe)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Expense Tracker", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if config.WEB_COOKIE_SECURE:                                 # served over https: browsers must keep using it
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"          # pages show private data: never keep copies
        return response

    @app.exception_handler(NotLoggedIn)
    async def not_logged_in(request: Request, exc: NotLoggedIn):
        if request.headers.get("hx-request"):                       # a button inside a page: send the whole page away
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        text = exc.detail if isinstance(exc.detail, str) and exc.status_code != 404 else "Not found. / 找不到这个页面。"
        if request.headers.get("hx-request"):                       # shown inside the page by HTMX (see app.js)
            return Response(text, status_code=exc.status_code, media_type="text/plain; charset=utf-8")
        who = await deps.optional_who(request)                       # signed in: show the menu and who you are
        return render(request, "error.html", who, status_code=exc.status_code, code=exc.status_code, text=text)

    @app.exception_handler(RequestValidationError)
    async def bad_input(request: Request, exc: RequestValidationError):
        return render(request, "error.html", None, status_code=400, code=400, text="That input was not valid. / 输入无效。")

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return JSONResponse({"ok": True})

    from web import (routes_auth, routes_home, routes_expenses, routes_reminders, routes_contacts, routes_whatsapp,
                     routes_admin, routes_recurring, routes_data)
    for module in (routes_auth, routes_home, routes_expenses, routes_reminders, routes_contacts, routes_whatsapp, routes_admin,
                   routes_recurring, routes_data):
        app.include_router(module.router)
    return app


app = create_app()
