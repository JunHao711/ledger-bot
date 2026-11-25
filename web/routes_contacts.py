"""The WhatsApp address book: people and groups. Admin only for now (these use the dedicated number). Adding goes through
core.contacts, which checks the number really is on WhatsApp / the group really is one the number is in. Saving a contact
sends nothing to anybody."""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from core import contacts, whatsapp
from core.reminders import service
from web.deps import Who, auth, render, whatsapp_only

router = APIRouter()

MESSAGES = {"added": ("ok", "Contact saved. Nothing was sent to them.", "已保存，没有向对方发送任何消息。"),
            "group_added": ("ok", "Group saved. Nothing was sent to it.", "群已保存，没有向群发送任何消息。"),
            "deleted": ("ok", "Contact deleted.", "联系人已删除。")}


def _whatsapp(who: Who = Depends(auth)) -> Who:
    return whatsapp_only(who)


def _rows(who: Who) -> list:
    rows = contacts.list_for(who.telegram_id)
    return [{**c, "shown": contacts.label_for(c["name"], c["kind"], c["target"]),
             "waiting": service.count_for_recipient(who.telegram_id, c["target"])} for c in rows]


def _page(request, who, error=None, status_code=200, msg="", values=None):
    return render(request, "contacts.html", who, status_code=status_code, active="contacts", rows=_rows(who), error=error,
                  notice=MESSAGES.get(msg), values=values or {})


@router.get("/contacts")
def contacts_page(request: Request, msg: str = "", who: Who = Depends(_whatsapp)):
    return _page(request, who, msg=msg)


@router.post("/contacts")
def add_person(request: Request, name: str = Form(""), number: str = Form(""), who: Who = Depends(_whatsapp)):
    try:
        contacts.add_person(who.telegram_id, name, number)
    except ValueError as e:
        return _page(request, who, error=str(e), status_code=400, values={"name": name, "number": number})
    return RedirectResponse("/contacts?msg=added", status_code=303)


def _groups_page(request, who, error=None, status_code=200, values=None):
    groups, problem = [], error
    try:
        groups = whatsapp.list_groups()
    except whatsapp.WhatsAppError as e:
        problem = problem or f"⚠️ {e}"
    saved = {c["target"]: c["name"] for c in contacts.list_for(who.telegram_id) if c["kind"] == "group"}
    return render(request, "contact_groups.html", who, status_code=status_code, active="contacts", groups=groups,
                  saved=saved, error=problem, values=values or {}, configured=whatsapp.configured())


@router.get("/contacts/groups")
def groups_page(request: Request, who: Who = Depends(_whatsapp)):
    return _groups_page(request, who)


@router.post("/contacts/groups")
def add_group(request: Request, group_id: str = Form(""), name: str = Form(""), who: Who = Depends(_whatsapp)):
    try:
        contacts.add_group_checked(who.telegram_id, group_id, name)
    except ValueError as e:
        return _groups_page(request, who, error=str(e), status_code=400, values={"id": group_id, "name": name})
    return RedirectResponse("/contacts?msg=group_added", status_code=303)


@router.post("/contacts/delete")
def delete_contact(request: Request, name: str = Form(""), who: Who = Depends(_whatsapp)):
    if not contacts.remove(who.telegram_id, name):
        return _page(request, who, error="No such contact. / 没有这个联系人。", status_code=404)
    return RedirectResponse("/contacts?msg=deleted", status_code=303)
