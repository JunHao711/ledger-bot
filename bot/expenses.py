"""Everything about logging, querying, editing, deleting and undoing expenses: the chat handler, the button handler, /undo."""
import asyncio
import logging

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from bot.common import approved_only, last_actions, sessions, stats, track_token_usage
from bot.formatting import (
    format_confirmation, format_conflict, format_query_reply,
    format_delete_confirmation, format_nothing_found, has_any_expense,
    fmt_field, format_monthly_summary, date_label
)
from bot.guide import GUIDE_MENU_TEXT, GUIDE_TOPICS, guide_menu_keyboard, back_to_menu_keyboard
from bot.reminders import set_reminder, set_weekly_reminder
from config import ADMIN_TELEGRAM_ID
from core import expense_store as store
from core import llm
from core.llm import parse_expense, switch_model
from core.users import is_approved, get_user

logger = logging.getLogger(__name__)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    telegram_id = user.id
    stats["messages"] += 1

    # get your ID and check if approved user in db
    if not is_approved(telegram_id):
        await update.message.reply_text("⛔ You are not approved to use this bot.")
        return

    # get your google sheets
    user_info = get_user(telegram_id)
    sheet_id = user_info.get("sheet_id")

    if not sheet_id:
        await update.message.reply_text("⚠️ Your sheet is not linked yet. Please contact the admin.")
        return

    message = update.message.text
    await update.message.reply_text("🔍 Parsing your message...")

    parsed, usage = await asyncio.to_thread(parse_expense, message) # parse_expense: pass your msg to LLM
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
            set_reminder(telegram_id, parsed.get("reminder_description"),
                          parsed.get("reminder_date")),
            parse_mode="Markdown"
        )
        return

    # ── RECURRING (WEEKLY) REMINDER ──
    if intent == "recurring_reminder":
        await update.message.reply_text(
            set_weekly_reminder(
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
            summary = await asyncio.to_thread(store.month_summary, sheet_id, month)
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
        existing = await asyncio.to_thread(store.get_day, sheet_id, target_date)
        await update.message.reply_text(
            format_query_reply(existing, target_date),
            parse_mode="Markdown"
        )
        return

    # ── DELETE ──
    if intent == "delete":
        existing = await asyncio.to_thread(store.get_day, sheet_id, target_date)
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

    existing = await asyncio.to_thread(store.get_day, sheet_id, target_date)
    conflicts = store.detect_conflicts(parsed, existing)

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
                    await asyncio.to_thread(store.delete_day, sheet_id, target_date)
                    await query.edit_message_text(f"🗑️ *Deleted all expenses for {day_label}.*", parse_mode="Markdown")
                else:
                    await asyncio.to_thread(store.delete_field, sheet_id, target_date, field)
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
                    store.save_day,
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

        asyncio.create_task(write_in_background())
        return

    if data == "save_cancel":
        await query.edit_message_text("❌ Cancelled. Nothing was saved.")
        sessions.pop(telegram_id)
        return


@approved_only
async def undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    telegram_id = update.effective_user.id
    action = last_actions.pop(telegram_id, None)
    if not action:
        await update.message.reply_text("⚠️ Nothing to undo.")
        return
    try:
        await asyncio.to_thread(store.revert_day, action["sheet_id"], action["target_date"], action["snapshot"])
    except Exception as e:
        logger.error(f"Undo failed for {telegram_id}: {e}", exc_info=True)
        last_actions[telegram_id] = action
        await update.message.reply_text("⚠️ Undo failed — please try again.")
        return
    await update.message.reply_text(f"↩️ Undone your last save for {date_label(action['target_date'])}.")
