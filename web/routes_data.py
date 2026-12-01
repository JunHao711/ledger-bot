"""Your data in and out: download expenses / reminders / contacts as CSV, and import expenses from a CSV (the same columns, so
an export can be edited in a spreadsheet and imported again). Import shows a preview first and writes nothing until you confirm;
existing days are skipped unless you tick overwrite; the whole import is one transaction."""
import re

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

from core import contacts, expense_io
from core.reminders import service
from web.deps import Who, auth, render, whatsapp_only

router = APIRouter()

MAX_UPLOAD = 1_000_000                                  # bytes: about 5000 rows of expenses
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _csv(text: str, name: str) -> Response:
    return Response("﻿" + text, media_type="text/csv; charset=utf-8",                # the BOM makes Excel read the Chinese correctly
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/data")
def data_page(request: Request, msg: str = "", added: int = 0, replaced: int = 0, skipped: int = 0, who: Who = Depends(auth)):
    done = {"added": added, "replaced": replaced, "skipped": skipped} if msg == "imported" else None
    return render(request, "data.html", who, active="data", done=done, error=None)


@router.get("/export/expenses.csv")
def export_expenses(month: str = "", who: Who = Depends(auth)):
    month = month if MONTH_RE.match(month) else None
    return _csv(expense_io.expenses_csv(who.telegram_id, month), f"expenses-{month or 'all'}.csv")


@router.get("/export/reminders.csv")
def export_reminders(who: Who = Depends(auth)):
    rows = []
    for r in service.list_for(who.telegram_id):
        when = (r["once_date"].isoformat() if r["kind"] == "once" else str(r["month_day"]) if r["kind"] == "monthly" else
                ",".join(str(d) for d in (r["weekdays"] or r["lunar_days"] or [])))
        rows.append([r["kind"], r["message"], when, r["time_of_day"].strftime("%H:%M"), r["channel"], r["recipient_label"] or "",
                     "" if r["prefix"] is None else r["prefix"], r["next_fire_at"].isoformat() if r["next_fire_at"] else ""])
    header = ["Kind", "Message", "Date or days", "Time", "Channel", "Recipient", "Opening words", "Next"]
    return _csv(expense_io.table_csv(header, rows), "reminders.csv")


@router.get("/export/contacts.csv")
def export_contacts(who: Who = Depends(auth)):
    whatsapp_only(who)
    rows = [[c["name"], c["kind"], c["target"]] for c in contacts.list_for(who.telegram_id)]
    return _csv(expense_io.table_csv(["Name", "Type", "Target"], rows), "contacts.csv")


def _failed(request, who, text: str):
    return render(request, "data.html", who, status_code=400, active="data", done=None, error=text)


@router.post("/data/import")
async def import_preview(request: Request, file: UploadFile = File(None), overwrite: str = Form(""), who: Who = Depends(auth)):
    raw = await file.read(MAX_UPLOAD + 1) if file is not None else b""
    if not raw:
        return _failed(request, who, "Choose a CSV file first. / 请先选择一个 CSV 文件。")
    if len(raw) > MAX_UPLOAD:
        return _failed(request, who, "That file is too big (at most 1 MB). / 文件太大（最多 1 MB）。")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _failed(request, who, "The file must be saved as UTF-8 (in Excel: “CSV UTF-8”). / 文件必须是 UTF-8 编码（Excel 请选 “CSV UTF-8”）。")
    try:
        rows, errors = expense_io.parse_csv(text)
    except ValueError as e:
        return _failed(request, who, str(e))
    return render(request, "import_preview.html", who, active="data", rows=rows[:10], errors=errors[:20], more_errors=max(0, len(errors) - 20),
                  plan=expense_io.plan(who.telegram_id, rows), data=text, overwrite=bool(overwrite), count=len(rows))


@router.post("/data/import/confirm")
def import_confirm(request: Request, data: str = Form(""), overwrite: str = Form(""), who: Who = Depends(auth)):
    try:
        rows, _ = expense_io.parse_csv(data)               # parsed again: the server never trusts what the preview page held
    except ValueError as e:
        return _failed(request, who, str(e))
    done = expense_io.import_days(who.telegram_id, rows, bool(overwrite))
    return RedirectResponse(f"/data?msg=imported&added={done['added']}&replaced={done['replaced']}&skipped={done['skipped']}", status_code=303)
