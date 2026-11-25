"""Expenses: a month at a glance (totals, charts, every day) and an editor for one day. Reads and writes go through
core.expense_store, the same functions the Telegram bot uses, so the two always agree."""
import calendar
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from core import expense_io
from core import expense_store as store
from core.reminders.schedule import MYT
from web.deps import Who, auth, render

router = APIRouter()

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
MESSAGES = {"saved": ("ok", "Saved.", "已保存。"), "deleted": ("ok", "Deleted.", "已删除。")}     # a fixed list: never text from the URL
MAX_AMOUNT = Decimal("1000000")
MAX_REMARKS = 500
MEALS = (("breakfast", "Breakfast", "早餐"), ("lunch", "Lunch", "午餐"), ("dinner", "Dinner", "晚餐"), ("other", "Other", "其他"))
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _today() -> date:
    return datetime.now(MYT).date()


def _shift(month: str, step: int) -> str:
    y, m = map(int, month.split("-"))
    index = y * 12 + (m - 1) + step
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _day(text: str) -> date:
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise HTTPException(404) from None
    if not 2000 <= day.year <= 2100:
        raise HTTPException(404)
    return day


_amount = expense_io.parse_amount          # one strict parser for the form and for the CSV import


@router.get("/expenses")
def month_page(request: Request, month: str = "", msg: str = "", who: Who = Depends(auth)):
    if not MONTH_RE.match(month):
        month = _today().strftime("%Y-%m")
    summary = store.month_summary(who.telegram_id, month)
    days = list(reversed(store.month_days(who.telegram_id, month)))               # newest first
    year, mon = map(int, month.split("-"))
    by_day = {d["date"]: d["total"] for d in days}
    daily = {"labels": list(range(1, calendar.monthrange(year, mon)[1] + 1)), "label": "RM",
             "values": [by_day.get(f"{month}-{n:02d}", 0) for n in range(1, calendar.monthrange(year, mon)[1] + 1)]}
    meals = weekday = None
    if not summary.get("error"):
        meals = {"labels": [en for _, en, _ in MEALS], "values": [summary[f"total_{key}"] for key, _, _ in MEALS]}
        weekday = {"labels": WEEKDAYS, "label": "RM", "values": [summary["weekday_avg"][i] for i in range(7)]}
    return render(request, "expenses.html", who, active="expenses", month=month, label=store.month_label(month),
                  prev_month=_shift(month, -1), next_month=_shift(month, 1), is_current=month == _today().strftime("%Y-%m"),
                  summary=summary, days=days, daily=daily, meals=meals, weekday=weekday, today=_today().isoformat(),
                  notice=MESSAGES.get(msg), meal_rows=MEALS)


@router.get("/expenses/go")
def go_to_day(day: str = "", who: Who = Depends(auth)):
    return RedirectResponse(f"/expenses/day/{_day(day).isoformat()}", status_code=303)


def _form(request, who, day: date, values: dict, error: str = None, status_code: int = 200):
    total = 0.0 if error else float(sum(Decimal(str(values.get(key) or 0)) for key, _, _ in MEALS))   # (an error shows raw typing)
    return render(request, "expense_day.html", who, status_code=status_code, active="expenses", day=day, meal_rows=MEALS,
                  values=values, total=total, status=store.calculate_status(total), error=error,
                  weekday=day.strftime("%A"), month=day.strftime("%Y-%m"), exists=total > 0 or bool(values.get("remarks")),
                  prev_day=(day - timedelta(days=1)).isoformat(), next_day=(day + timedelta(days=1)).isoformat(),
                  today=_today().isoformat(), yesterday=(_today() - timedelta(days=1)).isoformat(), is_today=day == _today())


@router.get("/expenses/day/{day}")
def day_page(request: Request, day: str, who: Who = Depends(auth)):
    parsed = _day(day)
    return _form(request, who, parsed, store.get_day(who.telegram_id, parsed.isoformat()))


@router.post("/expenses/day/{day}")
def save_day(request: Request, day: str, breakfast: str = Form(""), lunch: str = Form(""), dinner: str = Form(""),
             other: str = Form(""), remarks: str = Form(""), who: Who = Depends(auth)):
    parsed = _day(day)
    raw = {"breakfast": breakfast, "lunch": lunch, "dinner": dinner, "other": other, "remarks": remarks}
    remarks = " ".join((remarks or "").split())                                     # one line, tidy spaces
    try:
        amounts = {key: _amount(raw[key], en) for key, en, _ in MEALS}
        if len(remarks) > MAX_REMARKS:
            raise ValueError(f"Remarks: at most {MAX_REMARKS} characters. / 备注最多 {MAX_REMARKS} 个字。")
    except ValueError as e:
        return _form(request, who, parsed, raw, error=str(e), status_code=400)           # show what they typed
    store.set_day(who.telegram_id, parsed.isoformat(), {**{k: float(v) for k, v in amounts.items()}, "remarks": remarks})
    return RedirectResponse(f"/expenses?month={parsed.strftime('%Y-%m')}&msg=saved", status_code=303)


@router.post("/expenses/day/{day}/delete")
def delete_day(day: str, who: Who = Depends(auth)):
    parsed = _day(day)
    store.delete_day(who.telegram_id, parsed.isoformat())
    return RedirectResponse(f"/expenses?month={parsed.strftime('%Y-%m')}&msg=deleted", status_code=303)
