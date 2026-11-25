from dotenv import load_dotenv
import os
from urllib.parse import urlparse

# ENV_FILE picks the settings file. Default ".env" = same behaviour as before.
# Anything else (e.g. ".env.test") = test mode, guarded below.
ENV_FILE = os.getenv("ENV_FILE", ".env")
if ENV_FILE != ".env" and not os.path.exists(ENV_FILE):
    raise FileNotFoundError(f"ENV_FILE={ENV_FILE} does not exist")
load_dotenv(ENV_FILE, override=True)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
ADMIN_TELEGRAM_ID = int(os.getenv("ADMIN_TELEGRAM_ID"))
DATABASE_URL = os.getenv("DATABASE_URL")
# WhatsApp gateway (WAHA). Optional: without them WhatsApp features say "not configured" and Telegram works as before.
WAHA_URL = os.getenv("WAHA_URL")
WAHA_API_KEY = os.getenv("WAHA_API_KEY")

# The website. WEB_BASE_URL is the address people open it at (e.g. https://ledger.tailXXXX.ts.net, no slash at the end):
# /weblogin builds its login links from it. Without it the bot says the website is not set up.
WEB_BASE_URL = (os.getenv("WEB_BASE_URL") or "").rstrip("/")
WEB_COOKIE_SECURE = os.getenv("WEB_COOKIE_SECURE", "1") != "0"      # "0" only for http://localhost development

# Safety guard: test mode may only use a local database, never Heroku/Supabase.
if ENV_FILE != ".env" and urlparse(DATABASE_URL or "").hostname not in ("localhost", "127.0.0.1"):
    raise RuntimeError(f"ENV_FILE={ENV_FILE} is test mode but DATABASE_URL is not a local database. Refusing to start.")

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
LLM_MODEL = "google/gemini-2.5-flash-lite"


# Status thresholds (based on daily total in RM)
STATUS_NONE_MAX = 0        # = 0 → None
STATUS_LOW_MAX = 100       # 0.01–100 → Low
STATUS_MEDIUM_MAX = 300    # 101–300 → Medium
                           # > 300 → High