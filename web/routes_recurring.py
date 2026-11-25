"""Monthly bills that are logged as expenses automatically (the same list as /addrecurring and /listrecurring in Telegram).
The bot's daily job reads this list each time it runs, so a bill added here is picked up without any restart."""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from core import bot_tasks, recurring
from web.deps import Who, auth, render

router = APIRouter()

MESSAGES = {"added": ("ok", "Added.", "已添加。"), "deleted": ("ok", "Removed.", "已删除。"),
            "time": ("ok", "Time saved. The bot picks it up within a few seconds.", "时间已保存，bot 几秒内生效。")}
MAX_AMOUNT = Decimal("1000000")


def _page(request, who, error=None, status_code=200, msg="", values=None):
    return render(request, "recurring.html", who, status_code=status_code, active="more", items=recurring.get_user_items(who.telegram_id),
                  log_time=recurring.get_log_time_myt(who.telegram_id), error=error, notice=MESSAGES.get(msg), values=values or {})


@router.get("/recurring")
def recurring_page(request: Request, msg: str = "", who: Who = Depends(auth)):
    return _page(request, who, msg=msg)


@router.post("/recurring")
def add(request: Request, name: str = Form(""), amount: str = Form(""), day: str = Form(""), who: Who = Depends(auth)):
    values = {"name": name, "amount": amount, "day": day}
    try:
        name = (name or "").strip()
        if not name or len(name) > 40 or any(c.isspace() for c in name):
            raise ValueError("The name is one word, up to 40 characters, like gym. / 名字是一个词，最多 40 个字，例如 gym。")
        try:
            money = Decimal((amount or "").strip().replace(",", ""))
        except InvalidOperation:
            raise ValueError("The amount must be a number, like 108. / 金额必须是数字，例如 108。") from None
        if not money.is_finite() or money <= 0 or money > MAX_AMOUNT:
            raise ValueError("The amount must be more than 0 and at most 1,000,000. / 金额必须大于 0，最多 1,000,000。")
        if not (day or "").strip().isdigit() or not 1 <= int(day) <= 28:
            raise ValueError("The day must be 1 to 28 (safe for short months). / 日期必须是 1 到 28 号。")
        if not recurring.add_item(who.telegram_id, name, float(money.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), int(day)):
            raise ValueError(f"A bill called {name} already exists. / 已经有一个叫 {name} 的开销了。")
    except ValueError as e:
        return _page(request, who, error=str(e), status_code=400, values=values)
    return RedirectResponse("/recurring?msg=added", status_code=303)


@router.post("/recurring/time")
def set_time(request: Request, time: str = Form(""), who: Who = Depends(auth)):
    try:
        recurring.set_log_time_myt(who.telegram_id, time)
    except ValueError as e:
        return _page(request, who, error=str(e), status_code=400)
    bot_tasks.enqueue("reschedule_recurring", {"telegram_id": who.telegram_id})        # only the bot can move its scheduled job
    return RedirectResponse("/recurring?msg=time", status_code=303)


@router.post("/recurring/delete")
def delete(request: Request, name: str = Form(""), who: Who = Depends(auth)):
    if not recurring.remove_item(who.telegram_id, name):
        return _page(request, who, error="No such bill. / 没有这一项。", status_code=404)
    return RedirectResponse("/recurring?msg=deleted", status_code=303)
