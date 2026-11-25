"""The bot's side of the mailbox from the website (core/bot_tasks.py): every few seconds do what the website asked for and
that only the bot can do (it owns the Telegram connection and the scheduled jobs), then write down a heartbeat so the website
can show that the bot is alive."""
import asyncio
import json
import logging
from datetime import datetime, timezone

from bot.admin import _remove_user, approve_and_welcome
from bot.common import bot_start_time, daily_tokens, stats
from bot.recurring import schedule_recurring_job
from core import bot_tasks, llm, settings
from core.users import get_user

logger = logging.getLogger(__name__)
EVERY = 10          # seconds between looks at the mailbox (set in main.py)


async def _do(context, task: dict):
    payload = task["payload"]
    target = int(payload["telegram_id"])
    if task["kind"] == "approve":
        if not get_user(target):
            raise RuntimeError("that user no longer exists")
        await approve_and_welcome(context.bot, context.job_queue, target)
    elif task["kind"] == "reject":
        user = get_user(target)
        if not user:
            raise RuntimeError("that user no longer exists")
        await _remove_user(context.bot, target, user["full_name"], bool(payload.get("delete_expenses")))
    elif task["kind"] == "reschedule_recurring":
        schedule_recurring_job(context.job_queue, target)


def heartbeat_text() -> str:
    today = llm.myt_now().date()
    tokens = daily_tokens["total"] if daily_tokens["date"] == today else 0
    return json.dumps({"started_at": bot_start_time.astimezone(timezone.utc).isoformat(),
                       "seen_at": datetime.now(timezone.utc).isoformat(),
                       "messages": stats["messages"], "tokens": tokens, "model": llm.current_model()})


async def run_bot_tasks(context):
    """Scheduled job. Never raises: one bad task is recorded as failed and the rest still run."""
    try:
        for task in await asyncio.to_thread(bot_tasks.claim, 10):
            try:
                await _do(context, task)
                await asyncio.to_thread(bot_tasks.finish, task["id"])
            except Exception as e:
                logger.error("Website task %s failed", task["id"], exc_info=True)
                await asyncio.to_thread(bot_tasks.finish, task["id"], f"{type(e).__name__}: {e}")
        await asyncio.to_thread(settings.set, settings.BOT_STATUS_KEY, heartbeat_text())
    except Exception:
        logger.error("Website task check failed", exc_info=True)
