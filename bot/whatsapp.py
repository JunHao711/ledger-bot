"""WhatsApp commands. /linkwhatsapp (admin only): link the dedicated WhatsApp number by scanning a QR code that
arrives right here in the chat. The QR is only ever sent to the admin, refreshed in place while it rotates, and
deleted as soon as the scan succeeds (or time runs out)."""
import asyncio
import logging

from telegram import InputMediaPhoto

from bot.common import admin_only, pending_reminders
from config import ADMIN_TELEGRAM_ID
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


@admin_only
async def set_whatsapp(update, context):
    """Preview first; the number is saved only when Save is pressed. Nothing is ever sent to it from here: that the
    number is on WhatsApp was checked above, and the first real reminder is the real test."""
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
        f"Saving sends nothing to +{number}. / 保存不会向 +{number} 发任何消息。",
        reply_markup=confirm_buttons("✅ Save", "wa_save", token, "wa_cancel"))


async def handle_whatsapp_callback(update, context):
    """Save / Cancel under the /setwhatsapp preview."""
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
    await asyncio.to_thread(users.set_whatsapp_number, pending["telegram_id"], number)
    await query.edit_message_text(
        f"✅ Saved +{number}. Now use /remindwa and /addweeklywa (or say \"…on WhatsApp\").\n"
        f"已保存 +{number}。现在可以用 /remindwa、/addweeklywa，或在句子里说“用 WhatsApp 提醒我…”。")


# ── keeping an eye on the connection ─────────────────────────────────────────

HEALTH_EVERY = 300          # seconds between checks (set in main.py)
BAD_BEFORE_ALERT = 3        # problems that may fix themselves (restart, network blip) must last this many checks (~15 min)
_health = {"bad": 0, "alerted": False}


async def whatsapp_health(context):
    """Scheduled job. Heals what can be healed quietly (a stopped or failed session is started again) and tells the
    admin on Telegram when WhatsApp stays down, or at once when it is logged out and a QR scan is needed. Says so
    again when it is back. Silent while nobody uses WhatsApp reminders."""
    if not whatsapp.configured() or not await asyncio.to_thread(users.any_whatsapp_number):
        return
    needs_scan = False
    try:
        state = await asyncio.to_thread(whatsapp.status)
        if state["state"] in ("STOPPED", "FAILED"):
            state = await asyncio.to_thread(whatsapp.ensure_started)
        problem = None if state["state"] == "WORKING" else f"state: {state['state']}"
        needs_scan = state["state"] in ("SCAN_QR_CODE", "NOT_CREATED")
    except whatsapp.WhatsAppError as e:
        problem = str(e)
    if problem is None:
        if _health["alerted"]:
            await _tell_admin(context, "✅ WhatsApp is connected again.\nWhatsApp 已恢复连接。")
        _health.update(bad=0, alerted=False)
        return
    _health["bad"] += 1
    if _health["alerted"] or not (needs_scan or _health["bad"] >= BAD_BEFORE_ALERT):
        return
    _health["alerted"] = True
    if needs_scan:
        await _tell_admin(context, f"⚠️ WhatsApp is not linked any more ({problem}). WhatsApp reminders cannot be "
                                   "delivered until you scan a QR code again: send /linkwhatsapp.\n"
                                   "WhatsApp 已经断开，请发送 /linkwhatsapp 重新扫码，否则 WhatsApp 提醒发不出去。")
    else:
        await _tell_admin(context, f"⚠️ WhatsApp has been unavailable for about {BAD_BEFORE_ALERT * HEALTH_EVERY // 60} "
                                   f"minutes ({problem}). Reminders are retried, but check the WAHA container.\n"
                                   "WhatsApp 已经约 15 分钟不可用，请检查 WAHA 容器。")


async def _tell_admin(context, text: str):
    try:
        await context.bot.send_message(chat_id=ADMIN_TELEGRAM_ID, text=text)
    except Exception:
        logger.error("Could not tell the admin about the WhatsApp connection", exc_info=True)


async def status_line() -> str:
    """One line for /status. State names go in backticks because /status is sent as Markdown (underscores)."""
    if not whatsapp.configured():
        return "📱 WhatsApp: not set up"
    try:
        state = await asyncio.to_thread(whatsapp.status)
    except whatsapp.WhatsAppError:
        return "📱 WhatsApp: ⚠️ gateway unreachable"
    if state["state"] == "WORKING":
        return f"📱 WhatsApp: linked as +{state['number']}"
    return f"📱 WhatsApp: ⚠️ `{state['state']}`"
