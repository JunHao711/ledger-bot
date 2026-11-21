from config import STATUS_LOW_MAX, STATUS_MEDIUM_MAX
from datetime import datetime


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
    from datetime import timedelta
    from core.llm import myt_now
    now = myt_now()
    today = now.strftime("%Y-%m-%d")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    if target_date == today:
        return f"Today ({now.strftime('%d %b, %a')})"
    elif target_date == yesterday:
        return f"Yesterday ({(now - timedelta(days=1)).strftime('%d %b, %a')})"
    elif target_date == tomorrow:
        return f"Tomorrow ({(now + timedelta(days=1)).strftime('%d %b, %a')})"
    try:
        dt = datetime.strptime(target_date, "%Y-%m-%d")
        return dt.strftime("%d %b, %a")
    except (ValueError, TypeError):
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


def format_monthly_summary(summary: dict) -> str:
    """Format monthly analysis reply — bilingual."""
    if summary.get("error"):
        return (
            f"❌ {summary['error']}\n\n"
            f"找不到该月份的数据。\n"
            f"No data found for that month."
        )

    month_obj = datetime.strptime(summary["month"] + "-01", "%Y-%m-%d")
    month_label_en = month_obj.strftime("%B %Y")
    month_label_zh = f"{month_obj.year}年{month_obj.month}月"

    grand_total = summary["grand_total"]
    breakfast = summary["total_breakfast"]
    lunch = summary["total_lunch"]
    dinner = summary["total_dinner"]
    other = summary["total_other"]
    days = summary["days_logged"]
    avg = summary["avg_daily"]
    expensive = summary["most_expensive_day"]
    others = summary["other_categories"]
    other_remainder = summary.get("other_remainder")
    unaccounted_other = summary.get("unaccounted_other", 0.0)
    meal_top = summary.get("meal_top", {})
    busiest_weekday = summary.get("busiest_weekday")
    mom = summary.get("month_over_month")

    WEEKDAY_NAMES = ["Mon/周一", "Tue/周二", "Wed/周三", "Thu/周四", "Fri/周五", "Sat/周六", "Sun/周日"]

    # Meal percentage breakdown
    meal_total = breakfast + lunch + dinner
    def pct(val, total):
        return f"{round(val / total * 100)}%" if total > 0 else "0%"

    lines = [
        f"📊 *Monthly Summary — {month_label_en}*",
        f"📊 *月度总结 — {month_label_en}*",
        "",
        f"💰 *Total Spent / 总花费:* {fmt_rm(grand_total)}",
        f"📅 *Days Logged / 记录天数:* {days} days",
        f"📈 *Daily Average / 日均花费:* {fmt_rm(avg)}",
    ]

    # Month-over-month comparison
    if mom:
        arrow = "🔺" if mom["delta"] > 0 else ("🔻" if mom["delta"] < 0 else "➖")
        pct_str = f", {mom['pct']:+.1f}%" if mom["pct"] is not None else ""
        lines.append(f"{arrow} *vs Last Month / 环比上月:* {fmt_rm(mom['prev_total'])} → {fmt_rm(grand_total)} ({mom['delta']:+.2f}{pct_str})")

    lines += [
        "",
        "🍽️ *Meal Breakdown / 餐食明细:*",
        f"  🌅 Breakfast / 早餐:  {fmt_rm(breakfast)} ({pct(breakfast, grand_total)})",
        f"  ☀️  Lunch / 午餐:     {fmt_rm(lunch)} ({pct(lunch, grand_total)})",
        f"  🌙 Dinner / 晚餐:    {fmt_rm(dinner)} ({pct(dinner, grand_total)})",
        f"  🧾 Other / 其他:     {fmt_rm(other)} ({pct(other, grand_total)})",
    ]

    # Per-meal top items
    meal_labels = {"breakfast": "🌅 Breakfast/早餐", "lunch": "☀️ Lunch/午餐", "dinner": "🌙 Dinner/晚餐"}
    meal_lines = []
    for key, label in meal_labels.items():
        items = meal_top.get(key)
        if items:
            top_str = ", ".join(f"{name}({fmt_rm(amt)})" for name, amt in items)
            meal_lines.append(f"  {label}: {top_str}")
    if meal_lines:
        lines += ["", "🍴 *What You Ate / 吃了什么:*"] + meal_lines

    # Most expensive day
    if expensive["date"]:
        try:
            exp_date = datetime.strptime(str(expensive["date"]), "%Y-%m-%d").strftime("%d %b")
        except (ValueError, TypeError):
            exp_date = str(expensive["date"])
        lines += [
            "",
            f"🔥 *Most Expensive Day / 花费最多的一天:*",
            f"  {exp_date} — {fmt_rm(expensive['total'])}",
        ]

    # Weekday pattern
    if busiest_weekday and busiest_weekday[1] > 0:
        idx, avg_amt = busiest_weekday
        lines += [
            "",
            "📆 *Spending by Weekday / 按星期消费:*",
            f"  Highest avg / 平均最高: {WEEKDAY_NAMES[idx]} — {fmt_rm(avg_amt)}/day",
        ]

    # Top other categories
    if others:
        lines += [
            "",
            "🧾 *Top Other Expenses / 其他主要开销:*",
        ]
        for name, amount in others:
            lines.append(f"  • {name}: {fmt_rm(amount)}")
        if other_remainder:
            lines.append(f"  • +{other_remainder['count']} more / 其余{other_remainder['count']}项: {fmt_rm(other_remainder['amount'])}")

    if unaccounted_other:
        lines += [
            "",
            f"⚠️ *Unaccounted Other / 未分类金额:* {fmt_rm(unaccounted_other)}",
            f"  (some 'other' entries are missing item tags — check the sheet)",
        ]

    # Insight
    lines += ["", "💡 *Insight / 分析:*"]

    if meal_total > 0:
        biggest_meal = max([("Breakfast/早餐", breakfast), ("Lunch/午餐", lunch), ("Dinner/晚餐", dinner)], key=lambda x: x[1])
        lines.append(f"  • Your biggest meal expense is {biggest_meal[0]} at {fmt_rm(biggest_meal[1])} ({pct(biggest_meal[1], grand_total)})")

    if other > meal_total and meal_total > 0:
        lines.append(f"  • ⚠️ Other expenses ({fmt_rm(other)}) exceeded meal expenses ({fmt_rm(meal_total)}) this month!")
        lines.append(f"  • ⚠️ 本月其他开销超过了餐食开销！")

    if avg > 0:
        if avg <= 50:
            lines.append(f"  • 👍 Great job keeping daily average low at {fmt_rm(avg)}!")
            lines.append(f"  • 👍 日均花费控制得很好！")
        elif avg <= 100:
            lines.append(f"  • 😊 Daily average of {fmt_rm(avg)} is reasonable.")
            lines.append(f"  • 😊 日均花费{fmt_rm(avg)}，还算合理。")
        else:
            lines.append(f"  • ⚠️ Daily average {fmt_rm(avg)} is quite high — consider reviewing your spending.")
            lines.append(f"  • ⚠️ 日均花费{fmt_rm(avg)}偏高，建议检视消费习惯。")

    return "\n".join(lines)

def has_any_expense(parsed: dict) -> bool:
    return any([
        parsed.get("breakfast"),
        parsed.get("lunch"),
        parsed.get("dinner"),
        parsed.get("other"),
    ])