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
from llm import parse_expense
from sheets import get_row_data, detect_conflicts, save_expense, delete_field, delete_row_data, create_user_sheet, get_month_summary
from parser import (
    format_confirmation, format_conflict, format_query_reply,
    format_delete_confirmation, format_nothing_found, has_any_expense,
    fmt_field, format_monthly_summary
)
import asyncio
import logging
import os
from datetime import datetime as dt

# ── Session store ─────────────────────────────────────────────────────────────
# { telegram_id: { "parsed", "sheet_id", "target_date", "existing", "conflicts", "resolved" } }
sessions = {}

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
bot_start_time = dt.now()
message_count = 0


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

    parsed = parse_expense(message)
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

    # ── MONTHLY QUERY ──
    if intent == "monthly_query":
        month = parsed.get("month") or dt.now().strftime("%Y-%m")
        processing_msg = await update.message.reply_text("📊 Analysing your monthly data... / 正在分析月度数据...")
        try:
            summary = get_month_summary(sheet_id, month)
            text = format_monthly_summary(summary)
            await processing_msg.edit_text(text, parse_mode="Markdown")
        except Exception as e:
            logger.error(f"Monthly summary error: {e}", exc_info=True)
            await processing_msg.edit_text("❌ Failed to load monthly summary. Please try again.")
        return

    # ── QUERY ──
    if intent == "query":
        existing = get_row_data(sheet_id, target_date)
        await update.message.reply_text(
            format_query_reply(existing, target_date),
            parse_mode="Markdown"
        )
        return

    # ── DELETE ──
    if intent == "delete":
        existing = get_row_data(sheet_id, target_date)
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

    existing = get_row_data(sheet_id, target_date)
    conflicts = detect_conflicts(parsed, existing)

    sessions[telegram_id] = {
        "intent": "log",
        "parsed": parsed,
        "sheet_id": sheet_id,
        "target_date": target_date,
        "existing": existing,
        "conflicts": conflicts,
        "resolved": {}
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

        from datetime import datetime, timedelta
        today = datetime.now().strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
        if target_date == today:
            date_label = "Today"
        elif target_date == yesterday:
            date_label = "Yesterday"
        elif target_date == tomorrow:
            date_label = "Tomorrow"
        else:
            date_label = target_date

        # Instant confirmation
        if scope == "row" or not field:
            await query.edit_message_text(f"🗑️ *Deleting all expenses for {date_label}...*", parse_mode="Markdown")
        else:
            await query.edit_message_text(f"🗑️ *Deleting {fmt_field(field)} for {date_label}...*", parse_mode="Markdown")

        # Delete in background
        async def delete_in_background():
            try:
                if scope == "row" or not field:
                    delete_row_data(sheet_id, target_date)
                    await query.edit_message_text(f"🗑️ *Deleted all expenses for {date_label}.*", parse_mode="Markdown")
                else:
                    delete_field(sheet_id, target_date, field)
                    await query.edit_message_text(f"🗑️ *Deleted {fmt_field(field)} for {date_label}.*", parse_mode="Markdown")
            except Exception as e:
                print(f"Background delete error: {e}")
                await context.bot.send_message(
                    chat_id=telegram_id,
                    text="⚠️ *Delete failed* — please try again.",
                    parse_mode="Markdown"
                )

        import asyncio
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
                save_expense(
                    session_data["sheet_id"],
                    session_data["parsed"],
                    session_data["target_date"],
                    session_data.get("resolved", {})
                )
                await query.edit_message_text("✅ *Saved to your Google Sheet!*", parse_mode="Markdown")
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

    uptime = dt.now() - bot_start_time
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

    await update.message.reply_text(
        f"🤖 *Bot Status*\n\n"
        f"⏱️ Uptime: {hours}h {minutes}m {seconds}s\n"
        f"📨 Messages today: {message_count}\n"
        f"👥 Approved users: {approved_count}\n"
        f"⏳ Pending users: {pending_count}\n"
        f"❌ Total errors logged: {recent_errors}\n\n"
        f"🕐 Started: {bot_start_time.strftime('%Y-%m-%d %H:%M:%S')}",
        parse_mode="Markdown"
    )

# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("users", list_users))
    app.add_handler(CommandHandler("approve", approve))
    app.add_handler(CommandHandler("reject", reject))
    app.add_handler(CommandHandler("guide", guide))
    app.add_handler(CommandHandler("setsheet", set_sheet))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(handle_callback))

    print("🤖 Bot is running...")
    app.run_polling()