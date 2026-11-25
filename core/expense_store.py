"""Everything the bot needs from the expense data: one row per user per day in Postgres (table `expenses`).

A day has four amounts (breakfast / lunch / dinner / other) and free-text remarks. Total and Status are never
stored: they are calculated from the amounts, so they cannot disagree with the data.
Every function takes the user's telegram_id and a "YYYY-MM-DD" date string.
"""
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from core.database import db_cursor

AMOUNTS = ("breakfast", "lunch", "dinner", "other")
CENT = Decimal("0.01")


# ── small pure helpers ────────────────────────────────────────────────────────

def safe_float(val) -> float:
    """Convert a value to float, handling blanks and RM-formatted strings."""
    if val is None:
        return 0.0
    try:
        return float(str(val).replace("RM", "").replace(",", "").strip())
    except (ValueError, TypeError):
        return 0.0


def calculate_status(total: float) -> str:
    from config import STATUS_NONE_MAX, STATUS_LOW_MAX, STATUS_MEDIUM_MAX
    if total <= STATUS_NONE_MAX:
        return "None"
    elif total <= STATUS_LOW_MAX:
        return "Low"
    elif total <= STATUS_MEDIUM_MAX:
        return "Medium"
    return "High"


def _cents(value) -> Decimal:
    return Decimal(str(round(safe_float(value), 2))).quantize(CENT, rounding=ROUND_HALF_UP)


def _day(target_date: str) -> date:
    return date.fromisoformat(target_date)


def month_label(month: str) -> str:
    """'2026-12' -> 'Dec 2026'"""
    return datetime.strptime(month + "-01", "%Y-%m-%d").strftime("%b %Y")


def detect_conflicts(parsed: dict, existing: dict) -> list:
    """Which of the new amounts clash with a different amount the day already has."""
    conflicts = []
    for field in AMOUNTS:
        new_val = parsed.get(field)
        old_val = existing.get(field)
        if new_val is None:
            continue
        old_f = safe_float(old_val)
        if old_f > 0 and float(new_val) != old_f:        # only a real, non-zero old amount can clash
            conflicts.append({"field": field, "old_value": old_val, "new_value": new_val})
    return conflicts


# ── one day ───────────────────────────────────────────────────────────────────

def _as_dict(target_date: str, row) -> dict:
    amounts = [float(x) for x in row[:4]] if row else [0.0, 0.0, 0.0, 0.0]
    total = round(sum(amounts), 2)
    return {"date": target_date, **dict(zip(AMOUNTS, amounts)), "total": total,
            "remarks": row[4] if row else "", "status": calculate_status(total)}


def get_day(telegram_id: int, target_date: str) -> dict:
    """One day: {"breakfast", "lunch", "dinner", "other", "total", "remarks", "status", "date"}. A day with no row
    is all zeros."""
    with db_cursor() as cur:
        cur.execute("SELECT breakfast, lunch, dinner, other, remarks FROM expenses WHERE telegram_id = %s AND day = %s",
                    (telegram_id, _day(target_date)))
        return _as_dict(target_date, cur.fetchone())


def _drop_if_empty(cur, telegram_id: int, day: date):
    """A day with nothing left in it has no row (same as a day that was never filled)."""
    cur.execute("DELETE FROM expenses WHERE telegram_id = %s AND day = %s AND breakfast = 0 AND lunch = 0 "
                "AND dinner = 0 AND other = 0 AND remarks = ''", (telegram_id, day))


def save_day(telegram_id: int, parsed: dict, target_date: str, conflict_resolutions: dict = None):
    """Write the parsed amounts into a day. For an amount the day already has: replace (default), add on, or keep.
    New remarks are appended to the old ones. All in one transaction."""
    day = _day(target_date)
    with db_cursor(commit=True) as cur:
        cur.execute("INSERT INTO expenses (telegram_id, day) VALUES (%s, %s) ON CONFLICT DO NOTHING", (telegram_id, day))
        cur.execute("SELECT breakfast, lunch, dinner, other, remarks FROM expenses "
                    "WHERE telegram_id = %s AND day = %s FOR UPDATE", (telegram_id, day))
        row = cur.fetchone()
        values = dict(zip(AMOUNTS, row[:4]))
        remarks = row[4]
        for field in AMOUNTS:
            new_val = parsed.get(field)
            if new_val is None:
                continue
            resolution = (conflict_resolutions or {}).get(field, "replace")
            old = values[field]
            if old > 0 and resolution == "add":
                values[field] = old + _cents(new_val)
            elif old > 0 and resolution == "keep":
                pass
            else:
                values[field] = _cents(new_val)
        if parsed.get("remarks"):
            remarks = (remarks.strip() + ", " + parsed["remarks"]) if remarks.strip() else parsed["remarks"]
        cur.execute("UPDATE expenses SET breakfast = %s, lunch = %s, dinner = %s, other = %s, remarks = %s, "
                    "updated_at = now() WHERE telegram_id = %s AND day = %s",
                    (*(values[f] for f in AMOUNTS), remarks, telegram_id, day))
        _drop_if_empty(cur, telegram_id, day)


def delete_field(telegram_id: int, target_date: str, field: str):
    """Clear one field of a day (an amount goes to 0, remarks to empty)."""
    if field not in AMOUNTS + ("remarks",):
        return
    day = _day(target_date)
    reset = "''" if field == "remarks" else "0"
    with db_cursor(commit=True) as cur:
        cur.execute(f"UPDATE expenses SET {field} = {reset}, updated_at = now() WHERE telegram_id = %s AND day = %s",
                    (telegram_id, day))
        _drop_if_empty(cur, telegram_id, day)


def delete_day(telegram_id: int, target_date: str):
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM expenses WHERE telegram_id = %s AND day = %s", (telegram_id, _day(target_date)))


def set_day(telegram_id: int, target_date: str, values: dict):
    """Write a day EXACTLY as given (the website's edit form): amounts and remarks replace what was there, nothing is
    merged. A day left completely empty has no row. Same function as the /undo button uses."""
    revert_day(telegram_id, target_date, values)


def revert_day(telegram_id: int, target_date: str, snapshot: dict):
    """Put a day back to an earlier snapshot (the /undo button): exact values, nothing merged."""
    day = _day(target_date)
    amounts = [_cents(snapshot.get(f)) for f in AMOUNTS]
    remarks = str(snapshot.get("remarks") or "")
    with db_cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO expenses (telegram_id, day, breakfast, lunch, dinner, other, remarks) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (telegram_id, day) DO UPDATE SET "
            "breakfast = EXCLUDED.breakfast, lunch = EXCLUDED.lunch, dinner = EXCLUDED.dinner, "
            "other = EXCLUDED.other, remarks = EXCLUDED.remarks, updated_at = now()",
            (telegram_id, day, *amounts, remarks))
        _drop_if_empty(cur, telegram_id, day)


# ── a month ───────────────────────────────────────────────────────────────────

def _prev_month(month: str) -> str:
    y, m = map(int, month.split("-"))
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f"{y:04d}-{m:02d}"


def _month_rows(telegram_id: int, month: str) -> list:
    first = datetime.strptime(month + "-01", "%Y-%m-%d").date()
    after = (first.replace(day=28) + timedelta(days=4)).replace(day=1)     # the first day of the next month
    with db_cursor() as cur:
        cur.execute("SELECT day, breakfast, lunch, dinner, other, remarks FROM expenses "
                    "WHERE telegram_id = %s AND day >= %s AND day < %s ORDER BY day", (telegram_id, first, after))
        return [(d, float(b), float(lu), float(di), float(o), r) for d, b, lu, di, o, r in cur.fetchall()]


def month_days(telegram_id: int, month: str) -> list:
    """Every day of the month that has a row, oldest first: the same shape as get_day()."""
    return [_as_dict(day.isoformat(), (b, lu, di, o, remarks)) for day, b, lu, di, o, remarks in _month_rows(telegram_id, month)]


def month_summary(telegram_id: int, month: str, _compare: bool = True) -> dict:
    """Totals, averages, top spending categories (read from the remarks), weekday pattern and the change since the
    previous month. month format: YYYY-MM."""
    rows = _month_rows(telegram_id, month)
    if not rows:
        return {"error": f"No data found for {month_label(month)}"}

    total_breakfast = total_lunch = total_dinner = total_other = 0.0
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

    for day, breakfast, lunch, dinner, other, remarks in rows:
        day_total = breakfast + lunch + dinner + other
        if day_total == 0:
            continue

        days_logged += 1
        total_breakfast += breakfast
        total_lunch += lunch
        total_dinner += dinner
        total_other += other
        weekday_totals[day.weekday()] += day_total
        weekday_days[day.weekday()] += 1
        if day_total > most_expensive_day["total"]:
            most_expensive_day = {"date": day.isoformat(), "total": day_total}

        # categories from the remarks: "Name(amount)" or "Lunch:Name(amount)"
        for raw_name, amount in re.findall(r'([^\(,，]+)\(([0-9.]+)\)', remarks or ""):
            raw_name, amount = raw_name.strip(), float(amount)
            meal_key = None
            if ":" in raw_name:
                prefix, _, rest = raw_name.partition(":")
                if prefix.strip().lower() in meal_categories:
                    meal_key, raw_name = prefix.strip().lower(), rest.strip()
            if meal_key:
                bucket(meal_categories[meal_key], raw_name, amount)
            elif raw_name:
                bucket(other_categories, raw_name, amount)

    grand_total = total_breakfast + total_lunch + total_dinner + total_other
    avg_daily = round(grand_total / days_logged, 2) if days_logged > 0 else 0.0

    # top 5 "other" categories + a rolled-up remainder
    sorted_others_all = sorted(other_categories.values(), key=lambda x: x["amount"], reverse=True)
    sorted_others = [(e["label"], round(e["amount"], 2)) for e in sorted_others_all[:5]]
    remainder_items = sorted_others_all[5:]
    other_remainder = ({"count": len(remainder_items), "amount": round(sum(e["amount"] for e in remainder_items), 2)}
                       if remainder_items else None)

    # reconciliation: does the sum of the tagged "other" items match total_other?
    tagged_other_sum = round(sum(e["amount"] for e in other_categories.values()), 2)
    unaccounted_other = round(total_other - tagged_other_sum, 2)
    if abs(unaccounted_other) < 0.01:
        unaccounted_other = 0.0

    meal_top = {
        meal: sorted(((e["label"], round(e["amount"], 2)) for e in meal_categories[meal].values()),
                     key=lambda x: x[1], reverse=True)[:3]
        for meal in meal_categories
    }

    weekday_avg = {i: round(weekday_totals[i] / weekday_days[i], 2) if weekday_days[i] else 0.0 for i in range(7)}
    busiest_weekday = max(weekday_avg.items(), key=lambda x: x[1]) if any(weekday_avg.values()) else None

    mom = None
    if _compare:
        prev = month_summary(telegram_id, _prev_month(month), _compare=False)
        if not prev.get("error") and prev.get("grand_total"):
            prev_total = prev["grand_total"]
            delta = round(grand_total - prev_total, 2)
            pct = round(delta / prev_total * 100, 1) if prev_total else None
            mom = {"prev_month": prev["month"], "prev_total": prev_total, "delta": delta, "pct": pct}

    return {
        "tab_name": month_label(month),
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
        "error": None,
    }
