"""Admin (admin only): is the bot alive, which AI model is used (and change it), who has access (approve / remove people),
how sending is going. Approving or removing a person must message them and schedule jobs inside the bot, which the website
(a separate container) cannot do itself: it puts a task in the mailbox (core/bot_tasks.py) and the bot does it within seconds."""
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

import config
from core import bot_tasks, settings, users
from core.reminders import service
from web.deps import Who, admin_only, auth, render

router = APIRouter()

MESSAGES = {"queued": ("ok", "Done. The bot will carry it out within a few seconds.", "已提交，bot 几秒内会执行。"),
            "model": ("ok", "AI model changed. The bot uses it from the next message.", "AI 模型已更换，下一条消息起生效。")}
BOT_ALIVE_SECONDS = 60          # the bot writes a heartbeat every 10 seconds


def _admin(who: Who = Depends(auth)) -> Who:
    return admin_only(who)


def bot_status() -> dict:
    """{"alive": bool, "uptime": "3h 12m", "messages": n, "tokens": n, "seen": seconds ago} or {"alive": False, ...}."""
    try:
        data = json.loads(settings.get(settings.BOT_STATUS_KEY) or "{}")
        seen = datetime.fromisoformat(data["seen_at"])
        started = datetime.fromisoformat(data["started_at"])
    except (ValueError, KeyError, TypeError):
        return {"alive": False, "seen": None}
    age = (datetime.now(timezone.utc) - seen).total_seconds()
    minutes = int((seen - started).total_seconds() // 60)
    return {"alive": age < BOT_ALIVE_SECONDS, "seen": int(age), "uptime": f"{minutes // 60}h {minutes % 60}m",
            "messages": data.get("messages", 0), "tokens": data.get("tokens", 0)}


def _page(request, who, error=None, status_code=200, msg=""):
    people = sorted(users.get_all_users().items(), key=lambda kv: (kv[1]["approved"], kv[1]["full_name"].lower()))
    rows = []
    for uid, info in people:
        days, total = users.expense_summary(int(uid))
        rows.append({"id": uid, **info, "days": days, "total": float(total), "is_admin": int(uid) == config.ADMIN_TELEGRAM_ID})
    current = settings.get(settings.MODEL_KEY) or config.LLM_MODEL
    return render(request, "admin.html", who, status_code=status_code, active="admin", rows=rows,
                  pending=sum(1 for r in rows if not r["approved"]), stats=service.delivery_stats(7), bot=bot_status(),
                  model=current, models=settings.AVAILABLE_MODELS, tasks=bot_tasks.recent(8), error=error, notice=MESSAGES.get(msg))


@router.get("/admin")
def admin_page(request: Request, msg: str = "", who: Who = Depends(_admin)):
    return _page(request, who, msg=msg)


@router.post("/admin/model")
def change_model(request: Request, model: str = Form(""), custom: str = Form(""), who: Who = Depends(_admin)):
    chosen = (custom or "").strip() or model
    if not settings.valid_model_name(chosen):
        return _page(request, who, status_code=400,
                     error="That is not a model name. Use the form vendor/model-name, e.g. google/gemini-2.5-flash-lite. / 这不是有效的模型名，格式是 厂商/模型名。")
    settings.set(settings.MODEL_KEY, chosen)
    return RedirectResponse("/admin?msg=model", status_code=303)


def _person(telegram_id: int) -> dict:
    info = users.get_user(telegram_id)
    if not info:
        raise HTTPException(404, "No such user. / 没有这个用户。")
    return info


@router.post("/admin/users/approve")
def approve(request: Request, telegram_id: int = Form(...), who: Who = Depends(_admin)):
    if _person(telegram_id)["approved"]:
        return _page(request, who, status_code=400, error="That person is already approved. / 这个用户已经批准了。")
    bot_tasks.enqueue("approve", {"telegram_id": telegram_id})
    return RedirectResponse("/admin?msg=queued", status_code=303)


@router.post("/admin/users/remove")
def remove(request: Request, telegram_id: int = Form(...), delete_expenses: str = Form(""), who: Who = Depends(_admin)):
    _person(telegram_id)
    if telegram_id == config.ADMIN_TELEGRAM_ID:
        return _page(request, who, status_code=400, error="The admin cannot be removed. / 管理员不能被删除。")
    days, _ = users.expense_summary(telegram_id)
    if days and not delete_expenses:                       # money history is never deleted without being asked explicitly
        return _page(request, who, status_code=400,
                     error=f"That person has {days} days of expenses. Tick the box to delete them too. / 这个用户有 {days} 天的账目，要一并删除请勾选确认。")
    bot_tasks.enqueue("reject", {"telegram_id": telegram_id, "delete_expenses": bool(days)})
    return RedirectResponse("/admin?msg=queued", status_code=303)
