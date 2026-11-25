"""Admin and user-onboarding commands: /start /users /approve /reject /model /status."""
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from bot.common import admin_only, bot_start_time, daily_tokens, stats, pending_reminders
from bot.reminders import remember_pending, confirm_buttons
from bot.whatsapp import status_line
from bot.recurring import schedule_recurring_job
from config import ADMIN_TELEGRAM_ID
from core import llm, settings
from core.users import (
    is_approved, is_pending, add_pending_user,
    approve_user, reject_user, get_user, get_all_users, expense_summary
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    telegram_id = user.id

    if telegram_id == ADMIN_TELEGRAM_ID:
        if not is_approved(telegram_id):
            approve_user(telegram_id)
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


@admin_only
async def list_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    users = get_all_users()
    if not users:
        await update.message.reply_text("No users yet.")
        return
    lines = ["👥 *User List*\n"]
    for uid, info in users.items():
        status = "✅ Approved" if info["approved"] else "⏳ Pending"
        lines.append(f"{status}\n{info['full_name']} (@{info['username']})\nID: `{uid}`\n")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


@admin_only
async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
    await approve_and_welcome(context.bot, context.job_queue, target_id)
    await update.message.reply_text(f"✅ {user_info['full_name']} approved! They can start logging expenses now.")


async def approve_and_welcome(bot, job_queue, target_id: int):
    """Approve the person, start their monthly-bills job and welcome them. Used by /approve and by the website (task mailbox)."""
    approve_user(target_id)
    schedule_recurring_job(job_queue, target_id)       # their monthly auto-logged expenses (if they add any)
    await bot.send_message(
        chat_id=target_id,
        text=(
            "✅ Your access has been approved!\n\n"
            "Send me your expenses naturally, like:\n"
            "• `lunch nasi lemak 8, dinner mamak 15`\n"
            "• `吃了麦当劳 23块`"
        ),
        parse_mode="Markdown"
    )


async def _remove_user(bot, target_id: int, name: str, delete_expenses: bool) -> str:
    """Delete the user and tell them. Returns the message for the admin."""
    reject_user(target_id, delete_expenses=delete_expenses)
    try:
        await bot.send_message(chat_id=target_id, text="❌ Your access request was not approved.")
    except Exception:
        pass                      # the user may have blocked the bot; they are removed either way
    return f"❌ {name} rejected and removed."


@admin_only
async def reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /reject <telegram_id>")
        return
    target_id = int(context.args[0])
    user_info = get_user(target_id)
    if not user_info:
        await update.message.reply_text("User not found.")
        return
    days, total = expense_summary(target_id)
    if days:     # money history: never deleted without asking first
        token = remember_pending({"kind": "reject_user", "telegram_id": update.effective_user.id,
                                  "target_id": target_id, "name": user_info["full_name"]})
        await update.message.reply_text(
            f"⚠️ {user_info['full_name']} has {days} days of expenses (total RM {total:.2f}).\n"
            f"Removing this user will PERMANENTLY DELETE all of them.\n"
            f"删除这个用户会永久删除他的全部账目，要继续吗？",
            reply_markup=confirm_buttons("🗑️ Delete user + expenses", "usr_del", token, "usr_keep"))
        return
    await update.message.reply_text(await _remove_user(context.bot, target_id, user_info["full_name"], False))


async def handle_reject_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The two buttons under the /reject confirmation. Only the admin who asked can press them."""
    query = update.callback_query
    action, _, token = query.data.partition(":")
    pending = pending_reminders.get(token)
    if pending is None:
        await query.answer()
        await query.edit_message_text("⚠️ This confirmation has expired. Send /reject again.\n确认已过期，请重新发送 /reject。")
        return
    if pending["telegram_id"] != query.from_user.id:
        await query.answer("Only the admin can do this.", show_alert=True)
        return
    await query.answer()
    pending_reminders.pop(token, None)
    if action == "usr_keep":
        await query.edit_message_text("❌ Cancelled. Nothing was deleted.\n已取消，没有删除。")
        return
    try:
        text = await _remove_user(context.bot, pending["target_id"], pending["name"], True)
    except Exception as e:
        await query.edit_message_text(f"⚠️ Could not delete: {e}\n删除失败，数据没有被改动。")
        return
    await query.edit_message_text(text + "\nTheir expenses were deleted too.\n他的账目也已一并删除。")


def model_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(m, callback_data=f"model_select_{m}")] for m in settings.AVAILABLE_MODELS
    ])


@admin_only
async def model_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"🧠 Current model: `{llm.current_model()}`\n\nSelect a model to switch:",
        parse_mode="Markdown",
        reply_markup=model_keyboard()
    )


@admin_only
async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):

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
        f"📨 Messages today: {stats['messages']}\n"
        f"👥 Approved users: {approved_count}\n"
        f"⏳ Pending users: {pending_count}\n"
        f"❌ Total errors logged: {recent_errors}\n"
        f"🧠 Current model: `{llm.current_model()}`\n"
        f"💡 Tokens used today: {daily_tokens['total']} "
        f"({daily_tokens['prompt']} prompt + {daily_tokens['completion']} completion)\n"
        f"{await status_line()}\n\n"
        f"🕐 Started: {bot_start_time.strftime('%Y-%m-%d %H:%M:%S')}",
        parse_mode="Markdown"
    )
