"""Reminders: the list (with who gets each one), the forms to make one-off, weekly, monthly and lunar reminders, delete, and the latest
sends. Everything is created through core.reminders.service, the same functions the Telegram commands use, so the rules
(a time that has passed, the admin-only WhatsApp rule, duplicate weekly reminders) are the same on both doors."""
import re
import uuid
from datetime import date, datetime, time
from typing import List

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from core import contacts
from core.reminders import service
from core.reminders.schedule import MYT, lunar_name
from web.deps import Who, auth, render

router = APIRouter()

TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
LEADS = [(0, "The same day", "当天"), (1, "1 day before", "前1天"), (3, "3 days before", "前3天"), (7, "7 days before", "前7天")]
MESSAGES = {"created": ("ok", "Reminder saved.", "提醒已保存。"), "deleted": ("ok", "Deleted.", "已删除。")}
FIRST_TIME = ("This was the first reminder to that number. Ask them to save the dedicated WhatsApp number and say hi to it, "
              "or WhatsApp may treat your message as spam. 这是第一次发给这个号码，请对方先存下专用号码并发一句 hi，否则可能被当成垃圾信息。")
MAX_MESSAGE = 3000                     # several lines are fine: the layout you type is the layout that is sent
KINDS = ("once", "weekly", "monthly", "lunar")  # what the form can make
MAX_ONCE_LEAD = 365                    # custom "days before" of a one-off reminder


def _describe(rule: dict) -> dict:
    """Everything a list row shows, as plain data (the template draws it)."""
    leads = sorted(rule["lead_days"], reverse=True)
    prefix = rule.get("prefix")
    return {"id": str(rule["id"]), "kind": rule["kind"], "message": rule["message"],
            "time": rule["time_of_day"].strftime("%H:%M"),
            "date": rule["once_date"].strftime("%a %d %b") if rule["kind"] == "once" else None,
            "weekdays": [i in (rule["weekdays"] or []) for i in range(7)] if rule["kind"] == "weekly" else None,
            "lunar": "、".join(lunar_name(n) for n in rule["lunar_days"]) if rule["kind"] == "lunar" else None,
            "month_day": rule.get("month_day"),
            "leads": [] if leads == [0] else leads,
            "next": rule["next_fire_at"].astimezone(MYT).strftime("%a %d %b %H:%M") if rule["next_fire_at"] else None,
            "whatsapp": rule["channel"] == "whatsapp", "to": rule.get("recipient_label"),
            "opening": None if prefix is None else ("" if prefix == "" else prefix)}


@router.get("/reminders")
def reminders_page(request: Request, msg: str = "", first: str = "", who: Who = Depends(auth)):
    items = [_describe(r) for r in service.list_for(who.telegram_id)]
    notice = MESSAGES.get(msg)
    return render(request, "reminders.html", who, active="reminders", items=items, notice=notice, days_short="MTWTFSS",
                  once=[i for i in items if i["kind"] == "once"], repeating=[i for i in items if i["kind"] != "once"],
                  warn=FIRST_TIME if first == "1" and msg == "created" else None,
                  history=service.recent_deliveries(who.telegram_id), tz=MYT)


def _form(request, who: Who, kind: str, values: dict = None, error: str = None, status_code: int = 200):
    values = values or {}
    people = contacts.list_for(who.telegram_id) if who.whatsapp else []
    return render(request, "reminder_form.html", who, status_code=status_code, active="reminders", kind=kind,
                  values=values, error=error, people=people, days=list(enumerate(DAYS)), leads=LEADS,
                  today=datetime.now(MYT).date().isoformat(), checked_days=values.get("days") or [],
                  checked_leads=values.get("lead", ["0"]), days_short="MTWTFSS",
                  lunar_choices=[(n, lunar_name(n)) for n in range(1, 31)], checked_lunar=values.get("lunar", ["1", "15"]))


@router.get("/reminders/new")
def new_page(request: Request, kind: str = "once", who: Who = Depends(auth)):
    return _form(request, who, kind if kind in KINDS else "once", {"time": "09:00", "channel": "telegram"})


def _opening(mode: str, text: str):
    if mode == "none":
        return ""
    if mode == "custom":
        text = (text or "").strip()
        if not text:
            raise ValueError("Type your opening words, or choose another option. / 请输入开头的话，或选择其他选项。")
        return text
    return None                                            # the default for its kind


def _leads(ticked: list, custom: str, maximum: int) -> list:
    """The ticked "days before" boxes plus the ones typed by hand; nothing at all = on the day itself."""
    boxes = {int(x) for x in ticked if x in {str(n) for n, _, _ in LEADS}}
    return sorted(boxes | set(service.parse_leads(custom, maximum))) or [0]


@router.post("/reminders/new")
def create(request: Request, kind: str = Form("once"), message: str = Form(""), when_date: str = Form(""),
           when_time: str = Form("09:00"), lead: List[str] = Form([]), days: List[str] = Form([]),
           channel: str = Form("telegram"), contact: str = Form(""), number: str = Form(""), target: str = Form(""),
           prefix_mode: str = Form("default"), prefix_text: str = Form(""), month_day: str = Form(""),
           lead_custom: str = Form(""), lunar: List[str] = Form([]), who: Who = Depends(auth)):
    kind = kind if kind in KINDS else "once"
    if target:                                      # the form's single "Send to" choice: telegram | wa:<name> ("wa:" = me) | number
        channel = "telegram" if target == "telegram" else "whatsapp"
        contact = target[3:] if target.startswith("wa:") else ""
        number = number if target == "number" else ""
    values = {"target": target, "message": message, "date": when_date, "time": when_time, "lead": lead, "days": days, "channel": channel,
              "contact": contact, "number": number, "prefix_mode": prefix_mode, "prefix_text": prefix_text,
              "month_day": month_day, "lead_custom": lead_custom, "lunar": lunar}
    try:
        text = (message or "").replace("\r\n", "\n").replace("\r", "\n").strip()      # keep every space, tab and line break
        if not text:
            raise ValueError("What should the reminder say? / 提醒的内容是什么？")
        if len(text) > MAX_MESSAGE:
            raise ValueError(f"At most {MAX_MESSAGE} characters. / 最多 {MAX_MESSAGE} 个字。")
        match = TIME_RE.match((when_time or "").strip())
        if not match:
            raise ValueError("Choose a time. / 请选择时间。")
        at = time(int(match.group(1)), int(match.group(2)))
        opening = _opening(prefix_mode, prefix_text)
        extra = {"prefix": opening}
        first_time = False
        if channel == "whatsapp":
            if not who.whatsapp:
                raise HTTPException(403, "WhatsApp features are only available to the admin for now. / WhatsApp 功能暂时只有管理员可用。")
            wanted = (number or "").strip() or (contact or "").strip()
            recipient = contacts.recipient_for(who.telegram_id, wanted)
            first_time = not recipient.target.endswith("@g.us") and not service.has_used(who.telegram_id, recipient.target)
            extra.update(channel="whatsapp", recipient=recipient.target, recipient_label=recipient.label)
        if kind == "once":
            try:
                day = date.fromisoformat(when_date)
            except ValueError:
                raise ValueError("Choose a date. / 请选择日期。") from None
            service.add_once(who.telegram_id, text, day, at, _leads(lead, lead_custom, MAX_ONCE_LEAD), **extra)
        elif kind == "monthly":
            number_text = (month_day or "").strip()
            if not re.fullmatch(r"[0-9]{1,2}", number_text) or not 1 <= int(number_text) <= 31:
                raise ValueError("Day of the month: 1 to 31. / 几号请填 1 到 31。")
            service.add_monthly(who.telegram_id, text, int(number_text), at,
                                _leads(lead, lead_custom, service.MAX_MONTHLY_LEAD), **extra)
        elif kind == "lunar":
            chosen = sorted({int(x) for x in lunar if x in {str(n) for n in range(1, 31)}})
            if not chosen:
                raise ValueError("Choose at least one lunar day. / 请至少选一个农历日子。")
            service.add_lunar(who.telegram_id, text, chosen, at, _leads(lead, lead_custom, service.MAX_LUNAR_LEAD), **extra)
        else:
            chosen = sorted({int(x) for x in days if x in {str(i) for i in range(7)}})
            if not chosen:
                raise ValueError("Choose at least one day. / 请至少选择一天。")
            service.add_weekly(who.telegram_id, text, chosen, at, **extra)
    except ValueError as e:
        return _form(request, who, kind, values, error=str(e), status_code=400)
    return RedirectResponse(f"/reminders?msg=created{'&first=1' if first_time else ''}", status_code=303)


@router.post("/reminders/{rule_id}/delete")
def delete(rule_id: str, who: Who = Depends(auth)):
    try:
        uuid.UUID(rule_id)
    except ValueError:
        raise HTTPException(404) from None
    if service.delete(who.telegram_id, rule_id) is None:
        raise HTTPException(404)
    return RedirectResponse("/reminders?msg=deleted", status_code=303)
