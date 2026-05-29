from config import STATUS_LOW_MAX, STATUS_MEDIUM_MAX


def calculate_status(total: float) -> str:
    if total == 0:
        return "None"
    elif total <= STATUS_LOW_MAX:
        return "Low"
    elif total <= STATUS_MEDIUM_MAX:
        return "Medium"
    else:
        return "High"


def fmt_rm(val) -> str:
    try:
        f = float(val)
        if f == 0:
            return "RM 0.00"
        return f"RM {f:.2f}"
    except (TypeError, ValueError):
        return "—"


def fmt_field(name: str) -> str:
    return {
        "breakfast": "Breakfast",
        "lunch": "Lunch",
        "dinner": "Dinner",
        "other": "Other",
        "remarks": "Remarks",
        "status": "Status"
    }.get(name, name.capitalize() if name else "Unknown")


def date_label(target_date: str) -> str:
    from datetime import datetime, timedelta
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    if target_date == today:
        return "Today"
    elif target_date == yesterday:
        return "Yesterday"
    elif target_date == tomorrow:
        return "Tomorrow"
    return target_date


def format_confirmation(parsed: dict, existing: dict, conflicts: list, target_date: str, resolved: dict = None) -> str:
    resolved = resolved or {}

    def preview(field):
        new_val = parsed.get(field)
        old_val = existing.get(field)
        resolution = resolved.get(field)
        try:
            old_f = float(old_val) if old_val and str(old_val).strip() not in ("", "0") else None
        except (ValueError, TypeError):
            old_f = None

        if new_val is not None and old_f is not None:
            if resolution == "add":
                return fmt_rm(old_f + float(new_val))
            elif resolution == "keep":
                return fmt_rm(old_f)
            else:
                return fmt_rm(new_val)
        elif new_val is not None:
            return fmt_rm(new_val)
        elif old_f is not None:
            return fmt_rm(old_f)
        return "—"

    def get_final(field):
        new_val = parsed.get(field)
        old_val = existing.get(field)
        resolution = resolved.get(field)
        try:
            old_f = float(old_val) if old_val and str(old_val).strip() not in ("", "0") else None
        except (ValueError, TypeError):
            old_f = None

        if new_val is not None and old_f is not None:
            if resolution == "add":
                return old_f + float(new_val)
            elif resolution == "keep":
                return old_f
            else:
                return float(new_val)
        elif new_val is not None:
            return float(new_val)
        elif old_f is not None:
            return old_f
        return 0.0

    breakfast = get_final("breakfast")
    lunch = get_final("lunch")
    dinner = get_final("dinner")
    other = get_final("other")
    total = breakfast + lunch + dinner + other
    status = calculate_status(total)

    # Build remarks preview
    new_remarks = parsed.get("remarks")
    old_remarks = existing.get("remarks", "")
    if new_remarks and old_remarks and old_remarks.strip():
        remarks_preview = old_remarks.strip() + ", " + new_remarks
    elif new_remarks:
        remarks_preview = new_remarks
    else:
        remarks_preview = old_remarks or ""

    lines = [
        f"📋 *Expense Summary — {date_label(target_date)}*",
        "",
        f"🌅 Breakfast:  {preview('breakfast')}",
        f"☀️  Lunch:      {preview('lunch')}",
        f"🌙 Dinner:     {preview('dinner')}",
        f"🧾 Other:      {preview('other')}",
        "",
        f"💰 *Total:     {fmt_rm(total)}*",
        f"📊 Status:    {status}",
    ]

    if remarks_preview:
        lines.append(f"📝 Remarks:   {remarks_preview}")

    lines += ["", "✅ Save this entry?"]
    return "\n".join(lines)


def format_conflict(conflict: dict) -> str:
    field = fmt_field(conflict["field"])
    old = fmt_rm(conflict["old_value"])
    new = fmt_rm(conflict["new_value"])
    try:
        combined = fmt_rm(float(conflict["old_value"]) + float(conflict["new_value"]))
    except (ValueError, TypeError):
        combined = "—"

    return (
        f"⚠️ *Conflict — {field}*\n\n"
        f"Existing:  {old}\n"
        f"New entry: {new}\n"
        f"Combined:  {combined}\n\n"
        f"What would you like to do?"
    )


def format_query_reply(existing: dict, target_date: str) -> str:
    breakfast = existing.get("breakfast", "")
    lunch = existing.get("lunch", "")
    dinner = existing.get("dinner", "")
    other = existing.get("other", "")
    remarks = existing.get("remarks", "")
    status = existing.get("status", "")

    def safe_float_local(v):
        try:
            f = float(str(v).replace("RM", "").replace(",", "").strip())
            return f if f > 0 else None
        except (ValueError, TypeError):
            return None

    b = safe_float_local(breakfast)
    l = safe_float_local(lunch)
    d = safe_float_local(dinner)
    o = safe_float_local(other)

    total = sum([b or 0, l or 0, d or 0, o or 0])

    lines = [
        f"📊 *Spending Summary — {date_label(target_date)}*",
        "",
        f"🌅 Breakfast:  {fmt_rm(b) if b else '—'}",
        f"☀️  Lunch:      {fmt_rm(l) if l else '—'}",
        f"🌙 Dinner:     {fmt_rm(d) if d else '—'}",
        f"🧾 Other:      {fmt_rm(o) if o else '—'}",
        "",
        f"💰 *Total:     {fmt_rm(total)}*",
        f"📊 Status:    {status or calculate_status(total)}",
    ]

    if remarks:
        lines.append(f"📝 Remarks:   {remarks}")

    return "\n".join(lines)


def format_delete_confirmation(parsed: dict, existing: dict, target_date: str) -> str:
    scope = parsed.get("delete_scope")
    field = parsed.get("edit_field")

    if scope == "row" or not field:
        return (
            f"🗑️ *Delete entire day — {date_label(target_date)}*\n\n"
            f"This will clear all expenses for this day.\n"
            f"Are you sure?"
        )
    else:
        current_val = existing.get(field, "")
        return (
            f"🗑️ *Delete {fmt_field(field)} — {date_label(target_date)}*\n\n"
            f"Current value: {fmt_rm(current_val)}\n\n"
            f"Are you sure?"
        )


def format_nothing_found() -> str:
    return (
        "🤔 I couldn't find any expense info in your message.\n\n"
        "Try something like:\n"
        "• `lunch 12, dinner mamak 15`\n"
        "• `吃了麦当劳 23块`\n"
        "• `grab 12, gym 108`\n"
        "• `how much did I spend today?`\n"
        "• `delete my lunch today`"
    )


def has_any_expense(parsed: dict) -> bool:
    return any([
        parsed.get("breakfast"),
        parsed.get("lunch"),
        parsed.get("dinner"),
        parsed.get("other"),
    ])