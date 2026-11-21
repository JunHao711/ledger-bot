from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from config import SERVICE_ACCOUNT_FILE, SPREADSHEET_TITLE_PREFIX, OWNER_EMAIL
from datetime import datetime, timedelta
import calendar
import json
import os

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive"
]

COL_MAP = {
    "breakfast": "B",
    "lunch": "C",
    "dinner": "D",
    "other": "E",
    "total": "F",
    "remarks": "G",
    "status": "H"
}
KEYS = ["date", "breakfast", "lunch", "dinner", "other", "total", "remarks", "status"]

STATUS_COLORS = {
    "None":   {"red": 0.85, "green": 0.85, "blue": 0.85},
    "Low":    {"red": 0.72, "green": 0.88, "blue": 0.72},
    "Medium": {"red": 1.0,  "green": 0.95, "blue": 0.60},
    "High":   {"red": 0.95, "green": 0.60, "blue": 0.60},
}

# Module-level caches
_services_cache = None
_meta_cache = {}       # { spreadsheet_id: { tab_name: sheet_id } }
_col_a_cache = {}      # { "spreadsheet_id:tab_name": [values] }


def safe_float(val) -> float:
    """Convert value to float, handling RM-formatted strings."""
    if val is None:
        return 0.0
    try:
        return float(str(val).replace("RM", "").replace(",", "").strip())
    except (ValueError, TypeError):
        return 0.0


def get_services():
    global _services_cache
    if _services_cache is None:
        sa_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
        if sa_json:
            creds = Credentials.from_service_account_info(json.loads(sa_json), scopes=SCOPES)
        else:
            creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=SCOPES)
        sheets = build("sheets", "v4", credentials=creds)
        drive = build("drive", "v3", credentials=creds)
        _services_cache = (sheets, drive)
    return _services_cache


def get_month_tab_name(date_str: str) -> str:
    return datetime.strptime(date_str, "%Y-%m-%d").strftime("%b %Y")


def get_all_sheet_meta(spreadsheet_id: str, force_refresh: bool = False) -> dict:
    """Get tab metadata, using in-memory cache."""
    global _meta_cache
    if spreadsheet_id in _meta_cache and not force_refresh:
        return _meta_cache[spreadsheet_id]
    sheets, _ = get_services()
    meta = sheets.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
    result = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}
    _meta_cache[spreadsheet_id] = result
    return result


def get_all_dates_in_month(date_str: str) -> list:
    date_obj = datetime.strptime(date_str, "%Y-%m-%d")
    year, month = date_obj.year, date_obj.month
    num_days = calendar.monthrange(year, month)[1]
    return [f"{year}-{month:02d}-{day:02d}" for day in range(1, num_days + 1)]


def create_month_tab(spreadsheet_id: str, tab_name: str, date_str: str) -> int:
    """Create a new month tab with headers, pre-filled dates, TOTAL row, formatting."""
    sheets, _ = get_services()

    # Add sheet
    response = sheets.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{"addSheet": {"properties": {"title": tab_name}}}]}
    ).execute()
    sheet_id = response["replies"][0]["addSheet"]["properties"]["sheetId"]

    # Build all rows
    all_dates = get_all_dates_in_month(date_str)
    num_days = len(all_dates)

    rows = [["Date", "Breakfast", "Lunch", "Dinner", "Other", "Total", "Remarks", "Status"]]
    for d in all_dates:
        rows.append([d, "", "", "", "", "", "", ""])

    total_row_num = num_days + 2
    rows.append([
        "TOTAL",
        f"=SUM(B2:B{num_days + 1})",
        f"=SUM(C2:C{num_days + 1})",
        f"=SUM(D2:D{num_days + 1})",
        f"=SUM(E2:E{num_days + 1})",
        f"=SUM(F2:F{num_days + 1})",
        "", ""
    ])

    # Write all rows in one call
    sheets.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range=f"{tab_name}!A1:H{len(rows)}",
        valueInputOption="USER_ENTERED",
        body={"values": rows}
    ).execute()

    # All formatting in one batchUpdate
    sheets.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [
            # Header blue background + bold + white text
            {
                "repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 8},
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": {"red": 0.26, "green": 0.52, "blue": 0.96},
                            "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}},
                            "horizontalAlignment": "CENTER"
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment)"
                }
            },
            # Bold all data rows
            {
                "repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": num_days + 2, "startColumnIndex": 0, "endColumnIndex": 8},
                    "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                    "fields": "userEnteredFormat.textFormat.bold"
                }
            },
            # RM format for data rows B-F
            {
                "repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": num_days + 1, "startColumnIndex": 1, "endColumnIndex": 6},
                    "cell": {"userEnteredFormat": {"numberFormat": {"type": "CURRENCY", "pattern": '"RM "#,##0.00'}}},
                    "fields": "userEnteredFormat.numberFormat"
                }
            },
            # RM format for TOTAL row B-F
            {
                "repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": num_days + 1, "endRowIndex": num_days + 2, "startColumnIndex": 1, "endColumnIndex": 6},
                    "cell": {"userEnteredFormat": {"numberFormat": {"type": "CURRENCY", "pattern": '"RM "#,##0.00'}}},
                    "fields": "userEnteredFormat.numberFormat"
                }
            },
            # Freeze header row
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": sheet_id, "gridProperties": {"frozenRowCount": 1}},
                    "fields": "gridProperties.frozenRowCount"
                }
            },
            # Column widths
            {"updateDimensionProperties": {"range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1}, "properties": {"pixelSize": 105}, "fields": "pixelSize"}},
            {"updateDimensionProperties": {"range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 1, "endIndex": 5}, "properties": {"pixelSize": 90}, "fields": "pixelSize"}},
            {"updateDimensionProperties": {"range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 5, "endIndex": 6}, "properties": {"pixelSize": 80}, "fields": "pixelSize"}},
            {"updateDimensionProperties": {"range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 6, "endIndex": 7}, "properties": {"pixelSize": 200}, "fields": "pixelSize"}},
            {"updateDimensionProperties": {"range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 7, "endIndex": 8}, "properties": {"pixelSize": 80}, "fields": "pixelSize"}},
        ]}
    ).execute()

    # Update meta cache
    _meta_cache.setdefault(spreadsheet_id, {})[tab_name] = sheet_id

    return sheet_id


def find_row_for_date(spreadsheet_id: str, target_date: str) -> tuple:
    """Find row for target_date. Creates month tab if missing. Returns (tab_name, row, sheet_id)."""
    sheets, _ = get_services()
    tab_name = get_month_tab_name(target_date)

    # Get tab metadata from cache
    tab_meta = get_all_sheet_meta(spreadsheet_id)

    # Create tab if missing
    if tab_name not in tab_meta:
        sheet_id = create_month_tab(spreadsheet_id, tab_name, target_date)
        tab_meta[tab_name] = sheet_id
        _meta_cache.setdefault(spreadsheet_id, {})[tab_name] = sheet_id
        # Invalidate col_a cache for this tab
        _col_a_cache.pop(f"{spreadsheet_id}:{tab_name}", None)
    else:
        sheet_id = tab_meta[tab_name]

    # Read column A — use cache
    cache_key = f"{spreadsheet_id}:{tab_name}"
    if cache_key not in _col_a_cache:
        result = sheets.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id,
            range=f"{tab_name}!A:A"
        ).execute()
        _col_a_cache[cache_key] = result.get("values", [])
    col_a = _col_a_cache[cache_key]

    # Search for date
    for i, row in enumerate(col_a):
        if row and row[0] == target_date:
            return tab_name, i + 1, sheet_id

    # Fallback — date not found (manually edited sheet)
    total_row = None
    for i, row in enumerate(col_a):
        if row and str(row[0]).upper() == "TOTAL":
            total_row = i + 1
            break

    if total_row:
        new_row = total_row
        sheets.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": [{"insertDimension": {
                "range": {"sheetId": sheet_id, "dimension": "ROWS", "startIndex": total_row - 1, "endIndex": total_row},
                "inheritFromBefore": True
            }}]}
        ).execute()
    else:
        new_row = len(col_a) + 1

    sheets.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range=f"{tab_name}!A{new_row}",
        valueInputOption="RAW",
        body={"values": [[target_date]]}
    ).execute()

    # Invalidate col_a cache since we modified the sheet
    _col_a_cache.pop(cache_key, None)

    return tab_name, new_row, sheet_id


def get_row_data(spreadsheet_id: str, target_date: str) -> dict:
    sheets, _ = get_services()
    tab_name, row, _ = find_row_for_date(spreadsheet_id, target_date)

    result = sheets.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"{tab_name}!A{row}:H{row}",
        valueRenderOption="UNFORMATTED_VALUE"
    ).execute()

    values = result.get("values", [[]])[0]
    values += [""] * (len(KEYS) - len(values))
    return dict(zip(KEYS, values))


def detect_conflicts(parsed: dict, existing: dict) -> list:
    conflicts = []
    for field in ["breakfast", "lunch", "dinner", "other"]:
        new_val = parsed.get(field)
        old_val = existing.get(field)
        if new_val is None:
            continue
        old_f = safe_float(old_val)
        # Only conflict if existing value is a real non-zero number
        if old_f > 0:
            if float(new_val) != old_f:
                conflicts.append({"field": field, "old_value": old_val, "new_value": new_val})
    return conflicts


def calculate_status(total: float) -> str:
    from config import STATUS_NONE_MAX, STATUS_LOW_MAX, STATUS_MEDIUM_MAX
    if total <= STATUS_NONE_MAX:
        return "None"
    elif total <= STATUS_LOW_MAX:
        return "Low"
    elif total <= STATUS_MEDIUM_MAX:
        return "Medium"
    else:
        return "High"


def save_expense(spreadsheet_id: str, parsed: dict, target_date: str, conflict_resolutions: dict = None):
    sheets, _ = get_services()
    tab_name, row, sheet_id = find_row_for_date(spreadsheet_id, target_date)
    existing = get_row_data(spreadsheet_id, target_date)

    updates = {}

    for field in ["breakfast", "lunch", "dinner", "other"]:
        new_val = parsed.get(field)
        old_val = existing.get(field)
        if new_val is None:
            continue
        resolution = (conflict_resolutions or {}).get(field, "replace")
        old_f = safe_float(old_val) if safe_float(old_val) > 0 else None
        if old_f is not None:
            if resolution == "add":
                updates[field] = round(old_f + float(new_val), 2)
            elif resolution == "replace":
                updates[field] = float(new_val)
        else:
            updates[field] = float(new_val)

    if parsed.get("remarks"):
        old_remarks = existing.get("remarks", "")
        updates["remarks"] = (old_remarks.strip() + ", " + parsed["remarks"]) if old_remarks and old_remarks.strip() else parsed["remarks"]

    total_val = sum([
        safe_float(updates.get("breakfast") or existing.get("breakfast")),
        safe_float(updates.get("lunch") or existing.get("lunch")),
        safe_float(updates.get("dinner") or existing.get("dinner")),
        safe_float(updates.get("other") or existing.get("other")),
    ])
    status = calculate_status(total_val)
    updates["status"] = status

    # Batch write all fields + total formula in one call
    batch_data = []
    for field, value in updates.items():
        col = COL_MAP.get(field)
        if col:
            batch_data.append({"range": f"{tab_name}!{col}{row}", "values": [[value]]})
    batch_data.append({"range": f"{tab_name}!F{row}", "values": [[f"=B{row}+C{row}+D{row}+E{row}"]]})

    if batch_data:
        sheets.spreadsheets().values().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"valueInputOption": "USER_ENTERED", "data": batch_data}
        ).execute()

    # Status column background colour (H)
    color = STATUS_COLORS.get(status, STATUS_COLORS["None"])

    # Build font colour requests — yellow for each filled cell only
    font_requests = []
    yellow = {"red": 1.0, "green": 1.0, "blue": 0.337}

    col_index_map = {
        "breakfast": 1,  # B
        "lunch": 2,      # C
        "dinner": 3,     # D
        "other": 4,      # E
        "remarks": 6,    # G
    }

    for field, col_idx in col_index_map.items():
        # Check if this field has a real value
        val = updates.get(field) or existing.get(field)
        has_value = safe_float(val) > 0

        if has_value:
            font_requests.append({
                "repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": row - 1, "endRowIndex": row, "startColumnIndex": col_idx, "endColumnIndex": col_idx + 1},
                    "cell": {"userEnteredFormat": {"textFormat": {"foregroundColor": yellow}}},
                    "fields": "userEnteredFormat.textFormat.foregroundColor"
                }
            })

    # Status background + all font colour requests in one call
    sheets.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [
            {
                "repeatCell": {
                    "range": {"sheetId": sheet_id, "startRowIndex": row - 1, "endRowIndex": row, "startColumnIndex": 7, "endColumnIndex": 8},
                    "cell": {"userEnteredFormat": {"backgroundColor": color}},
                    "fields": "userEnteredFormat.backgroundColor"
                }
            },
            *font_requests
        ]}
    ).execute()


def delete_field(spreadsheet_id: str, target_date: str, field: str):
    sheets, _ = get_services()
    tab_name, row, sheet_id = find_row_for_date(spreadsheet_id, target_date)
    col = COL_MAP.get(field)
    col_index_map = {
        "breakfast": 1,
        "lunch": 2,
        "dinner": 3,
        "other": 4,
    }
    if col:
        # Clear the value
        reset_val = "" if field == "remarks" else 0
        sheets.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"{tab_name}!{col}{row}",
            valueInputOption="RAW",
            body={"values": [[reset_val]]}
        ).execute()

        # Reset font colour to white for that cell
        col_idx = col_index_map.get(field)
        if col_idx is not None:
            sheets.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"requests": [{
                    "repeatCell": {
                        "range": {"sheetId": sheet_id, "startRowIndex": row - 1, "endRowIndex": row, "startColumnIndex": col_idx, "endColumnIndex": col_idx + 1},
                        "cell": {"userEnteredFormat": {"textFormat": {"foregroundColor": {"red": 1.0, "green": 1.0, "blue": 1.0}}}},
                        "fields": "userEnteredFormat.textFormat.foregroundColor"
                    }
                }]}
            ).execute()


def delete_row_data(spreadsheet_id: str, target_date: str):
    sheets, _ = get_services()
    tab_name, row, sheet_id = find_row_for_date(spreadsheet_id, target_date)

    # Clear all expense values
    sheets.spreadsheets().values().clear(
        spreadsheetId=spreadsheet_id,
        range=f"{tab_name}!B{row}:H{row}"
    ).execute()

    # Reset font colour for all expense columns to white
    sheets.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": row - 1, "endRowIndex": row, "startColumnIndex": 1, "endColumnIndex": 7},
                "cell": {"userEnteredFormat": {"textFormat": {"foregroundColor": {"red": 1.0, "green": 1.0, "blue": 1.0}}}},
                "fields": "userEnteredFormat.textFormat.foregroundColor"
            }
        }]}
    ).execute()

def _prev_month(month: str) -> str:
    y, m = map(int, month.split("-"))
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f"{y:04d}-{m:02d}"


def get_month_summary(spreadsheet_id: str, month: str, _compare: bool = True) -> dict:
    """
    Read entire month tab and return summary data.
    month format: YYYY-MM
    """
    import re

    sheets, _ = get_services()

    # Build tab name from month
    date_str = f"{month}-01"
    tab_name = get_month_tab_name(date_str)

    # Check tab exists
    tab_meta = get_all_sheet_meta(spreadsheet_id)
    if tab_name not in tab_meta:
        return {"error": f"No data found for {tab_name}"}

    # Read all data in one call
    result = sheets.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"{tab_name}!A2:H100",
        valueRenderOption="UNFORMATTED_VALUE"
    ).execute()

    rows = result.get("values", [])

    total_breakfast = 0.0
    total_lunch = 0.0
    total_dinner = 0.0
    total_other = 0.0
    days_logged = 0
    most_expensive_day = {"date": None, "total": 0.0}
    other_categories = {}       # { "grab": {"label": "Grab", "amount": 120.0} }
    meal_categories = {"breakfast": {}, "lunch": {}, "dinner": {}}
    weekday_totals = {i: 0.0 for i in range(7)}   # 0=Mon .. 6=Sun
    weekday_days = {i: 0 for i in range(7)}

    def bucket(store: dict, name: str, amount: float):
        key = name.strip().lower()
        if not key:
            return
        entry = store.setdefault(key, {"label": name.strip(), "amount": 0.0})
        entry["amount"] += amount

    meal_prefix = {"lunch": "lunch", "dinner": "dinner", "breakfast": "breakfast"}

    for row in rows:
        if not row or str(row[0]).upper() == "TOTAL":
            continue

        raw_date = row[0] if len(row) > 0 else ""
        if isinstance(raw_date, int):
            # Convert Excel serial date to string
            excel_epoch = datetime(1899, 12, 30)
            dt = excel_epoch + timedelta(days=raw_date)
        else:
            try:
                dt = datetime.strptime(str(raw_date), "%Y-%m-%d")
            except ValueError:
                dt = None
        date = dt.strftime("%Y-%m-%d") if dt else str(raw_date)

        breakfast = safe_float(row[1]) if len(row) > 1 else 0.0
        lunch = safe_float(row[2]) if len(row) > 2 else 0.0
        dinner = safe_float(row[3]) if len(row) > 3 else 0.0
        other = safe_float(row[4]) if len(row) > 4 else 0.0
        remarks = row[6] if len(row) > 6 else ""

        day_total = breakfast + lunch + dinner + other
        if day_total == 0:
            continue

        days_logged += 1
        total_breakfast += breakfast
        total_lunch += lunch
        total_dinner += dinner
        total_other += other

        if dt:
            wd = dt.weekday()
            weekday_totals[wd] += day_total
            weekday_days[wd] += 1

        # Track most expensive day
        if day_total > most_expensive_day["total"]:
            most_expensive_day = {"date": date, "total": day_total}

        # Parse categories from remarks: "Name(amount)" or "Lunch:Name(amount)"
        if remarks:
            matches = re.findall(r'([^\(,，]+)\(([0-9.]+)\)', str(remarks))
            for raw_name, amount in matches:
                raw_name = raw_name.strip()
                amount = float(amount)
                meal_key = None
                if ":" in raw_name:
                    prefix, _, rest = raw_name.partition(":")
                    if prefix.strip().lower() in meal_prefix:
                        meal_key = meal_prefix[prefix.strip().lower()]
                        raw_name = rest.strip()
                if meal_key:
                    bucket(meal_categories[meal_key], raw_name, amount)
                elif raw_name:
                    bucket(other_categories, raw_name, amount)

    grand_total = total_breakfast + total_lunch + total_dinner + total_other
    avg_daily = round(grand_total / days_logged, 2) if days_logged > 0 else 0.0

    # Sort other categories by amount, keep top 5 + a rolled-up remainder
    sorted_others_all = sorted(other_categories.values(), key=lambda x: x["amount"], reverse=True)
    sorted_others = [(e["label"], round(e["amount"], 2)) for e in sorted_others_all[:5]]
    remainder_items = sorted_others_all[5:]
    other_remainder = None
    if remainder_items:
        other_remainder = {
            "count": len(remainder_items),
            "amount": round(sum(e["amount"] for e in remainder_items), 2)
        }

    # Reconciliation: does the sum of tagged "other" items match total_other?
    tagged_other_sum = round(sum(e["amount"] for e in other_categories.values()), 2)
    unaccounted_other = round(total_other - tagged_other_sum, 2)
    if abs(unaccounted_other) < 0.01:
        unaccounted_other = 0.0

    meal_top = {
        meal: sorted(
            ((e["label"], round(e["amount"], 2)) for e in meal_categories[meal].values()),
            key=lambda x: x[1], reverse=True
        )[:3]
        for meal in meal_categories
    }

    # Weekday pattern: average spend per weekday actually logged
    weekday_avg = {
        i: round(weekday_totals[i] / weekday_days[i], 2) if weekday_days[i] else 0.0
        for i in range(7)
    }
    busiest_weekday = max(weekday_avg.items(), key=lambda x: x[1]) if any(weekday_avg.values()) else None

    # Month-over-month comparison (skip recursion when called just for comparison)
    mom = None
    if _compare:
        prev = get_month_summary(spreadsheet_id, _prev_month(month), _compare=False)
        if not prev.get("error") and prev.get("grand_total"):
            prev_total = prev["grand_total"]
            delta = round(grand_total - prev_total, 2)
            pct = round(delta / prev_total * 100, 1) if prev_total else None
            mom = {"prev_month": prev["month"], "prev_total": prev_total, "delta": delta, "pct": pct}

    return {
        "tab_name": tab_name,
        "month": month,
        "grand_total": round(grand_total, 2),
        "total_breakfast": round(total_breakfast, 2),
        "total_lunch": round(total_lunch, 2),
        "total_dinner": round(total_dinner, 2),
        "total_other": round(total_other, 2),
        "days_logged": days_logged,
        "avg_daily": avg_daily,
        "most_expensive_day": most_expensive_day,
        "other_categories": sorted_others,
        "other_remainder": other_remainder,
        "unaccounted_other": unaccounted_other,
        "meal_top": meal_top,
        "weekday_avg": weekday_avg,
        "busiest_weekday": busiest_weekday,
        "month_over_month": mom,
        "error": None
    }

def create_user_sheet(full_name: str) -> str:
    sheets, drive = get_services()
    title = f"{SPREADSHEET_TITLE_PREFIX} - {full_name}"

    spreadsheet = sheets.spreadsheets().create(
        body={"properties": {"title": title}},
        fields="spreadsheetId"
    ).execute()
    spreadsheet_id = spreadsheet["spreadsheetId"]

    meta = sheets.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
    default_sheet_id = meta["sheets"][0]["properties"]["sheetId"]

    from core.llm import myt_now
    today = myt_now().strftime("%Y-%m-%d")
    tab_name = get_month_tab_name(today)
    create_month_tab(spreadsheet_id, tab_name, today)

    sheets.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{"deleteSheet": {"sheetId": default_sheet_id}}]}
    ).execute()

    drive.permissions().create(
        fileId=spreadsheet_id,
        body={"type": "user", "role": "writer", "emailAddress": OWNER_EMAIL}
    ).execute()

    return spreadsheet_id


def revert_expense(spreadsheet_id: str, target_date: str, snapshot: dict):
    """Overwrite a row with a prior snapshot (exact values, not merged/added)."""
    sheets, _ = get_services()
    tab_name, row, sheet_id = find_row_for_date(spreadsheet_id, target_date)

    batch_data = [
        {"range": f"{tab_name}!{COL_MAP[field]}{row}", "values": [[snapshot.get(field, "")]]}
        for field in ["breakfast", "lunch", "dinner", "other", "remarks"]
    ]
    batch_data.append({"range": f"{tab_name}!F{row}", "values": [[f"=B{row}+C{row}+D{row}+E{row}"]]})
    sheets.spreadsheets().values().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"valueInputOption": "USER_ENTERED", "data": batch_data}
    ).execute()

    total = sum(safe_float(snapshot.get(f)) for f in ["breakfast", "lunch", "dinner", "other"])
    color = STATUS_COLORS.get(calculate_status(total), STATUS_COLORS["None"])
    sheets.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "repeatCell": {
                "range": {"sheetId": sheet_id, "startRowIndex": row - 1, "endRowIndex": row, "startColumnIndex": 7, "endColumnIndex": 8},
                "cell": {"userEnteredFormat": {"backgroundColor": color}},
                "fields": "userEnteredFormat.backgroundColor"
            }
        }]}
    ).execute()
