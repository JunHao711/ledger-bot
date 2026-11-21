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
GDRIVE_FOLDER_ID = os.getenv("GDRIVE_FOLDER_ID")
OWNER_EMAIL = os.getenv("OWNER_EMAIL")
DATABASE_URL = os.getenv("DATABASE_URL")

# Safety guard: test mode may only use a local database, never Heroku/Supabase.
if ENV_FILE != ".env" and urlparse(DATABASE_URL or "").hostname not in ("localhost", "127.0.0.1"):
    raise RuntimeError(f"ENV_FILE={ENV_FILE} is test mode but DATABASE_URL is not a local database. Refusing to start.")

SERVICE_ACCOUNT_FILE = "service_account.json"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
LLM_MODEL = "google/gemini-2.5-flash-lite"

# Bot settings
SPREADSHEET_TITLE_PREFIX = "Expense Tracker"

# Status thresholds (based on daily total in RM)
STATUS_NONE_MAX = 0        # = 0 → None
STATUS_LOW_MAX = 100       # 0.01–100 → Low
STATUS_MEDIUM_MAX = 300    # 101–300 → Medium
                           # > 300 → High