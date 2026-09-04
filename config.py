from dotenv import load_dotenv
import os

load_dotenv(override=True)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
ADMIN_TELEGRAM_ID = int(os.getenv("ADMIN_TELEGRAM_ID"))
GDRIVE_FOLDER_ID = os.getenv("GDRIVE_FOLDER_ID")
OWNER_EMAIL = os.getenv("OWNER_EMAIL")
DATABASE_URL = os.getenv("DATABASE_URL")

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