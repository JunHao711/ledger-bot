"""The home page: this month at a glance, what is coming up, and whether WhatsApp is connected."""
from datetime import datetime

from fastapi import APIRouter, Depends, Request

from core import expense_store as store
from core import whatsapp
from core.reminders import service
from core.reminders.schedule import MYT
from web.deps import Who, auth, render, t

router = APIRouter()


def whatsapp_state() -> dict:
    """{"state": "WORKING" | ... | "NOT_SET_UP" | "UNREACHABLE", "number": ...} without ever raising."""
    if not whatsapp.configured():
        return {"state": "NOT_SET_UP", "number": None}
    try:
        return whatsapp.status()
    except whatsapp.WhatsAppError:
        return {"state": "UNREACHABLE", "number": None}


def upcoming(telegram_id: int, limit: int = 3) -> list:
    rules = [r for r in service.list_for(telegram_id) if r["enabled"] and r["next_fire_at"]]
    rules.sort(key=lambda r: r["next_fire_at"])
    return [{**r, "when": r["next_fire_at"].astimezone(MYT)} for r in rules[:limit]]


def _greeting(hour: int):
    if hour < 12:
        return t("Good morning", "早上好")
    return t("Good afternoon", "下午好") if hour < 18 else t("Good evening", "晚上好")


def sparkline(totals: list) -> str:
    """Points for a 300x56 line chart of the daily totals ("" when there is nothing to draw)."""
    if len(totals) < 2 or not max(totals):
        return ""
    top = max(totals)
    return " ".join(f"{i * 300 / (len(totals) - 1):.1f},{50 - v / top * 44:.1f}" for i, v in enumerate(totals))


@router.get("/")
def home(request: Request, who: Who = Depends(auth)):
    now = datetime.now(MYT)
    month = now.strftime("%Y-%m")
    summary = store.month_summary(who.telegram_id, month)
    today = store.get_day(who.telegram_id, now.strftime("%Y-%m-%d"))
    days = store.month_days(who.telegram_id, month)
    by_day = {d["date"]: d["total"] for d in days}
    totals = [by_day.get(f"{month}-{n:02d}", 0) for n in range(1, now.day + 1)]
    return render(request, "home.html", who, active="home", month=month, summary=summary, today=today,
                  upcoming=upcoming(who.telegram_id), wa=whatsapp_state() if who.whatsapp else None,
                  greeting=_greeting(now.hour), spark=sparkline(totals), recent=list(reversed(days))[:3])


@router.get("/more")
def more(request: Request, who: Who = Depends(auth)):
    return render(request, "more.html", who, active="more")
