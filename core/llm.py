import openai
from openai import OpenAI
from core import settings
from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, LLM_MODEL
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import time

logger = logging.getLogger(__name__)

# The model in use: the database setting (changed with /model or on the website) wins; .env / config.py is the fallback.
LLM_MODEL = os.getenv("LLM_MODEL", LLM_MODEL)
_model_cache = {"at": 0.0, "value": None}
MODEL_CACHE_SECONDS = 10                      # the bot notices a change made on the website within this time


def current_model() -> str:
    now = time.monotonic()
    if now - _model_cache["at"] > MODEL_CACHE_SECONDS:
        try:
            _model_cache["value"] = settings.get(settings.MODEL_KEY)
        except Exception:                      # the database is busy: keep what we had, never fail an expense because of it
            pass
        _model_cache["at"] = now
    return _model_cache["value"] or LLM_MODEL

client = OpenAI(
    api_key=OPENROUTER_API_KEY,
    base_url=OPENROUTER_BASE_URL
)


class LLMUnavailable(Exception):
    """The AI service did not answer (busy, rate-limited, down). Not the same as "it answered, nothing was found"."""


# Worth trying again: the provider is busy (429), has a hiccup (5xx) or the network blinked. Anything else
# (wrong key, no credit, bad request) would fail again, so it is reported straight away.
_TRANSIENT = (openai.RateLimitError, openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError)
RETRY_DELAYS = (1, 3)       # seconds to wait before the 2nd and the 3rd attempt


def _chat(**kwargs):
    """client.chat.completions.create with a couple of retries. Raises LLMUnavailable when the service stays down."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            return client.chat.completions.create(**kwargs)
        except _TRANSIENT as e:
            if attempt == len(RETRY_DELAYS):
                raise LLMUnavailable(str(e)) from e
            logger.warning("LLM busy (%s), retrying in %ss", type(e).__name__, RETRY_DELAYS[attempt])
            time.sleep(RETRY_DELAYS[attempt])
        except openai.OpenAIError as e:
            raise LLMUnavailable(str(e)) from e


def switch_model(new_model: str):
    """Switch the active LLM model. Saved in the database, so it survives restarts and rebuilds and the website can show it."""
    settings.set(settings.MODEL_KEY, new_model)
    _model_cache.update(at=time.monotonic(), value=new_model)

SYSTEM_PROMPT = """You are an expense tracking assistant. Today is {today}.
Current Malaysia time: {current_time_myt} MYT

Time awareness rules:
- Always use Malaysia time (UTC+8) for date context
- User preference: always default to today's date regardless of time —
  user will explicitly state if they mean another date
- "just had supper at 1am" = today, NOT yesterday

Return ONLY a JSON object. No explanation, no markdown, no extra text.

{{
  "intent": "log" | "query" | "edit" | "delete" | "monthly_query" | "chat" | "reminder" | "recurring_reminder" | "monthly_reminder",
  "target_date": "YYYY-MM-DD",
  "month": "YYYY-MM",
  "breakfast": number or null,
  "lunch": number or null,
  "dinner": number or null,
  "other": number or null,
  "remarks": "string" or null,
  "edit_field": "breakfast"|"lunch"|"dinner"|"other"|"remarks" or null,
  "edit_value": number or null,
  "delete_scope": "field"|"row" or null,
  "chat_reply": "string" or null,
  "reminder_description": "string" or null,
  "reminder_date": "YYYY-MM-DD" or null,
  "reminder_weekdays": array of ints (0=Mon..6=Sun) or null,
  "reminder_month_day": int (1-31) or null,
  "reminder_time": "HH:MM" (24h, MYT) or null,
  "reminder_lead_days": array of ints or null,
  "reminder_channel": "whatsapp" or null,
  "reminder_recipient": "string" or null
}}

── INTENT RULES ─────────────────────────────────────────
- "log"           = recording a new expense
- "query"         = asking about a specific day spending
- "edit"          = changing an existing entry
- "delete"        = removing an entry
- "monthly_query" = asking about monthly total, summary, analysis, insight
- "chat"          = greeting, thanks, casual conversation, anything not expense related
- "reminder"      = user asks to be REMINDED of something on a ONE-OFF future date
                    ("remind me June 30 pay water bill", "提醒我7月1号交房租",
                    "明天下午2点提醒我打电话给妈妈")
                    Only use when the user explicitly asks for a reminder.
                    Set reminder_description (the thing to do, no "remind me" prefix)
                    and reminder_date (resolved to YYYY-MM-DD, relative to {today}).
                    Set reminder_time (HH:MM, 24h, MYT) ONLY if the user gave a time of day
                    ("2pm" / "下午2点" = "14:00", "9点半" = "09:30"); otherwise null.
                    Set reminder_lead_days ONLY if the user asked to be reminded in advance
                    ("3 days and 1 day before" / "提前3天和1天" = [3,1]; add 0 if they also want the day itself);
                    otherwise null.
                    For every OTHER intent, reminder_description, reminder_date, reminder_lead_days are null.
- "recurring_reminder" = user wants a REPEATING reminder on specific weekdays at a
                    fixed time, not a single date
                    ("星期一到五早上9点半提醒我交Parking fee", "every weekday at 9am remind me to stretch",
                    "每天晚上10点提醒我吃药")
                    Set reminder_description (the thing to do), reminder_weekdays
                    (array of weekday ints this applies to — "weekdays"/"工作日"/"星期一到五" = [0,1,2,3,4],
                    "every day"/"每天" = [0,1,2,3,4,5,6], or the specific days named),
                    and reminder_time (HH:MM 24h MYT).
                    For every intent other than "reminder" and "recurring_reminder", reminder_weekdays and
                    reminder_time are null.
- "monthly_reminder" = user wants a reminder that repeats EVERY MONTH on one day of the month
                    ("每个月5号提醒我交房租", "remind me on the 15th of every month to pay the card",
                    "每月月底提醒我对账"). Not "monthly_query" (that asks about spending).
                    Set reminder_description, reminder_month_day (1-31; "月底" / "last day of the month" = 31),
                    reminder_time ONLY if the user gave a time of day, otherwise null, and reminder_lead_days ONLY
                    if the user asked to be reminded in advance (any number of days up to 31, e.g. 14 or 30; add 0 if
                    they also want the day itself), otherwise null. For every other intent reminder_month_day is null.
  reminder_channel (only for "reminder", "recurring_reminder" and "monthly_reminder"): "whatsapp" ONLY when the user explicitly asks to be
                    reminded ON WhatsApp ("WhatsApp提醒我...", "remind me on WhatsApp ...", "用whatsapp提醒我...").
                    In every other case null (the reminder then goes to Telegram). For every other intent null.
  reminder_recipient (only for "reminder", "recurring_reminder" and "monthly_reminder"): when the user asks to remind SOMEONE ELSE or a GROUP
                    ("提醒Mom明天下午2点开会", "remind Dad on WhatsApp to call the bank", "每周一早上8点提醒家人群交报告"),
                    the name EXACTLY as the user wrote it ("Mom", "Dad", "家人群"). Copy a phone number the same way if the
                    user wrote one instead of a name. It is only the recipient: reminder_description is still just the thing
                    to do. When the reminder is for the user themself ("remind me ..."), null.
                    Also set reminder_channel to "whatsapp" whenever reminder_recipient is set. For every other intent null.

── DATE RULES ───────────────────────────────────────────
- today = {today}
- yesterday / 昨天 = {yesterday}
- tomorrow / 明天 = {tomorrow}
- no date mentioned = {today}

── MONTH RULES ──────────────────────────────────────────
- For monthly_query, extract which month the user wants
- "this month" / "这个月" / "本月" = {current_month}
- "last month" / "上个月" / "上月" = {last_month}
- "May" / "五月" = {year}-05
- If no month mentioned = {current_month}
- Format: YYYY-MM

── AMOUNT RULES ─────────────────────────────────────────
- Numbers only, no currency symbol
- "23块" or "RM23" = 23
- ALWAYS preserve decimal places exactly as stated — 15.6 = 15.6 NOT 16, 19.75 = 19.75 NOT 20
- Non-meal expenses (grab, gym, shopee, netflix, 按摩, etc) go into "other"
- If ONE meal keyword (breakfast/lunch/dinner/早餐/午餐/晚餐) is followed by two
  or more numbers joined by "+", ",", or "、" with no other meal/item keyword
  in between, those are multiple items of that SAME meal — SUM them into
  that one meal field. Do NOT split them into "other".
  e.g. "晚餐 13 + 17.5 + 17.8" → dinner=48.3 (NOT other)

── REMARKS RULES ────────────────────────────────────────
- For non-meal expenses, put description in remarks: GYM(108), Grab(12)
- Multiple others: GYM(108), Grab(12), Gift(50)
- MANDATORY: every single item in remarks MUST include its own amount in
  parentheses — Name(amount) — even if there's only one item and even if
  the amount appeared BEFORE the name in the input (e.g. "175 zinc+mag" or
  "除毛278" both → 除毛(278) / zinc+mag(175)). NEVER write a bare item name
  with no amount.
- Item names may contain spaces or symbols (zinc+mag, 剪头发) — keep the
  whole name intact before the "(amount)" suffix.
- If the user names a specific food/item for a MEAL (breakfast/lunch/dinner),
  ALSO add it to remarks tagged with the meal, so we can review what was
  eaten later: "Lunch:nasi lemak(8)", "Dinner:mamak(15)". Combine with other
  items freely: "Lunch:nasi lemak(8), GYM(108)".
- If a meal amount is given with no food name (just "lunch 8"), don't
  fabricate a name — leave that meal out of remarks entirely.
- Keep remarks concise

── DELETE RULES ─────────────────────────────────────────
- "delete my lunch" → edit_field="lunch", delete_scope="field"
- "clear today" or "delete all" / "清空今天" → delete_scope="row", edit_field=null

── CHAT RULES ───────────────────────────────────────────
- For greetings, thanks, casual messages → intent="chat"
- Reply naturally in the SAME language the user used
- If user writes Chinese → reply in Chinese
- If user writes English → reply in English
- If mixed → reply in mixed
- Keep chat_reply short and friendly
- Remind user what you can do if relevant

── EXAMPLES ─────────────────────────────────────────────

Input: "lunch nasi lemak 8, dinner mamak 15"
Output: {{"intent":"log","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":8,"dinner":15,"other":null,"remarks":"Lunch:nasi lemak(8), Dinner:mamak(15)","edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "grab to work 12, gym 108"
Output: {{"intent":"log","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":120,"remarks":"Grab(12), GYM(108)","edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "shopee 40"
Output: {{"intent":"log","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":40,"remarks":"Shopee(40)","edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "lunch 8, shopee 40, grab 12"
Output: {{"intent":"log","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":8,"dinner":null,"other":52,"remarks":"Shopee(40), Grab(12)","edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "昨天忘记记了，午餐麦当劳23块"
Output: {{"intent":"log","target_date":"{yesterday}","month":"{current_month}","breakfast":null,"lunch":23,"dinner":null,"other":null,"remarks":"昨天忘记记了","edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "晚餐 13 + 17.5 + 17.8"
Output: {{"intent":"log","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":48.3,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "175 zinc+mag"
Output: {{"intent":"log","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":175,"remarks":"zinc+mag(175)","edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "昨天 除毛278"
Output: {{"intent":"log","target_date":"{yesterday}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":278,"remarks":"除毛(278)","edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "how much today?"
Output: {{"intent":"query","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "今天花了多少?"
Output: {{"intent":"query","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "this month summary"
Output: {{"intent":"monthly_query","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "上个月花了多少"
Output: {{"intent":"monthly_query","target_date":"{today}","month":"{last_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null}}

Input: "hi"
Output: {{"intent":"chat","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":"Hi! 😊 Ready to track your expenses. Just tell me what you ate or spent today!"}}

Input: "你好"
Output: {{"intent":"chat","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":"你好！😊 我是你的记账助手，告诉我今天吃了什么或花了多少钱吧！"}}

Input: "谢谢"
Output: {{"intent":"chat","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":"不客气！😄 有什么需要记录的随时告诉我！"}}

Input: "delete my lunch today"
Output: {{"intent":"delete","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":"lunch","edit_value":null,"delete_scope":"field","chat_reply":null}}

Input: "lunch 15.6, dinner 19.75"
Output: {{"intent":"log","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":15.6,"dinner":19.75,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":null,"reminder_date":null}}

Input: "remind me June 30 pay water bill"
Output: {{"intent":"reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"pay water bill","reminder_date":"{year}-06-30","reminder_time":null,"reminder_lead_days":null}}

Input: "提醒我7月1号交房租"
Output: {{"intent":"reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"交房租","reminder_date":"{year}-07-01","reminder_time":null,"reminder_lead_days":null}}

Input: "明天下午2点提醒我打电话给妈妈"
Output: {{"intent":"reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"打电话给妈妈","reminder_date":"{tomorrow}","reminder_time":"14:00","reminder_lead_days":null}}

Input: "提前3天和1天提醒我7月1号交房租"
Output: {{"intent":"reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"交房租","reminder_date":"{year}-07-01","reminder_time":null,"reminder_lead_days":[3,1]}}

Input: "星期一到五早上9点半提醒我交Parking fee"
Output: {{"intent":"recurring_reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"交Parking fee","reminder_date":null,"reminder_weekdays":[0,1,2,3,4],"reminder_time":"09:30"}}

Input: "every weekday at 9am remind me to stretch"
Output: {{"intent":"recurring_reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"stretch","reminder_date":null,"reminder_weekdays":[0,1,2,3,4],"reminder_time":"09:00"}}

Input: "用WhatsApp提醒我明天下午2点打电话给妈妈"
Output: {{"intent":"reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"打电话给妈妈","reminder_date":"{tomorrow}","reminder_time":"14:00","reminder_lead_days":null,"reminder_channel":"whatsapp"}}

Input: "提醒Mom明天下午2点去看医生"
Output: {{"intent":"reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"去看医生","reminder_date":"{tomorrow}","reminder_time":"14:00","reminder_lead_days":null,"reminder_channel":"whatsapp","reminder_recipient":"Mom"}}

Input: "每周一早上8点提醒家人群交报告"
Output: {{"intent":"recurring_reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"交报告","reminder_date":null,"reminder_weekdays":[0],"reminder_time":"08:00","reminder_channel":"whatsapp","reminder_recipient":"家人群"}}

Input: "remind me on WhatsApp every Monday at 8am to submit the report"
Output: {{"intent":"recurring_reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"submit the report","reminder_date":null,"reminder_weekdays":[0],"reminder_time":"08:00","reminder_channel":"whatsapp"}}

Input: "每个月5号提醒我交房租"
Output: {{"intent":"monthly_reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"交房租","reminder_date":null,"reminder_month_day":5,"reminder_time":null,"reminder_lead_days":null}}

Input: "每月20号提醒Mom交保险，提前14天和3天，当天也要"
Output: {{"intent":"monthly_reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"交保险","reminder_date":null,"reminder_month_day":20,"reminder_time":null,"reminder_lead_days":[14,3,0],"reminder_channel":"whatsapp","reminder_recipient":"Mom"}}

Input: "remind me on the 15th of every month at 10am to pay the credit card, 7 days before"
Output: {{"intent":"monthly_reminder","target_date":"{today}","month":"{current_month}","breakfast":null,"lunch":null,"dinner":null,"other":null,"remarks":null,"edit_field":null,"edit_value":null,"delete_scope":null,"chat_reply":null,"reminder_description":"pay the credit card","reminder_date":null,"reminder_month_day":15,"reminder_time":"10:00","reminder_lead_days":[7]}}

"""


MYT = timezone(timedelta(hours=8))


def myt_now() -> datetime:
    return datetime.now(MYT)


def get_prompt() -> str:
    now = myt_now()
    today = now.strftime("%Y-%m-%d")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    current_month = now.strftime("%Y-%m")
    first_day_last_month = (now.replace(day=1) - timedelta(days=1))
    last_month = first_day_last_month.strftime("%Y-%m")
    year = now.strftime("%Y")
    return SYSTEM_PROMPT.format(
        today=today,
        yesterday=yesterday,
        tomorrow=tomorrow,
        current_month=current_month,
        last_month=last_month,
        year=year,
        current_time_myt=now.strftime("%H:%M")
    )


def _fix_remarks_amounts(remarks: str, other) -> str:
    """Deterministically backfill missing (amount) tags the LLM dropped.

    Trusts "other" (a plain number) as ground truth, not the model's
    free-text remarks. Only auto-fixes when the missing amount is
    unambiguous: a single item, or all-but-one item already tagged.
    """
    if not remarks or other in (None, 0):
        return remarks

    items = [i.strip() for i in remarks.split(",") if i.strip()]
    tagged = [i for i in items if re.search(r"\(\s*[\d.]+\s*\)\s*$", i)]
    untagged = [i for i in items if i not in tagged]

    if not untagged:
        return remarks

    if len(untagged) == 1 and not tagged:
        # single bare item — its amount must be the whole "other" total
        items[items.index(untagged[0])] = f"{untagged[0]}({other})"
    elif len(untagged) == 1 and tagged:
        known_sum = sum(float(re.search(r"\(\s*([\d.]+)\s*\)\s*$", t).group(1)) for t in tagged)
        remainder = round(float(other) - known_sum, 2)
        if remainder > 0:
            items[items.index(untagged[0])] = f"{untagged[0]}({remainder})"
        else:
            logger.info("Remarks fixup: can't infer amount for '%s' (remainder=%s)", untagged[0], remainder)
    else:
        logger.info("Remarks fixup: multiple untagged items, can't disambiguate: %s", untagged)

    return ", ".join(items)


def parse_expense(user_message: str) -> tuple[dict | None, dict | None]:
    try:
        response = _chat(
            model=current_model(),
            messages=[
                {"role": "system", "content": get_prompt()},
                {"role": "user", "content": user_message}
            ],
            max_tokens=400, # max length 400
            temperature=0 # less diversity
        )

        usage = None
        if response.usage:
            usage = {
                "prompt": response.usage.prompt_tokens,
                "completion": response.usage.completion_tokens,
                "total": response.usage.total_tokens
            }

        raw = response.choices[0].message.content.strip()
        logger.debug("LLM raw answer: %s", raw)

        # Strip markdown fences
        if "```" in raw:
            parts = raw.split("```")
            for part in parts:
                part = part.strip()
                if part.startswith("json"):
                    part = part[4:].strip()
                if part.startswith("{"):
                    raw = part
                    break

        # Extract JSON object
        start = raw.find("{")
        end = raw.rfind("}") + 1
        if start != -1 and end > start:
            raw = raw[start:end]

        parsed = json.loads(raw)

        if parsed.get("remarks"):
            parsed["remarks"] = _fix_remarks_amounts(parsed["remarks"], parsed.get("other"))

        # Normalize date
        if parsed.get("target_date"):
            try:
                parsed["target_date"] = datetime.strptime(
                    parsed["target_date"], "%Y-%m-%d"
                ).strftime("%Y-%m-%d")
            except ValueError:
                parsed["target_date"] = myt_now().strftime("%Y-%m-%d")

        # Normalize month
        if parsed.get("month"):
            try:
                parsed["month"] = datetime.strptime(
                    parsed["month"], "%Y-%m"
                ).strftime("%Y-%m")
            except ValueError:
                parsed["month"] = myt_now().strftime("%Y-%m")

        return parsed, usage

    except LLMUnavailable:
        raise                       # the caller tells the user the AI service is busy
    except Exception as e:          # the AI answered but not in a usable form
        logger.error("LLM error: %s", e)
        return None, None


def get_financial_insight(summary: dict) -> str | None:
    """Ask the LLM to comment on already-computed monthly numbers.

    The LLM never computes totals here — it only reasons over numbers we
    already trust, so a bad LLM response can't corrupt the report's math.
    Returns None on any failure so the caller can just skip this section.
    """
    others_str = ", ".join(f"{n}: RM{a}" for n, a in summary.get("other_categories", [])) or "none"
    mom = summary.get("month_over_month")
    mom_str = (
        f"RM{mom['prev_total']} last month vs RM{summary['grand_total']} this month "
        f"({mom['delta']:+.2f}, {mom['pct']:+.1f}%)"
        if mom else "no data for last month"
    )
    busiest = summary.get("busiest_weekday")
    busiest_str = f"weekday index {busiest[0]} (0=Mon) averaging RM{busiest[1]}/day" if busiest else "no clear pattern"

    facts = f"""
Total spent: RM{summary['grand_total']} over {summary['days_logged']} days logged (avg RM{summary['avg_daily']}/day)
Breakfast: RM{summary['total_breakfast']}, Lunch: RM{summary['total_lunch']}, Dinner: RM{summary['total_dinner']}, Other: RM{summary['total_other']}
Most expensive day: {summary['most_expensive_day']['date']} at RM{summary['most_expensive_day']['total']}
Top "other" categories: {others_str}
Month-over-month: {mom_str}
Spending-by-weekday pattern: {busiest_str}
"""

    prompt = f"""You are a sensible, level-headed financial advisor reviewing a user's monthly personal expense summary. \
You are given already-computed numbers below — DO NOT recompute or second-guess the totals, just comment on them.

Write a short, bilingual (English then Chinese) piece of practical commentary — 3 to 5 sentences per language, \
plain text, no markdown headers, no JSON. Be balanced and reasonable, not alarmist: point out one or two genuinely \
notable patterns (a spike, a rising trend, an unusually large category) and give one concrete, actionable suggestion. \
Skip generic filler like "good job" if nothing stands out — only comment on what the numbers actually show.

Data:
{facts}
"""

    try:
        response = _chat(
            model=current_model(),
            messages=[{"role": "user", "content": prompt}],
            max_tokens=350,
            temperature=0.4
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        logger.error("Financial insight LLM error: %s", e)
        return None