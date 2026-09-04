from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters
)
from config import TELEGRAM_BOT_TOKEN, ADMIN_TELEGRAM_ID
from users import (
    is_approved, is_pending, add_pending_user,
    approve_user, reject_user, get_user, get_all_users, set_user_sheet
)
from llm import parse_expense, switch_model
import llm
from sheets import (
    get_row_data, detect_conflicts, save_expense, delete_field, delete_row_data,
    create_user_sheet, get_month_summary, get_services, find_row_for_date,
    COL_MAP, calculate_status, safe_float, STATUS_COLORS
)
from parser import (
    format_confirmation, format_conflict, format_query_reply,
    format_delete_confirmation, format_nothing_found, has_any_expense,
    fmt_field, format_monthly_summary, date_label
)
from recurring import get_user_items, add_item, remove_item, get_log_time, set_log_time
from reminders import (
    add_reminder, list_reminders, delete_reminder, check_and_fire_reminders
)
from weekly_reminders import (
    add_weekly_reminder, list_weekly_reminders, delete_weekly_reminder, load_all as load_all_weekly_reminders
)
from lunar import check_lunar_reminders
from database import init_db
import asyncio
import logging
import os
import re
from datetime import datetime as dt, timedelta, time as dtime, date as ddate

# ── Session store ─────────────────────────────────────────────────────────────
# { telegram_id: { "parsed", "sheet_id", "target_date", "existing", "conflicts", "resolved" } }
sessions = {}

# ── Undo store ────────────────────────────────────────────────────────────────
# { telegram_id: { "sheet_id", "target_date", "snapshot" } } — snapshot is the row
# data as it was *before* the last successful save, so /undo can restore it.
last_actions = {}


def revert_expense(spreadsheet_id: str, target_date: str, snapshot: dict):
    """Overwrite a row with a prior snapshot (exact values, not merged/added)."""
    sheets, _ = get_services()
    tab_name, row, sheet_id = find_row_for_date(spreadsheet_id, target_date)

    batch_data = [
        {"range": f"{tab_name}!{COL_MAP[field]}{row}", "values": [[snapshot.get(field, "")]]}
        for field in ["breakfast", "lunch", "dinner", "other", "remarks"]
    ]
    batch_data.append({"range": f"{tab_name}!F{row}", "values": [[f"=B{row}+C{row}+D{row}+E{row}"]]})
    sheets.spreadsheets().values().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"valueInputOption": "USER_ENTERED", "data": batch_data}
    ).execute()

    total = sum(safe_float(snapshot.get(f)) for f in ["breakfast", "lunch", "dinner", "other"])
    color = STATUS_COLORS.get(calculate_status(total), STATUS_COLORS["None"])
    sheets.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": row - 1, "endRowIndex": row, "startColumnIndex": 7, "endColumnIndex": 8},
                "cell": {"userEnteredFormat": {"backgroundColor": color}},
                "fields": "userEnteredFormat.backgroundColor"
            }
        }]}
    ).execute()

# ── Logging setup ─────────────────────────────────────────────────────────────
os.makedirs("logs", exist_ok=True)
logging.basicConfig(
    level=logging.ERROR,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler("logs/error.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# ── Stats tracking ────────────────────────────────────────────────────────────
bot_start_time = llm.myt_now()
message_count = 0

# ── Token usage tracking (resets daily) ────────────────────────────────────────
daily_tokens = {"date": llm.myt_now().date(), "prompt": 0, "completion": 0, "total": 0}


def track_token_usage(usage: dict | None):
    if not usage:
        return
    today = llm.myt_now().date()
    if daily_tokens["date"] != today:
        daily_tokens.update({"date": today, "prompt": 0, "completion": 0, "total": 0})
    daily_tokens["prompt"] += usage["prompt"]
    daily_tokens["completion"] += usage["completion"]
    daily_tokens["total"] += usage["total"]


# ── /start ────────────────────────────────────────────────────────────────────

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    telegram_id = user.id

    if telegram_id == ADMIN_TELEGRAM_ID:
        if not is_approved(telegram_id):
            approve_user(telegram_id, sheet_id=None)
        await update.message.reply_text(
            "👋 Welcome back!\n\n"
            "Just send me your expenses naturally, like:\n"
            "• `lunch nasi lemak 8, dinner mamak 15`\n"
            "• `吃了麦当劳 23块`\n"
            "• `how much did I spend today?`\n\n"
            "Type /guide for full usage guide.\n"
            "输入 /guide 查看完整使用指南。",
            parse_mode="Markdown"
        )
        return

    if is_approved(telegram_id):
        await update.message.reply_text(
            "👋 Welcome back!\n\n"
            "Just send me your expenses naturally, like:\n"
            "• `lunch nasi lemak 8, dinner mamak 15`\n"
            "• `吃了麦当劳 23块`\n"
            "• `how much did I spend today?`\n"
            "• `delete my lunch today`",
            parse_mode="Markdown"
        )
        return

    if is_pending(telegram_id):
        await update.message.reply_text("⏳ Your request is pending admin approval.")
        return

    add_pending_user(telegram_id, user.username or "", user.full_name)
    await context.bot.send_message(
        chat_id=ADMIN_TELEGRAM_ID,
        text=(
            f"🔔 *New access request*\n\n"
            f"Name: {user.full_name}\n"
            f"Username: @{user.username or 'N/A'}\n"
            f"Telegram ID: `{telegram_id}`\n\n"
            f"Use /approve {telegram_id} or /reject {telegram_id}"
        ),
        parse_mode="Markdown"
    )
    await update.message.reply_text(
        "👋 Hi! Your access request has been sent to the admin.\n"
        "You'll be notified once approved."
    )


# ── Admin commands ─────────────────────────────────────────────────────────────

async def list_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_TELEGRAM_ID:
        return
    users = get_all_users()
    if not users:
        await update.message.reply_text("No users yet.")
        return
    lines = ["👥 *User List*\n"]
    for uid, info in users.items():
        status = "✅ Approved" if info["approved"] else "⏳ Pending"
        lines.append(f"{status}\n{info['full_name']} (@{info['username']})\nID: `{uid}`\n")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_TELEGRAM_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: /approve <telegram_id>")
        return
    target_id = int(context.args[0])
    user_info = get_user(target_id)
    if not user_info:
        await update.message.reply_text("User not found.")
        return
    if user_info["approved"]:
        await update.message.reply_text("User is already approved.")
        return
    approve_user(target_id, sheet_id=None)
    await update.message.reply_text(
        f"✅ {user_info['full_name']} approved!\n\n"
        f"Now create a Google Sheet for them and run:\n"
        f"`/setsheet {target_id} <sheet_id>`",
        parse_mode="Markdown"
    )
    await context.bot.send_message(
        chat_id=target_id,
        text="✅ Your access has been approved! You'll be notified once your sheet is ready."
    )


async def reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_TELEGRAM_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: /reject <telegram_id>")
        return
    target_id = int(context.args[0])
    user_info = get_user(target_id)
    if not user_info:
        await update.message.reply_text("User not found.")
        return
    reject_user(target_id)
    await update.message.reply_text(f"❌ {user_info['full_name']} rejected and removed.")
    await context.bot.send_message(
        chat_id=target_id,
        text="❌ Your access request was not approved."
    )


async def set_sheet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_TELEGRAM_ID:
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /setsheet <telegram_id> <sheet_id>")
        return
    target_id = int(context.args[0])
    sheet_id = context.args[1]
    user_info = get_user(target_id)
    if not user_info:
        await update.message.reply_text("User not found.")
        return
    set_user_sheet(target_id, sheet_id)
    schedule_recurring_job(context.job_queue, target_id)
    await update.message.reply_text(f"✅ Sheet linked for {user_info['full_name']}!")
    await context.bot.send_message(
        chat_id=target_id,
        text=(
            "✅ Your expense sheet is ready!\n\n"
            "Send me your expenses naturally, like:\n"
            "• `lunch nasi lemak 8, dinner mamak 15`\n"
            "• `吃了麦当劳 23块`"
        ),
        parse_mode="Markdown"
    )


# ── Model switching ────────────────────────────────────────────────────────────

AVAILABLE_MODELS = [
    "deepseek/deepseek-v4-flash",
    "google/gemini-2.5-flash-lite",
]


def model_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(m, callback_data=f"model_select_{m}")] for m in AVAILABLE_MODELS
    ])


async def model_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_TELEGRAM_ID:
        return
    await update.message.reply_text(
        f"🧠 Current model: `{llm.LLM_MODEL}`\n\nSelect a model to switch:",
        parse_mode="Markdown",
        reply_markup=model_keyboard()
    )


# ── Message handler ────────────────────────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    telegram_id = user.id
    global message_count
    message_count += 1

    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return

    user_info = get_user(telegram_id)
    sheet_id = user_info.get("sheet_id")

    if not sheet_id:
        await update.message.reply_text("⚠️ Your sheet is not linked yet. Please contact the admin.")
        return

    message = update.message.text
    await update.message.reply_text("🔍 Parsing your message...")

    parsed, usage = await asyncio.to_thread(parse_expense, message)
    track_token_usage(usage)
    if not parsed:
        await update.message.reply_text(format_nothing_found(), parse_mode="Markdown")
        return

    intent = parsed.get("intent", "log")
    target_date = parsed.get("target_date")

    # ── CHAT ──
    if intent == "chat":
        reply = parsed.get("chat_reply") or "😊 I'm here! Just tell me your expenses or ask about your spending."
        await update.message.reply_text(reply)
        return

    # ── REMINDER ──
    if intent == "reminder":
        await update.message.reply_text(
            _set_reminder(telegram_id, parsed.get("reminder_description"),
                          parsed.get("reminder_date")),
            parse_mode="Markdown"
        )
        return

    # ── RECURRING (WEEKLY) REMINDER ──
    if intent == "recurring_reminder":
        await update.message.reply_text(
            _set_weekly_reminder(
                telegram_id, parsed.get("reminder_description"),
                parsed.get("reminder_weekdays"), parsed.get("reminder_time"),
                context.job_queue
            ),
            parse_mode="Markdown"
        )
        return

    # ── MONTHLY QUERY ──
    if intent == "monthly_query":
        month = parsed.get("month") or llm.myt_now().strftime("%Y-%m")
        processing_msg = await update.message.reply_text("📊 Analysing your monthly data... / 正在分析月度数据...")
        try:
            summary = await asyncio.to_thread(get_month_summary, sheet_id, month)
            text = format_monthly_summary(summary)
            if not summary.get("error"):
                insight = await asyncio.to_thread(llm.get_financial_insight, summary)
                if insight:
                    text += f"\n\n🧑‍💼 *Financial Advisor / 理财建议:*\n{insight}"
            await processing_msg.edit_text(text, parse_mode="Markdown")
        except Exception as e:
            logger.error(f"Monthly summary error: {e}", exc_info=True)
            await processing_msg.edit_text("❌ Failed to load monthly summary. Please try again.")
        return

    # ── QUERY ──
    if intent == "query":
        existing = await asyncio.to_thread(get_row_data, sheet_id, target_date)
        await update.message.reply_text(
            format_query_reply(existing, target_date),
            parse_mode="Markdown"
        )
        return

    # ── DELETE ──
    if intent == "delete":
        existing = await asyncio.to_thread(get_row_data, sheet_id, target_date)
        sessions[telegram_id] = {
            "intent": "delete",
            "parsed": parsed,
            "sheet_id": sheet_id,
            "target_date": target_date,
            "existing": existing
        }
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🗑️ Yes, delete", callback_data="delete_confirm"),
            InlineKeyboardButton("❌ Cancel", callback_data="delete_cancel")
        ]])
        await update.message.reply_text(
            format_delete_confirmation(parsed, existing, target_date),
            parse_mode="Markdown",
            reply_markup=keyboard
        )
        return

    # ── LOG / EDIT ──
    if not has_any_expense(parsed):
        await update.message.reply_text(format_nothing_found(), parse_mode="Markdown")
        return

    existing = await asyncio.to_thread(get_row_data, sheet_id, target_date)
    conflicts = detect_conflicts(parsed, existing)

    sessions[telegram_id] = {
        "intent": "log",
        "parsed": parsed,
        "sheet_id": sheet_id,
        "target_date": target_date,
        "existing": existing,
        "conflicts": conflicts,
        "resolved": {},
        "usage": usage
    }

    # If conflicts exist — handle first conflict first
    if conflicts:
        first = conflicts[0]
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("♻️ Replace", callback_data=f"conflict_replace_{first['field']}"),
            InlineKeyboardButton("➕ Add on", callback_data=f"conflict_add_{first['field']}"),
            InlineKeyboardButton("⏭️ Keep old", callback_data=f"conflict_keep_{first['field']}")
        ]])
        await update.message.reply_text(
            format_conflict(first),
            parse_mode="Markdown",
            reply_markup=keyboard
        )
        return

    # No conflicts — show confirmation directly
    confirmation = format_confirmation(parsed, existing, [], target_date, {})
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Save", callback_data="save_confirm"),
        InlineKeyboardButton("❌ Cancel", callback_data="save_cancel")
    ]])
    await update.message.reply_text(
        confirmation,
        parse_mode="Markdown",
        reply_markup=keyboard
    )


# ── Callback handler ───────────────────────────────────────────────────────────

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    telegram_id = query.from_user.id
    data = query.data

    # Immediately show toast + disable buttons by editing message
    # This prevents double-clicks and gives instant feedback
    if data == "save_confirm":
        await query.answer("⏳ Saving...")
        await query.edit_message_reply_markup(reply_markup=None)
    elif data == "delete_confirm":
        await query.answer("⏳ Deleting...")
        await query.edit_message_reply_markup(reply_markup=None)
    elif data.startswith("conflict_"):
        await query.answer("✅ Got it")
    elif data == "save_cancel" or data == "delete_cancel":
        await query.answer("Cancelled")
    else:
        await query.answer()

    if data == "guide_menu":
        await query.edit_message_text(
            GUIDE_MENU_TEXT,
            parse_mode="Markdown",
            reply_markup=guide_menu_keyboard()
        )
        return

    if data in GUIDE_TOPICS:
        await query.edit_message_text(
            GUIDE_TOPICS[data],
            parse_mode="Markdown",
            reply_markup=back_to_menu_keyboard()
        )
        return

    if data.startswith("model_select_"):
        if telegram_id != ADMIN_TELEGRAM_ID:
            return
        new_model = data[len("model_select_"):]
        switch_model(new_model)
        await query.edit_message_text(f"✅ Switched to: {new_model}")
        return

    if telegram_id not in sessions:
        await query.edit_message_text("⚠️ Session expired. Please send your message again.")
        return

    session = sessions[telegram_id]

    # ── DELETE callbacks ──
    if data == "delete_confirm":
        session_data = sessions.pop(telegram_id)
        parsed = session_data["parsed"]
        scope = parsed.get("delete_scope")
        field = parsed.get("edit_field")
        target_date = session_data["target_date"]
        sheet_id = session_data["sheet_id"]

        day_label = date_label(target_date)

        # Instant confirmation
        if scope == "row" or not field:
            await query.edit_message_text(f"🗑️ *Deleting all expenses for {day_label}...*", parse_mode="Markdown")
        else:
            await query.edit_message_text(f"🗑️ *Deleting {fmt_field(field)} for {day_label}...*", parse_mode="Markdown")

        # Delete in background
        async def delete_in_background():
            try:
                if scope == "row" or not field:
                    await asyncio.to_thread(delete_row_data, sheet_id, target_date)
                    await query.edit_message_text(f"🗑️ *Deleted all expenses for {day_label}.*", parse_mode="Markdown")
                else:
                    await asyncio.to_thread(delete_field, sheet_id, target_date, field)
                    await query.edit_message_text(f"🗑️ *Deleted {fmt_field(field)} for {day_label}.*", parse_mode="Markdown")
            except Exception as e:
                print(f"Background delete error: {e}")
                await context.bot.send_message(
                    chat_id=telegram_id,
                    text="⚠️ *Delete failed* — please try again.",
                    parse_mode="Markdown"
                )

        asyncio.create_task(delete_in_background())
        return

    if data == "delete_cancel":
        await query.edit_message_text("❌ Cancelled. Nothing was deleted.")
        sessions.pop(telegram_id)
        return

    # ── CONFLICT callbacks ──
    if data.startswith("conflict_"):
        parts = data.split("_", 2)
        resolution = parts[1]   # replace / add / keep
        field = parts[2]

        session["resolved"][field] = resolution

        # Check if more conflicts remain
        remaining = [c for c in session["conflicts"] if c["field"] not in session["resolved"]]

        if remaining:
            next_conflict = remaining[0]
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("♻️ Replace", callback_data=f"conflict_replace_{next_conflict['field']}"),
                InlineKeyboardButton("➕ Add on", callback_data=f"conflict_add_{next_conflict['field']}"),
                InlineKeyboardButton("⏭️ Keep old", callback_data=f"conflict_keep_{next_conflict['field']}")
            ]])
            await query.edit_message_text(
                format_conflict(next_conflict),
                parse_mode="Markdown",
                reply_markup=keyboard
            )
            return

        # All conflicts resolved — show final confirmation
        confirmation = format_confirmation(
            session["parsed"],
            session["existing"],
            [],
            session["target_date"],
            session.get("resolved", {})
        )
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Save", callback_data="save_confirm"),
            InlineKeyboardButton("❌ Cancel", callback_data="save_cancel")
        ]])
        await query.edit_message_text(
            confirmation,
            parse_mode="Markdown",
            reply_markup=keyboard
        )
        return

    # ── SAVE callbacks ──
    if data == "save_confirm":
        # Instantly confirm to user
        await query.edit_message_text(
            "✅ *Saved!* Writing to your Google Sheet...",
            parse_mode="Markdown"
        )
        session_data = sessions.pop(telegram_id)

        # Write to sheet in background
        async def write_in_background():
            try:
                await asyncio.to_thread(
                    save_expense,
                    session_data["sheet_id"],
                    session_data["parsed"],
                    session_data["target_date"],
                    session_data.get("resolved", {})
                )
                last_actions[telegram_id] = {
                    "sheet_id": session_data["sheet_id"],
                    "target_date": session_data["target_date"],
                    "snapshot": session_data["existing"]
                }
                text = "✅ *Saved to your Google Sheet!*"
                usage = session_data.get("usage")
                if usage:
                    text += (
                        f"\n\n💡 _Tokens used: {usage['prompt']} prompt + "
                        f"{usage['completion']} completion = {usage['total']} total_"
                    )
                await query.edit_message_text(text, parse_mode="Markdown")
            except Exception as e:
                logger.error(f"Save failed for user {telegram_id}: {e}", exc_info=True)
                print(f"Background save error: {e}")
                await context.bot.send_message(
                    chat_id=telegram_id,
                    text=(
                        "⚠️ *Save failed* — your entry was not recorded.\n\n"
                        "Please try sending your expense again."
                    ),
                    parse_mode="Markdown"
                )

        import asyncio
        asyncio.create_task(write_in_background())
        return

    if data == "save_cancel":
        await query.edit_message_text("❌ Cancelled. Nothing was saved.")
        sessions.pop(telegram_id)
        return


# ── /guide ────────────────────────────────────────────────────────────────────

GUIDE_MENU_TEXT = (
    "📖 *Expense Bot Guide*\n"
    "📖 *使用指南*\n\n"
    "Select a topic to learn more:\n"
    "选择一个主题了解更多："
)

GUIDE_TOPICS = {
    "guide_log": (
        "💰 *Logging Expenses / 记录开销*\n\n"
        "Just type naturally — the bot understands!\n"
        "直接自然地输入，机器人会自动理解！\n\n"
        "*Examples / 例子:*\n"
        "• `lunch nasi lemak 8, dinner mamak 15`\n"
        "• `早餐麦当劳 12块`\n"
        "• `breakfast 6, lunch 10, dinner 20`\n"
        "• `吃了nasi lemak 8块，晚上mamak 15`\n\n"
        "Supported meals / 支持的餐食:\n"
        "🌅 Breakfast / 早餐\n"
        "☀️ Lunch / 午餐\n"
        "🌙 Dinner / 晚餐"
    ),
    "guide_date": (
        "📅 *Date Flexibility / 日期灵活性*\n\n"
        "You can log expenses for any day!\n"
        "你可以记录任何一天的开销！\n\n"
        "*Examples / 例子:*\n"
        "• `yesterday lunch 12` — logs to yesterday\n"
        "• `昨天忘记记了，午餐23块` — 记录到昨天\n"
        "• `tomorrow breakfast 8` — logs to tomorrow\n"
        "• `明天早餐预算8块` — 记录到明天\n\n"
        "Supported dates / 支持的日期:\n"
        "• today / 今天\n"
        "• yesterday / 昨天\n"
        "• tomorrow / 明天\n"
        "• last Monday / 上周一\n"
        "• specific date: `2026-05-20`"
    ),
    "guide_multi": (
        "📦 *Multiple Expenses / 多项开销*\n\n"
        "Log everything in one message!\n"
        "一条消息记录所有开销！\n\n"
        "*Examples / 例子:*\n"
        "• `breakfast 6, lunch nasi lemak 8, dinner mamak 15`\n"
        "• `早餐6块，午餐8块，晚餐15块`\n"
        "• `lunch 10, grab to work 12, bought gift 50`\n\n"
        "The bot will parse all items at once.\n"
        "机器人会一次性解析所有项目。"
    ),
    "guide_other": (
        "🧾 *Other Expenses / 其他开销*\n\n"
        "Any non-meal expense goes into Other!\n"
        "非餐食开销会自动归入其他类别！\n\n"
        "*Examples / 例子:*\n"
        "• `grab to work 12` → transport / 交通\n"
        "• `netflix 45` → subscription / 订阅\n"
        "• `gym 108` → health / 健康\n"
        "• `bought gift 50` → shopping / 购物\n"
        "• `grab 12, shopee 80` → both logged, total RM92\n\n"
        "Multiple others in one message are combined.\n"
        "多个其他开销会合并记录，显示明细。"
    ),
    "guide_query": (
        "🔍 *Querying Expenses / 查询开销*\n\n"
        "Ask the bot about your spending anytime!\n"
        "随时问机器人你的开销情况！\n\n"
        "*Examples / 例子:*\n"
        "• `how much today?`\n"
        "• `今天花了多少？`\n"
        "• `yesterday summary`\n"
        "• `昨天的开销`\n"
        "• `what did I spend last Monday?`\n\n"
        "The bot will show a full breakdown with total.\n"
        "机器人会显示完整明细和总额。"
    ),
    "guide_edit": (
        "✏️ *Editing Entries / 修改记录*\n\n"
        "Changed your mind? Just say so!\n"
        "改变主意了？直接说就好！\n\n"
        "*Examples / 例子:*\n"
        "• `change lunch to 12`\n"
        "• `把午餐改成12块`\n"
        "• `update dinner to 20`\n"
        "• `yesterday dinner was actually 25`\n\n"
        "If a conflict is detected, the bot will ask:\n"
        "如果检测到冲突，机器人会询问：\n"
        "♻️ Replace / 替换\n"
        "➕ Add on / 累加\n"
        "⏭️ Keep old / 保留原值"
    ),
    "guide_delete": (
        "🗑️ *Deleting Entries / 删除记录*\n\n"
        "Made a mistake? Delete it!\n"
        "记错了？删除就好！\n\n"
        "*Examples / 例子:*\n"
        "• `delete my lunch today`\n"
        "• `删除今天的午餐`\n"
        "• `remove breakfast yesterday`\n"
        "• `clear all my expenses today`\n"
        "• `清空今天所有记录`\n\n"
        "The bot always confirms before deleting.\n"
        "机器人删除前一定会先确认。"
    ),
}

def guide_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 Logging / 记录开销", callback_data="guide_log")],
        [InlineKeyboardButton("📅 Date Flexibility / 日期", callback_data="guide_date")],
        [InlineKeyboardButton("📦 Multiple Expenses / 多项开销", callback_data="guide_multi")],
        [InlineKeyboardButton("🧾 Other Expenses / 其他开销", callback_data="guide_other")],
        [InlineKeyboardButton("🔍 Querying / 查询", callback_data="guide_query")],
        [InlineKeyboardButton("✏️ Editing / 修改", callback_data="guide_edit")],
        [InlineKeyboardButton("🗑️ Deleting / 删除", callback_data="guide_delete")],
    ])

def back_to_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ Back to Menu / 返回菜单", callback_data="guide_menu")]
    ])

async def guide(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_approved(update.effective_user.id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    await update.message.reply_text(
        GUIDE_MENU_TEXT,
        parse_mode="Markdown",
        reply_markup=guide_menu_keyboard()
    )

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_TELEGRAM_ID:
        return

    uptime = llm.myt_now() - bot_start_time
    hours, remainder = divmod(int(uptime.total_seconds()), 3600)
    minutes, seconds = divmod(remainder, 60)

    users = get_all_users()
    approved_count = sum(1 for u in users.values() if u["approved"])
    pending_count = sum(1 for u in users.values() if not u["approved"])

    # Check error log size
    try:
        with open("logs/error.log") as f:
            error_lines = f.readlines()
        recent_errors = len([l for l in error_lines if l.strip()])
    except FileNotFoundError:
        recent_errors = 0

    if daily_tokens["date"] != llm.myt_now().date():
        daily_tokens.update({"date": llm.myt_now().date(), "prompt": 0, "completion": 0, "total": 0})

    await update.message.reply_text(
        f"🤖 *Bot Status*\n\n"
        f"⏱️ Uptime: {hours}h {minutes}m {seconds}s\n"
        f"📨 Messages today: {message_count}\n"
        f"👥 Approved users: {approved_count}\n"
        f"⏳ Pending users: {pending_count}\n"
        f"❌ Total errors logged: {recent_errors}\n"
        f"🧠 Current model: `{llm.LLM_MODEL}`\n"
        f"💡 Tokens used today: {daily_tokens['total']} "
        f"({daily_tokens['prompt']} prompt + {daily_tokens['completion']} completion)\n\n"
        f"🕐 Started: {bot_start_time.strftime('%Y-%m-%d %H:%M:%S')}",
        parse_mode="Markdown"
    )

async def undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    action = last_actions.pop(telegram_id, None)
    if not action:
        await update.message.reply_text("⚠️ Nothing to undo.")
        return
    try:
        await asyncio.to_thread(revert_expense, action["sheet_id"], action["target_date"], action["snapshot"])
    except Exception as e:
        logger.error(f"Undo failed for {telegram_id}: {e}", exc_info=True)
        last_actions[telegram_id] = action
        await update.message.reply_text("⚠️ Undo failed — please try again.")
        return
    await update.message.reply_text(f"↩️ Undone your last save for {date_label(action['target_date'])}.")


# ── Custom reminders ──────────────────────────────────────────────────────────

def _pretty(d: ddate) -> str:
    return f"{d.strftime('%B')} {d.day}"


def _set_reminder(telegram_id: int, description, date_str) -> str:
    """Shared by the LLM 'reminder' intent and /remind. Returns the reply text."""
    if not description or not date_str:
        return "⚠️ Please tell me *what* and *when*.\n请告诉我提醒内容和日期。\n例 / e.g. `/remind 2026-06-30 pay water bill`"
    try:
        target = ddate.fromisoformat(date_str)
    except ValueError:
        return "⚠️ Invalid date. Use YYYY-MM-DD.\n日期格式错误，请用 YYYY-MM-DD。"
    today = _myt_now().date()
    if target <= today:
        return "⚠️ That date is not in the future.\n该日期不是未来日期。"

    add_reminder(telegram_id, description, date_str)
    heads = [_pretty(target - timedelta(days=n)) for n in (3, 1) if target - timedelta(days=n) > today]
    when = " and ".join(heads) if heads else "as soon as it is due"
    return (
        f"✅ Reminder set: *{description}* on {_pretty(target)}\n"
        f"I'll remind you on {when}.\n\n"
        f"✅ 提醒已设置：*{description}*（{target.month}月{target.day}日）\n"
        f"我会提前提醒你。"
    )


async def remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /remind <YYYY-MM-DD> <description>\nExample: /remind 2026-06-30 pay water bill")
        return
    await update.message.reply_text(
        _set_reminder(telegram_id, " ".join(context.args[1:]), context.args[0]),
        parse_mode="Markdown"
    )


async def show_reminders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    today = _myt_now().date()
    # ponytail: filter expired here rather than purging — purging also flips the
    # notified flags, which would silently swallow reminders due today.
    items = [r for r in list_reminders(telegram_id) if ddate.fromisoformat(r["date"]) >= today]
    if not items:
        await update.message.reply_text("No reminders set. Use /remind to add one.\n还没有设置提醒。用 /remind 添加。")
        return
    lines = ["📋 Your Reminders / 你的提醒:\n"]
    for i, r in enumerate(items, 1):
        target = ddate.fromisoformat(r["date"])
        days = (target - today).days
        left = "today" if days == 0 else ("tomorrow" if days == 1 else f"in {days} days")
        lines.append(f"{i}. {r['description']} — {_pretty(target)} ({left})")
        heads = [_pretty(target - timedelta(days=n)) for n in (3, 1) if target - timedelta(days=n) > today]
        if heads:
            lines.append(f"   ⏰ Reminders: {', '.join(heads)}")
    await update.message.reply_text("\n".join(lines))


async def del_reminder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /delreminder <number>\nSee numbers with /listreminders")
        return
    if not delete_reminder(telegram_id, context.args[0]):
        await update.message.reply_text("⚠️ No reminder with that number.\n找不到该编号的提醒。")
        return
    await update.message.reply_text("✅ Reminder deleted. / 提醒已删除。")


WEEKDAY_NAMES_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAY_NAMES_ZH = ["一", "二", "三", "四", "五", "六", "日"]


def schedule_weekly_reminder_job(job_queue, telegram_id: int, reminder: dict):
    """(Re)schedule one recurring weekly-reminder job.

    We store weekdays using Python's convention (0=Mon..6=Sun), matching
    datetime.weekday() used everywhere else in this codebase (e.g.
    sheets.py's weekday_avg). PTB's job_queue.run_daily() switched to a
    different convention in v20 (0=Sun..6=Sat) — convert only at this call
    site, never store or display the PTB-flavoured numbering.
    """
    job_name = f"weekly_{telegram_id}_{reminder['id']}"
    for job in job_queue.get_jobs_by_name(job_name):
        job.schedule_removal()
    ptb_days = tuple((d + 1) % 7 for d in reminder["weekdays"])
    job_queue.run_daily(
        run_weekly_reminder,
        time=dtime(hour=reminder["hour_utc"], minute=reminder["minute_utc"]),
        days=ptb_days,
        data={"telegram_id": telegram_id, "message": reminder["message"]},
        name=job_name
    )


async def run_weekly_reminder(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    try:
        await context.bot.send_message(chat_id=data["telegram_id"], text=f"⏰ {data['message']}")
    except Exception as e:
        logger.error(f"Weekly reminder send failed for {data['telegram_id']}: {e}", exc_info=True)


def _set_weekly_reminder(telegram_id: int, description, weekdays, time_str, job_queue) -> str:
    """Shared by the LLM 'recurring_reminder' intent. Returns the reply text."""
    if not description or not weekdays or not time_str:
        return (
            "⚠️ Please tell me *what*, *which days*, and *what time*.\n"
            "请告诉我提醒内容、星期几和时间。\n"
            "例 / e.g. `星期一到五早上9点半提醒我交Parking fee`"
        )
    try:
        myt_h, myt_m = map(int, time_str.split(":"))
        assert 0 <= myt_h <= 23 and 0 <= myt_m <= 59
        weekdays = sorted(set(int(d) for d in weekdays))
        assert weekdays and all(0 <= d <= 6 for d in weekdays)
    except (ValueError, AssertionError, TypeError):
        return "⚠️ Invalid time or weekdays.\n时间或星期几格式错误。"

    utc_h = (myt_h - 8) % 24
    rid = add_weekly_reminder(telegram_id, description, weekdays, utc_h, myt_m)
    reminder = {"id": rid, "message": description, "weekdays": weekdays, "hour_utc": utc_h, "minute_utc": myt_m}
    schedule_weekly_reminder_job(job_queue, telegram_id, reminder)

    days_en = ", ".join(WEEKDAY_NAMES_EN[d] for d in weekdays)
    days_zh = "、".join(WEEKDAY_NAMES_ZH[d] for d in weekdays)
    period = "AM" if myt_h < 12 else "PM"
    display_hour = myt_h % 12 or 12
    return (
        f"✅ Weekly reminder set: *{description}*\n"
        f"Every {days_en} at {display_hour}:{myt_m:02d} {period} MYT\n\n"
        f"✅ 每周提醒已设置：*{description}*\n"
        f"每星期{days_zh} {myt_h:02d}:{myt_m:02d}（大马时间）"
    )


WEEKDAY_FULL_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WEEKDAY_FULL_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

# All maps use our storage convention: 0=Mon..6=Sun (matches datetime.weekday()).
_EN_DAY_MAP = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "weds": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
_ZH_DAY_MAP = {
    "周一": 0, "星期一": 0, "周二": 1, "星期二": 1, "周三": 2, "星期三": 2,
    "周四": 3, "星期四": 3, "周五": 4, "星期五": 4, "周六": 5, "星期六": 5,
    "周日": 6, "周天": 6, "星期日": 6, "星期天": 6,
}
_ZH_DIGIT_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_DAY_KEYWORDS = {
    "daily": list(range(7)), "everyday": list(range(7)),
    "每天": list(range(7)), "天天": list(range(7)),
    "weekdays": [0, 1, 2, 3, 4], "工作日": [0, 1, 2, 3, 4], "平日": [0, 1, 2, 3, 4],
    "weekends": [5, 6], "周末": [5, 6],
}


def parse_weekdays(text: str) -> list[int]:
    """Parse a days token ("mon-fri", "mon,wed,fri", "weekdays", "一二三四五", "工作日", ...)
    into a sorted list of ints using our 0=Mon..6=Sun convention. Returns [] if unrecognized."""
    text = text.strip()
    low = text.lower()

    if low in _DAY_KEYWORDS:
        return _DAY_KEYWORDS[low]

    # range, e.g. "mon-fri"
    if "-" in low and "," not in low:
        a, _, b = low.partition("-")
        a, b = _EN_DAY_MAP.get(a.strip()), _EN_DAY_MAP.get(b.strip())
        if a is not None and b is not None:
            days, d = [], a
            for _ in range(7):
                days.append(d)
                if d == b:
                    break
                d = (d + 1) % 7
            return days

    # comma list, e.g. "mon,wed,fri" or "周一,周三"
    if "," in text:
        out = [_EN_DAY_MAP.get(tok.strip().lower(), _ZH_DAY_MAP.get(tok.strip()))
               for tok in text.split(",")]
        out = [d for d in out if d is not None]
        if out:
            return sorted(set(out))

    if low in _EN_DAY_MAP:
        return [_EN_DAY_MAP[low]]

    if text in _ZH_DAY_MAP:
        return [_ZH_DAY_MAP[text]]

    # compact Chinese digits, e.g. "一二三四五"
    if text and all(ch in _ZH_DIGIT_MAP for ch in text):
        return sorted(set(_ZH_DIGIT_MAP[ch] for ch in text))

    return []


async def add_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return

    usage = (
        "Usage: /addweekly <HH:MM> <days> <description>\n"
        "Example: /addweekly 09:30 mon-fri parking fee\n"
        "Days: mon/tue/.../sun, mon-fri, mon,wed,fri, weekdays, weekends, daily, "
        "周一, 一二三四五, 工作日, 每天"
    )
    if len(context.args) < 3:
        await update.message.reply_text(usage)
        return

    time_str, days_str = context.args[0], context.args[1]
    description = " ".join(context.args[2:]).strip()

    if not re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", time_str):
        await update.message.reply_text("⚠️ Invalid time. Use HH:MM format, e.g. 09:30\n时间格式错误，请用 HH:MM，例如 09:30")
        return
    myt_h, myt_m = map(int, time_str.split(":"))

    weekdays = parse_weekdays(days_str)
    if not weekdays:
        await update.message.reply_text(f"⚠️ Couldn't understand days: '{days_str}'\n无法识别星期：'{days_str}'\n\n{usage}")
        return

    if not description:
        await update.message.reply_text(usage)
        return

    existing = list_weekly_reminders(telegram_id)
    if any(r["message"].strip().lower() == description.lower() for r in existing):
        await update.message.reply_text(
            f"⚠️ A weekly reminder for '{description}' already exists. Use /delweekly first.\n"
            f"已经存在同名的每周提醒 '{description}'，请先用 /delweekly 删除。"
        )
        return

    utc_h = (myt_h - 8) % 24
    rid = add_weekly_reminder(telegram_id, description, weekdays, utc_h, myt_m)
    reminder = {"id": rid, "message": description, "weekdays": weekdays, "hour_utc": utc_h, "minute_utc": myt_m}
    schedule_weekly_reminder_job(context.job_queue, telegram_id, reminder)

    days_en = ", ".join(WEEKDAY_FULL_EN[d] for d in weekdays)
    days_zh = "、".join(WEEKDAY_FULL_ZH[d] for d in weekdays)
    await update.message.reply_text(
        f"✅ Weekly reminder set!\n"
        f"📝 {description}\n"
        f"⏰ {myt_h:02d}:{myt_m:02d} MYT\n"
        f"📅 {days_en}\n\n"
        f"✅ 每周提醒已设置！\n"
        f"📝 {description}\n"
        f"⏰ {myt_h:02d}:{myt_m:02d} MYT\n"
        f"📅 {days_zh}"
    )


async def list_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    items = list_weekly_reminders(telegram_id)
    if not items:
        await update.message.reply_text("No weekly reminders set.\n还没有设置每周提醒。")
        return
    lines = ["📋 Your Weekly Reminders / 你的每周提醒:\n"]
    for i, r in enumerate(items, 1):
        myt_h = (r["hour_utc"] + 8) % 24
        days = ", ".join(WEEKDAY_NAMES_EN[d] for d in r["weekdays"])
        lines.append(f"{i}. {r['message']} — {days} {myt_h:02d}:{r['minute_utc']:02d} MYT")
    await update.message.reply_text("\n".join(lines))


async def del_weekly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /delweekly <number>\nSee numbers with /listweekly")
        return
    removed = delete_weekly_reminder(telegram_id, int(context.args[0]))
    if not removed:
        await update.message.reply_text("⚠️ No weekly reminder with that number.\n找不到该编号的每周提醒。")
        return
    for job in context.job_queue.get_jobs_by_name(f"weekly_{telegram_id}_{removed['id']}"):
        job.schedule_removal()
    await update.message.reply_text("✅ Weekly reminder deleted. / 每周提醒已删除。")


async def run_daily_reminders(context: ContextTypes.DEFAULT_TYPE):
    """One global job: lunar reminders for everyone + each user's own reminders."""
    today = _myt_now().date()
    approved = [int(uid) for uid, info in get_all_users().items() if info.get("approved")]
    outbox = check_lunar_reminders(today, approved) + check_and_fire_reminders(today)
    for telegram_id, text in outbox:
        try:
            await context.bot.send_message(chat_id=telegram_id, text=text)
        except Exception as e:
            logger.error(f"Reminder send failed for {telegram_id}: {e}", exc_info=True)


# ── Recurring expenses ────────────────────────────────────────────────────────

def _myt_now() -> dt:
    return llm.myt_now()  # single source of MYT truth (llm.py)


async def add_recurring(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    if len(context.args) < 3:
        await update.message.reply_text("Usage: /addrecurring <name> <amount> <day>\nExample: /addrecurring gym 108 1")
        return
    name = context.args[0]
    try:
        amount = float(context.args[1])
        day = int(context.args[2])
    except ValueError:
        await update.message.reply_text("⚠️ Amount must be a number and day must be an integer.")
        return
    if amount <= 0:
        await update.message.reply_text("⚠️ Amount must be positive.")
        return
    if not (1 <= day <= 28):
        await update.message.reply_text("⚠️ Day must be between 1 and 28 (to be safe for short months).")
        return
    if not add_item(telegram_id, name, amount, day):
        await update.message.reply_text(f"⚠️ A recurring item named '{name}' already exists.")
        return
    await update.message.reply_text(
        f"✅ Added: {name.capitalize()} RM{amount:.2f} on day {day} of every month"
    )


async def list_recurring(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    items = get_user_items(telegram_id)
    if not items:
        await update.message.reply_text("No recurring expenses set. Use /addrecurring to add one.")
        return
    lines = ["📋 Your Recurring Expenses:"]
    for i, item in enumerate(items, 1):
        lines.append(f"{i}. {item['name'].capitalize()} — RM{item['amount']:.2f} (day {item['day']})")
    utc_h, utc_m = map(int, get_log_time(telegram_id).split(":"))
    myt_hour = (utc_h + 8) % 24
    period = "AM" if myt_hour < 12 else "PM"
    display_hour = myt_hour % 12 or 12
    lines.append(f"⏰ Auto-logs at {display_hour}:{utc_m:02d} {period} MYT")
    await update.message.reply_text("\n".join(lines))


async def del_recurring(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /delrecurring <name>")
        return
    name = context.args[0]
    if not remove_item(telegram_id, name):
        await update.message.reply_text(f"⚠️ No recurring item named '{name}' found.")
        return
    await update.message.reply_text(f"✅ Removed: {name.capitalize()}")


def schedule_recurring_job(job_queue, telegram_id: int):
    """(Re)schedule the daily recurring-expense check for one user."""
    for job in job_queue.get_jobs_by_name(f"recurring_{telegram_id}"):
        job.schedule_removal()
    utc_h, utc_m = map(int, get_log_time(telegram_id).split(":"))
    job_queue.run_daily(
        run_recurring_check,
        time=dtime(hour=utc_h, minute=utc_m),
        data=telegram_id,
        name=f"recurring_{telegram_id}"
    )


async def set_recurring_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /setrecurringtime <HH:MM>\nExample: /setrecurringtime 09:00")
        return
    try:
        myt_h, myt_m = map(int, context.args[0].split(":"))
        assert 0 <= myt_h <= 23 and 0 <= myt_m <= 59
    except (ValueError, AssertionError):
        await update.message.reply_text("⚠️ Invalid time. Use HH:MM format, e.g. 09:00")
        return
    utc_h = (myt_h - 8) % 24
    set_log_time(telegram_id, f"{utc_h:02d}:{myt_m:02d}")
    schedule_recurring_job(context.job_queue, telegram_id)
    period = "AM" if myt_h < 12 else "PM"
    display_hour = myt_h % 12 or 12
    await update.message.reply_text(f"✅ Auto-log time set to {display_hour}:{myt_m:02d} {period} MYT")


async def run_recurring_check(context: ContextTypes.DEFAULT_TYPE):
    telegram_id = context.job.data
    user_info = get_user(telegram_id)
    if not user_info or not user_info.get("approved") or not user_info.get("sheet_id"):
        return

    today = _myt_now()
    today_day = today.day
    target_date = today.strftime("%Y-%m-%d")

    items = [item for item in get_user_items(telegram_id) if item["day"] == today_day]
    if not items:
        return

    remarks = ", ".join(f"{item['name']}({item['amount']})" for item in items)
    total_amount = round(sum(item["amount"] for item in items), 2)
    parsed = {"other": total_amount, "remarks": remarks}

    try:
        await asyncio.to_thread(save_expense, user_info["sheet_id"], parsed, target_date, {"other": "add"})
    except Exception as e:
        logger.error(f"Recurring auto-log failed for {telegram_id}: {e}", exc_info=True)
        return

    if len(items) == 1:
        item = items[0]
        text = f"✅ Auto-logged: {item['name']} RM{item['amount']:.2f}"
    else:
        lines = ["✅ Auto-logged today:"]
        lines += [f"• {item['name']}: RM{item['amount']:.2f}" for item in items]
        text = "\n".join(lines)

    await context.bot.send_message(chat_id=telegram_id, text=text)


# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    init_db()
    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("users", list_users))
    app.add_handler(CommandHandler("approve", approve))
    app.add_handler(CommandHandler("reject", reject))
    app.add_handler(CommandHandler("guide", guide))
    app.add_handler(CommandHandler("setsheet", set_sheet))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("addrecurring", add_recurring))
    app.add_handler(CommandHandler("listrecurring", list_recurring))
    app.add_handler(CommandHandler("delrecurring", del_recurring))
    app.add_handler(CommandHandler("setrecurringtime", set_recurring_time))
    app.add_handler(CommandHandler("model", model_command))
    app.add_handler(CommandHandler("undo", undo))
    app.add_handler(CommandHandler("remind", remind))
    app.add_handler(CommandHandler("listreminders", show_reminders))
    app.add_handler(CommandHandler("reminders", show_reminders))
    app.add_handler(CommandHandler("delreminder", del_reminder))
    app.add_handler(CommandHandler("addweekly", add_weekly))
    app.add_handler(CommandHandler("listweekly", list_weekly))
    app.add_handler(CommandHandler("delweekly", del_weekly))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(handle_callback))

    for uid, info in get_all_users().items():
        if info.get("approved"):
            schedule_recurring_job(app.job_queue, int(uid))

    for uid, items in load_all_weekly_reminders().items():
        for reminder in items:
            schedule_weekly_reminder_job(app.job_queue, int(uid), reminder)

    # Lunar + custom reminders: one global job at 01:00 UTC = 9am MYT.
    # ponytail: global rather than folded into the per-user recurring job — that one
    # is only scheduled for users with a linked sheet, and reminders don't need one.
    app.job_queue.run_daily(run_daily_reminders, time=dtime(hour=1), name="daily_reminders")

    print("🤖 Bot is running...")
    app.run_polling()