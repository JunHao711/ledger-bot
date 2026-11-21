"""Everything the bot needs from the expense data goes through these functions.

Today they are backed by Google Sheets (core/sheets.py). In Phase 7 the same names will be backed by
Postgres, so the Telegram handlers in bot/ do not need to change.

NOTE: sheet_id is still the first argument because Sheets needs it; the Postgres version will take the
user's telegram_id instead.
"""
from core.sheets import (
    get_row_data as get_day,            # one day's row: {"breakfast":..., "lunch":..., "remarks":...}
    save_expense as save_day,           # write parsed expenses into a day (replace / add / keep per field)
    delete_field,                       # clear one field of a day
    delete_row_data as delete_day,      # clear the whole day
    get_month_summary as month_summary,
    detect_conflicts,                   # which new values clash with what the day already has
    revert_expense as revert_day,       # put a day back to an earlier snapshot (/undo)
)
