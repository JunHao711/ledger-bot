"""WhatsApp connection: the state, and linking the dedicated number by scanning a QR code on this page (the same job
/linkwhatsapp does in Telegram). Admin only: whoever can link a number controls what the dedicated number sends.

The page polls a small panel every few seconds while the number is not connected: the QR code changes every ~20 seconds,
and the panel stops polling by itself once the state is WORKING."""
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from core import whatsapp
from core.reminders import service
from web.deps import Who, auth, render, whatsapp_only

router = APIRouter()


def _whatsapp(who: Who = Depends(auth)) -> Who:
    return whatsapp_only(who)


def _panel_context() -> dict:
    """What the panel needs, without ever raising: the state, and a short sentence for the person."""
    if not whatsapp.configured():
        return {"state": "NOT_SET_UP", "number": None, "name": None, "error": None, "waiting": 0}
    try:
        info = whatsapp.status()
        return {**info, "error": None, "waiting": service.whatsapp_reminders_waiting() if info["state"] == "WORKING" else 0}
    except whatsapp.WhatsAppError as e:
        return {"state": "UNREACHABLE", "number": None, "name": None, "error": str(e), "waiting": 0}


def _panel(request: Request, who: Who):
    return render(request, "_wa_panel.html", who, wa=_panel_context(), stamp=int(time.time()))


@router.get("/whatsapp")
def page(request: Request, who: Who = Depends(_whatsapp)):
    return render(request, "whatsapp.html", who, active="whatsapp", wa=_panel_context(), stamp=int(time.time()))


@router.get("/whatsapp/panel")
def panel(request: Request, who: Who = Depends(_whatsapp)):
    return _panel(request, who)


@router.post("/whatsapp/connect")
def connect(request: Request, who: Who = Depends(_whatsapp)):
    """Start (or restart) the session so it produces a QR code. Safe to press more than once."""
    try:
        whatsapp.ensure_started()
    except whatsapp.WhatsAppError:
        pass                                           # the panel shows the state / the problem right after
    return _panel(request, who)


@router.post("/whatsapp/disconnect")
def disconnect(request: Request, who: Who = Depends(_whatsapp)):
    """Unlink the current number so another one can be linked (the panel then shows its QR code). Reminders still waiting
    on WhatsApp fail until a number is linked again, which is why the page asks first and says how many there are."""
    try:
        whatsapp.logout()
    except whatsapp.WhatsAppError:
        pass                                           # the panel shows the state / the problem right after
    return _panel(request, who)


@router.get("/whatsapp/qr.png")
def qr(who: Who = Depends(_whatsapp)):
    try:
        png = whatsapp.qr_png()
    except whatsapp.WhatsAppError:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})
