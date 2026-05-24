from config import STATUS_LOW_MAX, STATUS_MEDIUM_MAX


def calculate_status(total: float) -> str:
    if total <= STATUS_LOW_MAX:
        return "Low"
    elif total <= STATUS_MEDIUM_MAX:
        return "Medium"
    else:
        return "High"


def fmt_rm(val) -> str:
    try:
        return f"RM {float(val):.2f}"
    except (TypeError, ValueError):
        return "—"


def fmt_field(name: str) -> str:
    return {
        "breakfast": "Breakfast",
        "lunch": "Lunch",
        "dinner": "Dinner",
        "other_amount": "Other",
        "other": "Other",
        "remarks": "Remarks",
        "status": "Status"
    }.get(name, name.capitalize())


def format_confirmation(parsed: dict, existing: dict, conflicts: list, target_date: str, resolved: dict = None) -> str:
    """Format the pre-save confirmation message."""
    from datetime import datetime, timedelta
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")

    if target_date == today:
        date_label = "Today"
    elif target_date == yesterday:
        date_label = "Yesterday"
    elif target_date == tomorrow:
        date_label = "Tomorrow"
    else:
        date_label = target_date

    resolved = resolved or {}
    others = parsed.get("others") or []
    others_total = sum(float(o["amount"]) for o in others)

    def preview(field):
        new_val = parsed.get(field)
        old_val = existing.get(field)
        resolution = resolved.get(field)

        if new_val is not None and old_val and str(old_val).strip():
            if resolution == "add":
                return fmt_rm(float(old_val) + float(new_val))
            elif resolution == "keep":
                return fmt_rm(old_val)
            else:  # replace or no conflict
                return fmt_rm(new_val)
        elif new_val is not None:
            return fmt_rm(new_val)
        elif old_val:
            return fmt_rm(old_val)
        return "—"

    lines = [
        f"📋 *Expense Summary — {date_label}*",
        "",
        f"🌅 Breakfast:  {preview('breakfast')}",
        f"☀️  Lunch:      {preview('lunch')}",
        f"🌙 Dinner:     {preview('dinner')}",
    ]

    if others:
        parts = [f"{o['description']} ({fmt_rm(o['amount'])})" for o in others]
        lines.append(f"🧾 Other:      {', '.join(parts)}")
    elif existing.get("other_amount"):
        lines.append(f"🧾 Other:      {fmt_rm(existing['other_amount'])}")

    if parsed.get("remarks"):
        lines.append(f"📝 Remarks:   {parsed['remarks']}")

    lines += ["", "✅ Save this entry?"]
    return "\n".join(lines)

def format_conflict(conflict: dict) -> str:
    """Format a single conflict prompt with 3 options."""
    field = fmt_field(conflict["field"])
    old = fmt_rm(conflict["old_value"])
    new = fmt_rm(conflict["new_value"])
    combined = fmt_rm(float(conflict["old_value"]) + float(conflict["new_value"]))

    return (
        f"⚠️ *Conflict — {field}*\n\n"
        f"Existing:  {old}\n"
        f"New entry: {new}\n"
        f"Combined:  {combined}\n\n"
        f"What would you like to do?"
    )


def format_query_reply(existing: dict, target_date: str) -> str:
    """Format a spending summary reply for query intent."""
    from datetime import datetime
    today = datetime.now().strftime("%Y-%m-%d")
    date_label = "Today" if target_date == today else target_date

    breakfast = existing.get("breakfast")
    lunch = existing.get("lunch")
    dinner = existing.get("dinner")
    other = existing.get("other_amount")
    other_desc = existing.get("other_description", "")
    remarks = existing.get("remarks", "")
    status = existing.get("status", "")

    total = sum([
        float(breakfast) if breakfast else 0,
        float(lunch) if lunch else 0,
        float(dinner) if dinner else 0,
        float(other) if other else 0,
    ])

    lines = [
        f"📊 *Spending Summary — {date_label}*",
        "",
        f"🌅 Breakfast:  {fmt_rm(breakfast)}",
        f"☀️  Lunch:      {fmt_rm(lunch)}",
        f"🌙 Dinner:     {fmt_rm(dinner)}",
    ]

    if other:
        desc = f" ({other_desc})" if other_desc else ""
        lines.append(f"🧾 Other:      {fmt_rm(other)}{desc}")

    lines += [
        "",
        f"💰 *Total:     {fmt_rm(total)}*",
        f"📊 Status:    {status or calculate_status(total)}",
    ]

    if remarks:
        lines.append(f"📝 Remarks:   {remarks}")

    return "\n".join(lines)


def format_delete_confirmation(parsed: dict, existing: dict, target_date: str) -> str:
    """Format delete confirmation message."""
    from datetime import datetime, timedelta
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")

    if target_date == today:
        date_label = "Today"
    elif target_date == yesterday:
        date_label = "Yesterday"
    elif target_date == tomorrow:
        date_label = "Tomorrow"
    else:
        date_label = target_date

    scope = parsed.get("delete_scope")
    field = parsed.get("edit_field")

    if scope == "row" or not field:
        return (
            f"🗑️ *Delete entire day — {date_label}*\n\n"
            f"This will clear all expenses for this day.\n"
            f"Are you sure?"
        )
    else:
        current_val = existing.get(field) or existing.get(f"{field}_amount")
        return (
            f"🗑️ *Delete {fmt_field(field)} — {date_label}*\n\n"
            f"Current value: {fmt_rm(current_val)}\n\n"
            f"Are you sure?"
        )

def format_nothing_found() -> str:
    return (
        "🤔 I couldn't find any expense info in your message.\n\n"
        "Try something like:\n"
        "• `lunch 12, dinner mamak 15`\n"
        "• `吃了麦当劳 23块`\n"
        "• `tapao nasi lemak 6.50 for breakfast`\n"
        "• `how much did I spend today?`\n"
        "• `delete my lunch today`"
    )


def has_any_expense(parsed: dict) -> bool:
    if parsed.get("breakfast") or parsed.get("lunch") or parsed.get("dinner"):
        return True
    others = parsed.get("others") or []
    return len(others) > 0