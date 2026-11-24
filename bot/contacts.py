"""The WhatsApp address book, from Telegram (admin only for now): /addcontact, /contacts, /delcontact, /groups,
/addgroup. These are the quick versions; the rules themselves live in core/contacts.py, which the website will use too.

Saving a contact sends nothing to anybody. Deleting asks first. A reminder keeps its own copy of the recipient, so
deleting or re-saving a contact never changes a reminder that was already confirmed."""
import asyncio

from bot.common import admin_only, pending_reminders
from bot.reminders import confirm_buttons, remember_pending
from bot.whatsapp import NOT_CONFIGURED
from core import contacts, whatsapp
from core.reminders import service

MAX_GROUPS_SHOWN = 40

ADD_USAGE = ("Usage: /addcontact <name> <number>\nExample: /addcontact Mom +60 12-345 6789\n"
             "A name is one word. 用法：/addcontact <名字> <号码>（名字是一个词）")
DEL_USAGE = "Usage: /delcontact <name>\n用法：/delcontact <名字>"
ADDGROUP_USAGE = ("Usage: /addgroup <number from /groups> <name>\nExample: /addgroup 2 家人群\n"
                  "用法：/addgroup <编号> <名字>（编号来自 /groups）")


def _shown(contact: dict) -> str:
    return contacts.label_for(contact["name"], contact["kind"], contact["target"])


@admin_only
async def add_contact(update, context):
    message = update.message
    if len(context.args) < 2:
        await message.reply_text(ADD_USAGE)
        return
    name, text = context.args[0], " ".join(context.args[1:])
    try:
        contacts.check_name(name)                                     # a bad name (or arguments the wrong way round) is
        number = whatsapp.normalize_number(text)                      # refused before WAHA is asked anything
    except ValueError as e:
        await message.reply_text(str(e))
        return
    if not whatsapp.configured():
        await message.reply_text(NOT_CONFIGURED)
        return
    try:
        state = await asyncio.to_thread(whatsapp.status)
        if state["state"] != "WORKING":
            await message.reply_text("⚠️ WhatsApp is not linked yet. Send /linkwhatsapp first.\n"
                                     "WhatsApp 还没有连接，请先发送 /linkwhatsapp。")
            return
        if not await asyncio.to_thread(whatsapp.check_number, number):
            await message.reply_text(f"⚠️ +{number} is not on WhatsApp. Check the number.\n+{number} 不是 WhatsApp 号码，请检查。")
            return
    except whatsapp.WhatsAppError as e:
        await message.reply_text(f"⚠️ {e}")
        return
    try:
        await asyncio.to_thread(contacts.add, update.effective_user.id, name, number)
    except ValueError as e:
        await message.reply_text(f"⚠️ {e}")
        return
    await message.reply_text(f"✅ Saved {contacts.label_for(name, 'person', number)}. Nothing was sent to them.\n"
                             f"已保存。没有向对方发送任何消息。")


@admin_only
async def list_contacts(update, context):
    rows = await asyncio.to_thread(contacts.list_for, update.effective_user.id)
    if not rows:
        await update.message.reply_text("📒 No WhatsApp contacts yet. Add one with /addcontact <name> <number>, "
                                        "or a group with /groups.\n还没有联系人。用 /addcontact <名字> <号码> 添加，群用 /groups。")
        return
    people = [c for c in rows if c["kind"] == "person"]
    groups = [c for c in rows if c["kind"] == "group"]
    lines = ["📒 WhatsApp contacts / 联系人", ""]
    if people:
        lines += ["👤 People / 个人"] + [f"• {c['name']} — +{c['target']}" for c in people] + [""]
    if groups:
        lines += ["👥 Groups / 群"] + [f"• {c['name']}" for c in groups] + [""]
    lines.append("Use a name in /remindwa and /addweeklywa. / 在 /remindwa、/addweeklywa 里直接写名字。")
    await update.message.reply_text("\n".join(lines))


@admin_only
async def del_contact(update, context):
    message = update.message
    if not context.args:
        await message.reply_text(DEL_USAGE)
        return
    telegram_id = update.effective_user.id
    contact = await asyncio.to_thread(contacts.find, telegram_id, context.args[0])
    if not contact:
        await message.reply_text(f"⚠️ No contact called {context.args[0]}. See /contacts.\n没有叫 {context.args[0]} 的联系人。")
        return
    waiting = await asyncio.to_thread(service.count_for_recipient, telegram_id, contact["target"])
    note = (f"\n\n{waiting} saved reminder(s) to them will still be sent (they keep their own copy of the number).\n"
            f"已保存的 {waiting} 个提醒仍会照样发给他们（提醒自己保存了号码）。") if waiting else ""
    token = remember_pending({"kind": "contact_delete", "telegram_id": telegram_id, "name": contact["name"]})
    await message.reply_text(f"🗑 Delete contact {_shown(contact)}?\n要删除联系人 {_shown(contact)} 吗？{note}",
                             reply_markup=confirm_buttons("🗑 Delete", "cont_del", token, "cont_keep"))


async def handle_contact_callback(update, context):
    """Delete / Cancel under the /delcontact question."""
    query = update.callback_query
    action, _, token = query.data.partition(":")
    pending = pending_reminders.get(token)
    if pending is None or pending.get("kind") != "contact_delete":
        await query.answer()
        await query.edit_message_text("⚠️ This question has expired. Send /delcontact again.\n已过期，请重新发送 /delcontact。")
        return
    if pending["telegram_id"] != query.from_user.id:
        await query.answer("This is not your question.", show_alert=True)
        return
    await query.answer()
    pending_reminders.pop(token, None)
    if action == "cont_keep":
        await query.edit_message_text("❌ Cancelled. The contact is kept.\n已取消，联系人保留。")
        return
    removed = await asyncio.to_thread(contacts.remove, pending["telegram_id"], pending["name"])
    await query.edit_message_text(f"✅ Deleted {pending['name']}.\n已删除。" if removed else "That contact was already gone.\n联系人已经不在了。")


@admin_only
async def groups(update, context):
    """List the groups the dedicated number is in, numbered; /addgroup <number> <name> then saves one."""
    message = update.message
    if not whatsapp.configured():
        await message.reply_text(NOT_CONFIGURED)
        return
    try:
        found = await asyncio.to_thread(whatsapp.list_groups)
    except whatsapp.WhatsAppError as e:
        await message.reply_text(f"⚠️ {e}")
        return
    if not found:
        await message.reply_text("👥 The dedicated WhatsApp number is not in any group yet. Add it to a group on your phone, "
                                 "then send /groups again.\n专用号码还没有加入任何群。请先在手机上把它加进群，再发 /groups。")
        return
    context.user_data["groups"] = found                                  # /addgroup <n> refers to this list
    saved = {c["target"]: c["name"] for c in await asyncio.to_thread(contacts.list_for, update.effective_user.id)
             if c["kind"] == "group"}
    lines = ["👥 Groups the dedicated number is in / 专用号码所在的群", ""]
    for n, g in enumerate(found[:MAX_GROUPS_SHOWN], 1):
        mark = f"  ✅ saved as {saved[g['id']]}" if g["id"] in saved else ""
        lines.append(f"{n}. {g['name']} ({g['members']}){mark}")
    if len(found) > MAX_GROUPS_SHOWN:
        lines.append(f"… and {len(found) - MAX_GROUPS_SHOWN} more / 还有 {len(found) - MAX_GROUPS_SHOWN} 个")
    lines += ["", "Save one: /addgroup <number> <name>   e.g. /addgroup 2 家人群", "保存：/addgroup <编号> <名字>"]
    await message.reply_text("\n".join(lines))


@admin_only
async def add_group(update, context):
    message = update.message
    if len(context.args) < 2 or not context.args[0].isdigit():
        await message.reply_text(ADDGROUP_USAGE)
        return
    found = context.user_data.get("groups")
    if not found:
        await message.reply_text("⚠️ Send /groups first, then use the number from that list.\n请先发 /groups，再用列表里的编号。")
        return
    n = int(context.args[0])
    if not 1 <= n <= min(len(found), MAX_GROUPS_SHOWN):
        await message.reply_text(f"⚠️ There is no group number {n} in the last list. Send /groups again.\n"
                                 f"上一个列表里没有第 {n} 个群，请重新发 /groups。")
        return
    group = found[n - 1]
    try:
        await asyncio.to_thread(contacts.add, update.effective_user.id, context.args[1], group["id"], "group")
    except ValueError as e:
        await message.reply_text(f"⚠️ {e}")
        return
    await message.reply_text(f"✅ Saved group {group['name']} as {context.args[1]}. Nothing was sent to the group.\n"
                             f"已保存。没有向群发送任何消息。")
