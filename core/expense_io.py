"""Getting expenses out (CSV) and in (CSV). The same columns both ways, so what you export can be edited in a spreadsheet and
imported again:  Date, Breakfast, Lunch, Dinner, Other, Remarks  (Total and Status are calculated, so they are only in the export).

Import is careful: nothing is written until the person has seen the preview; days that already exist are SKIPPED unless
"overwrite" is chosen; the whole import is one transaction (all or nothing)."""
import csv
import io
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from core import expense_store as store
from core.database import db_cursor

COLUMNS = ["Date", "Breakfast", "Lunch", "Dinner", "Other", "Total", "Status", "Remarks"]
MAX_ROWS = 5000
MAX_AMOUNT = Decimal("1000000")
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
ALIASES = {"date": "date", "day": "date", "breakfast": "breakfast", "lunch": "lunch", "dinner": "dinner", "other": "other",
           "others": "other", "remarks": "remarks", "remark": "remarks", "note": "remarks", "notes": "remarks"}


def parse_amount(text, label: str = "Amount") -> Decimal:
    """'' -> 0. Anything else must be a plain non-negative number (RM and thousands commas are allowed)."""
    text = str(text or "").replace("RM", "").replace("rm", "").replace(",", "").strip()
    if not text:
        return Decimal("0")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{label}: please type a number, like 12.50. / 请输入数字，例如 12.50。") from None
    if not value.is_finite() or value < 0 or value > MAX_AMOUNT:
        raise ValueError(f"{label}: the amount must be between 0 and 1,000,000. / 金额必须在 0 到 1,000,000 之间。")
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ── export ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def safe_cell(value) -> str:
    """A text cell that a spreadsheet will not run as a formula (a remark like =HYPERLINK(...) must stay text)."""
    text = str(value if value is not None else "")
    return "'" + text if text.startswith(FORMULA_STARTS) else text


def export_rows(telegram_id: int, month: str = None) -> list:
    """The person's days (one month, or all of them), oldest first."""
    if month:
        return store.month_days(telegram_id, month)
    with db_cursor() as cur:
        cur.execute("SELECT to_char(day, 'YYYY-MM') FROM expenses WHERE telegram_id = %s GROUP BY 1 ORDER BY 1", (telegram_id,))
        months = [r[0] for r in cur.fetchall()]
    return [row for m in months for row in store.month_days(telegram_id, m)]


def expenses_csv(telegram_id: int, month: str = None) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for d in export_rows(telegram_id, month):
        writer.writerow([d["date"], f"{d['breakfast']:.2f}", f"{d['lunch']:.2f}", f"{d['dinner']:.2f}", f"{d['other']:.2f}",
                         f"{d['total']:.2f}", d["status"], safe_cell(d["remarks"])])
    return out.getvalue()


def table_csv(header: list, rows: list) -> str:
    """Any other table (reminders, contacts) as CSV, every text cell protected."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    for row in rows:
        writer.writerow([safe_cell(c) for c in row])
    return out.getvalue()


# ── import ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _date(text: str) -> date:
    text = (text or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            day = datetime.strptime(text, fmt).date()
            break
        except ValueError:
            continue
    else:
        raise ValueError(f"cannot read the date “{text[:20]}” (use YYYY-MM-DD) / 看不懂日期")
    if not 2000 <= day.year <= 2100:
        raise ValueError("the year must be between 2000 and 2100 / 年份必须在 2000 到 2100 之间")
    return day


def parse_csv(text: str):
    """-> (rows, errors). rows = [{"day": date, "breakfast", "lunch", "dinner", "other": Decimal, "remarks": str}] without
    duplicates; errors = ["Row 7: ...", ...] (a bad row is left out, the others stay). Raises ValueError when the file as a
    whole cannot be used (no Date column, too many rows)."""
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    try:
        header = next(reader)
    except StopIteration:
        raise ValueError("The file is empty. / 文件是空的。") from None
    index = {}
    for position, name in enumerate(header):
        key = ALIASES.get(name.strip().lower())
        if key and key not in index:
            index[key] = position
    if "date" not in index:
        raise ValueError("The first row must name the columns, and one of them must be Date. / 第一行要写列名，其中必须有 Date。")
    rows, errors, seen = [], [], {}
    for number, record in enumerate(reader, start=2):
        if not any(cell.strip() for cell in record):
            continue
        if number - 1 > MAX_ROWS:
            raise ValueError(f"At most {MAX_ROWS} rows per file. / 每个文件最多 {MAX_ROWS} 行。")
        cell = lambda key: record[index[key]] if key in index and index[key] < len(record) else ""
        try:
            day = _date(cell("date"))
            amounts = {k: parse_amount(cell(k), k.capitalize()) for k in store.AMOUNTS}
            remarks = " ".join(cell("remarks").split())[:500]
            if remarks.startswith("'") and len(remarks) > 1 and remarks[1] in FORMULA_STARTS:
                remarks = remarks[1:]                                   # undo our own export protection
            if day in seen:
                raise ValueError(f"the date {day} is also in row {seen[day]} / 这个日期在第 {seen[day]} 行也出现了")
        except ValueError as e:
            errors.append(f"Row {number}: {str(e).split(' / ')[0]}")
            continue
        seen[day] = number
        rows.append({"day": day, **amounts, "remarks": remarks})
    return rows, errors


def plan(telegram_id: int, rows: list) -> dict:
    """What an import would do, without doing it: how many days are new, how many already exist, how many are empty."""
    with db_cursor() as cur:
        cur.execute("SELECT day FROM expenses WHERE telegram_id = %s AND day = ANY(%s)", (telegram_id, [r["day"] for r in rows]))
        existing = {r[0] for r in cur.fetchall()}
    empty = [r for r in rows if not any(r[k] for k in store.AMOUNTS) and not r["remarks"]]
    return {"total": len(rows), "new": sum(1 for r in rows if r["day"] not in existing and r not in empty),
            "existing": sum(1 for r in rows if r["day"] in existing), "empty": len(empty)}


def import_days(telegram_id: int, rows: list, overwrite: bool = False) -> dict:
    """Write the days in ONE transaction. Existing days are skipped unless overwrite; empty rows are never written.
    -> {"added": n, "replaced": n, "skipped": n}"""
    added = replaced = skipped = 0
    with db_cursor(commit=True) as cur:
        for r in rows:
            if not any(r[k] for k in store.AMOUNTS) and not r["remarks"]:
                skipped += 1
                continue
            cur.execute("SELECT 1 FROM expenses WHERE telegram_id = %s AND day = %s", (telegram_id, r["day"]))
            exists = cur.fetchone() is not None
            if exists and not overwrite:
                skipped += 1
                continue
            cur.execute("INSERT INTO expenses (telegram_id, day, breakfast, lunch, dinner, other, remarks) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (telegram_id, day) DO UPDATE SET "
                        "breakfast = EXCLUDED.breakfast, lunch = EXCLUDED.lunch, dinner = EXCLUDED.dinner, "
                        "other = EXCLUDED.other, remarks = EXCLUDED.remarks, updated_at = now()",
                        (telegram_id, r["day"], r["breakfast"], r["lunch"], r["dinner"], r["other"], r["remarks"]))
            replaced += exists
            added += not exists
    return {"added": added, "replaced": replaced, "skipped": skipped}
