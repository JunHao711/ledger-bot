"""Settings that live in the database (table app_settings), so the bot and the website see the same values and a restart or
rebuild never loses them. Deliberately tiny and without any AI or Telegram import: the website uses it too."""
from core.database import db_cursor

# The models offered in /model (Telegram) and on the website. The website also accepts any other OpenRouter model name.
AVAILABLE_MODELS = [
    "deepseek/deepseek-v4-flash",
    "google/gemini-2.5-flash-lite",
]
MODEL_KEY = "llm_model"
BOT_STATUS_KEY = "bot_status"


def get(key: str, default=None):
    with db_cursor() as cur:
        cur.execute("SELECT value FROM app_settings WHERE key = %s", (key,))
        row = cur.fetchone()
        return row[0] if row else default


def set(key: str, value: str) -> None:           # (the name hides the built-in inside this module only)
    with db_cursor(commit=True) as cur:
        cur.execute("INSERT INTO app_settings (key, value) VALUES (%s, %s) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()", (key, str(value)))


def valid_model_name(name: str) -> bool:
    """An OpenRouter model id looks like vendor/model-name:variant. Nothing else may reach the AI service."""
    import re
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}/[A-Za-z0-9][A-Za-z0-9._:-]{0,80}", name or ""))
