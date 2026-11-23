"""WhatsApp commands. /linkwhatsapp (admin only): link the dedicated WhatsApp number by scanning a QR code that
arrives right here in the chat. The QR is only ever sent to the admin, refreshed in place while it rotates, and
deleted as soon as the scan succeeds (or time runs out)."""
import asyncio
import logging

from telegram import InputMediaPhoto

from bot.common import admin_only, pending_reminders
from bot.reminders import confirm_buttons, remember_pending
from core import users, whatsapp

logger = logging.getLogger(__name__)

# seconds
START_WAIT = 30       # how long the session may take to produce its first QR code
POLL = 4              # how often we look at the state and fetch the current QR (WhatsApp rotates it every ~20 s)
LINK_WINDOW = 150     # how long we wait for the scan before giving up

NOT_CONFIGURED = "⚠️ WhatsApp is not set up on this server yet.\n这台服务器还没有设置 WhatsApp。"
IN_PROGRESS = "⏳ A linking attempt is already running. Scan the QR code above.\n已经有一个连接流程在进行中，请扫上面的二维码。"
CAPTION = ("📱 Scan this with the phone of the DEDICATED WhatsApp number:\n"
           "WhatsApp → Settings → Linked devices → Link a device\n\n"
           "请用【专用号码】的手机扫描：WhatsApp → 设置 → 关联设备 → 关联设备\n\n"
           "⏳ This code refreshes by itself. / 二维码会自动更新。")

_linking = False                  # one linking at a time
_tasks = set()                    # keeps a reference so a running task is not garbage-collected


def _who(state: dict) -> str:
    return f"+{state['number']}" + (f" ({state['name']})" if state.get("name") else "")


async def _delete_quietly(message):
    if message is not None:
        try:
            await message.delete()
        except Exception:
            pass


async def _link_flow(message):
    """Runs in the background: show the QR, keep it fresh, wait for the scan."""
    global _linking
    qr_message, last_png = None, None
    clock = asyncio.get_running_loop().time
    started = clock()
    try:
        while clock() - started < LINK_WINDOW:
            state = await asyncio.to_thread(whatsapp.status)
            if state["state"] == "WORKING":
                await _delete_quietly(qr_message)
                qr_message = None
                await message.reply_text(f"✅ WhatsApp is linked as {_who(state)}.\nWhatsApp 已连接。")
                return
            if state["state"] == "SCAN_QR_CODE":
                png = await asyncio.to_thread(whatsapp.qr_png)
                if qr_message is None:
                    qr_message = await message.reply_photo(png, caption=CAPTION)
                elif png != last_png:
                    await qr_message.edit_media(InputMediaPhoto(png, caption=CAPTION))
                last_png = png
            elif qr_message is None and clock() - started > START_WAIT:
                await message.reply_text(f"⚠️ The WhatsApp session did not produce a QR code (state: {state['state']}). "
                                         "Try /linkwhatsapp again in a minute.\nWhatsApp 没有产生二维码，请稍后再试。")
                return
            await asyncio.sleep(POLL)
        await message.reply_text("⌛ Nobody scanned in time. Send /linkwhatsapp to try again.\n"
                                 "没有在时间内扫码，请重新发送 /linkwhatsapp。")
    except whatsapp.WhatsAppError as e:
        await message.reply_text(f"⚠️ {e}")
    except Exception:
        logger.exception("linking WhatsApp failed")
        await message.reply_text("⚠️ Something went wrong while linking WhatsApp. See the log.\n连接 WhatsApp 时出错了。")
    finally:
        await _delete_quietly(qr_message)          # a QR code must never stay in the chat
        _linking = False


@admin_only
async def link_whatsapp(update, context):
    global _linking
    message = update.message
    if not whatsapp.configured():
        await message.reply_text(NOT_CONFIGURED)
        return
    if _linking:
        await message.reply_text(IN_PROGRESS)
        return
    try:
        state = await asyncio.to_thread(whatsapp.ensure_started)
    except whatsapp.WhatsAppError as e:
        await message.reply_text(f"⚠️ {e}")
        return
    if state["state"] == "WORKING":
        await message.reply_text(f"✅ WhatsApp is already linked as {_who(state)}.\nWhatsApp 已经连接。")
        return
    _linking = True
    task = asyncio.create_task(_link_flow(message))      # the handler returns now, the bot stays responsive
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


# ── /setwhatsapp: the number WhatsApp reminders are sent to ──────────────────

SETWA_USAGE = ("Usage: /setwhatsapp <your own WhatsApp number>\nExample: /setwhatsapp +60 12-345 6789\n"
               "用法：/setwhatsapp <你自己的 WhatsApp 号码>")
TEST_TEXT = ("✅ WhatsApp reminders are now connected. This is a test message.\n"
             "WhatsApp 提醒已连接，这是一条测试消息。")


@admin_only
async def set_whatsapp(update, context):
    """Preview first; the number is saved (and a test message sent) only when Save is pressed."""
    message = update.message
    if not whatsapp.configured():
        await message.reply_text(NOT_CONFIGURED)
        return
    if not context.args:
        await message.reply_text(SETWA_USAGE)
        return
    try:
        number = whatsapp.normalize_number(" ".join(context.args))
    except ValueError as e:
        await message.reply_text(str(e))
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
    token = remember_pending({"kind": "whatsapp_number", "telegram_id": update.effective_user.id, "number": number})
    await message.reply_text(
        f"📱 Save this WhatsApp number? / 要保存这个 WhatsApp 号码吗？\n\n"
        f"Reminders go to / 提醒会发到: +{number}\n"
        f"Sent from / 发送号码: +{state['number']}\n\n"
        f"Before you press Save, on YOUR phone:\n"
        f"1) save +{state['number']} in your contacts\n"
        f"2) send it a message, e.g. \"hi\" (so WhatsApp does not treat the reminders as spam)\n"
        f"保存之前，请在你的手机上：① 把 +{state['number']} 存进通讯录 ② 给它发一句 hi（避免被当成垃圾信息）\n\n"
        f"Pressing Save sends a test message to +{number}.\n按 Save 会向 +{number} 发一条测试消息。",
        reply_markup=confirm_buttons("✅ Save", "wa_save", token, "wa_cancel"))


async def handle_whatsapp_callback(update, context):
    """Save / Cancel under the /setwhatsapp preview. Save = send the test message, and only if it went out, remember."""
    query = update.callback_query
    action, _, token = query.data.partition(":")
    pending = pending_reminders.get(token)
    if pending is None or pending.get("kind") != "whatsapp_number":
        await query.answer()
        await query.edit_message_text("⚠️ This preview has expired. Send /setwhatsapp again.\n预览已过期，请重新发送 /setwhatsapp。")
        return
    if pending["telegram_id"] != query.from_user.id:
        await query.answer("This is not your preview.", show_alert=True)
        return
    await query.answer()
    pending_reminders.pop(token, None)
    if action == "wa_cancel":
        await query.edit_message_text("❌ Cancelled. Nothing was saved.\n已取消，没有保存。")
        return
    number = pending["number"]
    try:
        await whatsapp.send_throttled(number, TEST_TEXT)
    except whatsapp.WhatsAppError as e:
        await query.edit_message_text(f"⚠️ The test message could not be sent, so the number was NOT saved.\n{e}\n"
                                      "测试消息没有发出去，号码没有保存。")
        return
    await asyncio.to_thread(users.set_whatsapp_number, pending["telegram_id"], number)
    await query.edit_message_text(
        f"✅ Saved. A test message was sent to +{number}.\n"
        "Now use /remindwa and /addweeklywa (or say \"…on WhatsApp\").\n"
        f"已保存，测试消息已发到 +{number}。现在可以用 /remindwa、/addweeklywa，或在句子里说“用 WhatsApp 提醒我…”。")
