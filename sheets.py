from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from config import SERVICE_ACCOUNT_FILE, SPREADSHEET_TITLE_PREFIX, GDRIVE_FOLDER_ID, OWNER_EMAIL
from datetime import datetime, timedelta

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

# Column mapping
COL_MAP = {
    "breakfast": "C",
    "lunch": "D",
    "dinner": "E",
    "other_amount": "F",
    "other_description": "G",
    "status": "H",
    "remarks": "I"
}
KEYS = ["date", "day", "breakfast", "lunch", "dinner", "other_amount", "other_description", "status", "remarks"]


def get_services():
    creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=SCOPES)
    sheets = build("sheets", "v4", credentials=creds)
    drive = build("drive", "v3", credentials=creds)
    return sheets, drive


def create_user_sheet(full_name: str) -> str:
    sheets, drive = get_services()
    title = f"{SPREADSHEET_TITLE_PREFIX} - {full_name}"

    spreadsheet = sheets.spreadsheets().create(
        body={
            "properties": {"title": title},
            "sheets": [{"properties": {"title": "Expenses"}}]
        },
        fields="spreadsheetId"
    ).execute()

    sheet_id = spreadsheet["spreadsheetId"]

    headers = [["Date", "Day", "Breakfast (RM)", "Lunch (RM)", "Dinner (RM)", "Other (RM)", "Other Description", "Status", "Remarks"]]
    sheets.spreadsheets().values().update(
        spreadsheetId=sheet_id,
        range="Expenses!A1:I1",
        valueInputOption="RAW",
        body={"values": headers}
    ).execute()

    drive.permissions().create(
        fileId=sheet_id,
        body={"type": "user", "role": "writer", "emailAddress": OWNER_EMAIL}
    ).execute()

    return sheet_id


def find_or_create_row(sheets_service, sheet_id: str, target_date: str) -> int:
    """Find or create a row for the given date (YYYY-MM-DD)."""
    try:
        date_obj = datetime.strptime(target_date, "%Y-%m-%d")
    except ValueError:
        date_obj = datetime.now()
        target_date = date_obj.strftime("%Y-%m-%d")

    day_name = date_obj.strftime("%A")

    result = sheets_service.spreadsheets().values().get(
        spreadsheetId=sheet_id,
        range="Expenses!A:A"
    ).execute()

    values = result.get("values", [])

    for i, row in enumerate(values):
        if row and row[0] == target_date:
            return i + 1

    # Not found — append new row
    next_row = len(values) + 1
    sheets_service.spreadsheets().values().update(
        spreadsheetId=sheet_id,
        range=f"Expenses!A{next_row}:B{next_row}",
        valueInputOption="RAW",
        body={"values": [[target_date, day_name]]}
    ).execute()

    return next_row


def get_row_data(sheet_id: str, target_date: str) -> dict:
    """Read a row for a given date. Returns dict with all fields."""
    sheets, _ = get_services()
    row = find_or_create_row(sheets, sheet_id, target_date)

    result = sheets.spreadsheets().values().get(
        spreadsheetId=sheet_id,
        range=f"Expenses!A{row}:I{row}"
    ).execute()

    values = result.get("values", [[]])[0]
    values += [""] * (len(KEYS) - len(values))
    return dict(zip(KEYS, values))


def detect_conflicts(parsed: dict, existing: dict) -> list:
    """
    Compare parsed new values against existing row.
    Returns list of conflict dicts: {field, old_value, new_value}
    """
    conflicts = []
    check_fields = ["breakfast", "lunch", "dinner"]

    for field in check_fields:
        new_val = parsed.get(field)
        old_val = existing.get(field)
        if new_val is not None and old_val and str(old_val).strip() != "":
            if str(new_val) != str(old_val):
                conflicts.append({
                    "field": field,
                    "old_value": old_val,
                    "new_value": new_val
                })

    return conflicts


def build_other_description(others: list, existing_desc: str = "") -> tuple:
    """
    Build other_amount (total) and other_description string.
    Appends to existing description if present.
    Format: grab (RM12.00), gift (RM50.00)
    """
    if not others:
        return None, existing_desc

    total = sum(float(o["amount"]) for o in others)
    new_parts = [f"{o['description']} (RM{float(o['amount']):.2f})" for o in others]

    if existing_desc and existing_desc.strip():
        combined_desc = existing_desc.strip() + ", " + ", ".join(new_parts)
    else:
        combined_desc = ", ".join(new_parts)

    return total, combined_desc


def calculate_status(existing: dict, parsed: dict, others_total: float = 0) -> str:
    """Calculate status based on total daily spending."""
    from config import STATUS_LOW_MAX, STATUS_MEDIUM_MAX

    fields = ["breakfast", "lunch", "dinner"]
    total = 0.0

    for field in fields:
        # Use new parsed value if available, else existing
        val = parsed.get(field) or existing.get(field)
        if val:
            try:
                total += float(val)
            except ValueError:
                pass

    # Add others
    total += others_total

    # Add existing other_amount if no new others
    if others_total == 0 and existing.get("other_amount"):
        try:
            total += float(existing["other_amount"])
        except ValueError:
            pass

    if total <= STATUS_LOW_MAX:
        return "Low"
    elif total <= STATUS_MEDIUM_MAX:
        return "Medium"
    else:
        return "High"


def save_expense(sheet_id: str, parsed: dict, target_date: str, conflict_resolutions: dict = None):
    """
    Write parsed expense to sheet.
    conflict_resolutions: {field: "replace" | "add"} for conflicting fields
    """
    sheets, _ = get_services()
    row = find_or_create_row(sheets, sheet_id, target_date)
    existing = get_row_data(sheet_id, target_date)

    # Handle others
    others = parsed.get("others") or []
    others_total, others_desc = build_other_description(others, existing.get("other_description", ""))

    # Build final values
    updates = {}

    for field in ["breakfast", "lunch", "dinner"]:
        new_val = parsed.get(field)
        old_val = existing.get(field)

        if new_val is None:
            continue

        resolution = (conflict_resolutions or {}).get(field, "replace")

        if old_val and str(old_val).strip():
            if resolution == "add":
                updates[field] = round(float(old_val) + float(new_val), 2)
            elif resolution == "replace":
                updates[field] = new_val
            # "keep" → don't update
        else:
            updates[field] = new_val

    if others_total is not None:
        # Add to existing other_amount if present
        existing_other = existing.get("other_amount")
        if existing_other and str(existing_other).strip():
            updates["other_amount"] = round(float(existing_other) + others_total, 2)
        else:
            updates["other_amount"] = round(others_total, 2)
        updates["other_description"] = others_desc

    if parsed.get("remarks"):
        updates["remarks"] = parsed["remarks"]

    # Calculate and set status
    updates["status"] = calculate_status(existing, updates, others_total or 0)

    # Write to sheet
    for field, value in updates.items():
        col = COL_MAP.get(field)
        if col:
            sheets.spreadsheets().values().update(
                spreadsheetId=sheet_id,
                range=f"Expenses!{col}{row}",
                valueInputOption="RAW",
                body={"values": [[value]]}
            ).execute()


def delete_field(sheet_id: str, target_date: str, field: str):
    """Clear a specific field for a given date."""
    sheets, _ = get_services()
    row = find_or_create_row(sheets, sheet_id, target_date)
    col = COL_MAP.get(field)
    if col:
        sheets.spreadsheets().values().clear(
            spreadsheetId=sheet_id,
            range=f"Expenses!{col}{row}"
        ).execute()


def delete_row_data(sheet_id: str, target_date: str):
    """Clear all expense fields for a given date (keep date and day)."""
    sheets, _ = get_services()
    row = find_or_create_row(sheets, sheet_id, target_date)
    sheets.spreadsheets().values().clear(
        spreadsheetId=sheet_id,
        range=f"Expenses!C{row}:I{row}"
    ).execute()