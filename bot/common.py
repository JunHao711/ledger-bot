"""Shared by every Telegram handler module: logging, per-user state, stats, and the access-check decorators."""
import functools
import logging
import os

from config import ADMIN_TELEGRAM_ID
from core import llm
from core.users import is_approved

# ── Session store ─────────────────────────────────────────────────────────────
# { telegram_id: { "parsed", "sheet_id", "target_date", "existing", "conflicts", "resolved" } }
sessions = {}

# ── Undo store ────────────────────────────────────────────────────────────────
# { telegram_id: { "sheet_id", "target_date", "snapshot" } } — snapshot is the row
# data as it was *before* the last successful save, so /undo can restore it.
last_actions = {}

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

# ── Stats tracking ────────────────────────────────────────────────────────────
bot_start_time = llm.myt_now()
stats = {"messages": 0}  # a dict so other modules can change it (a plain int would be copied on import)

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


# ── Access checks ─────────────────────────────────────────────────────────────
# Put @approved_only (or @admin_only) above a handler instead of repeating the check inside it.

def approved_only(handler):
    @functools.wraps(handler)
    async def wrapper(update, context):
        if not is_approved(update.effective_user.id):
            await update.message.reply_text("⛔ You are not approved to use this bot.")
            return
        return await handler(update, context)
    return wrapper


def admin_only(handler):
    @functools.wraps(handler)
    async def wrapper(update, context):
        if update.effective_user.id != ADMIN_TELEGRAM_ID:
            return  # silently ignore everyone else
        return await handler(update, context)
    return wrapper
