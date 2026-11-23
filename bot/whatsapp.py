"""WhatsApp commands. /linkwhatsapp (admin only): link the dedicated WhatsApp number by scanning a QR code that
arrives right here in the chat. The QR is only ever sent to the admin, refreshed in place while it rotates, and
deleted as soon as the scan succeeds (or time runs out)."""
import asyncio
import logging

from telegram import InputMediaPhoto

from bot.common import admin_only
from core import whatsapp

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
