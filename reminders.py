import json
import os
import uuid
from datetime import date

REMINDERS_FILE = "reminders.json"


def load_reminders() -> dict:
    if not os.path.exists(REMINDERS_FILE):
        return {}
    with open(REMINDERS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_reminders(data: dict):
    with open(REMINDERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def add_reminder(telegram_id: int, description: str, date_str: str) -> str:
    date.fromisoformat(date_str)  # validate, raises ValueError on junk
    data = load_reminders()
    rid = str(uuid.uuid4())
    data.setdefault(str(telegram_id), []).append({
        "id": rid,
        "description": description,
        "date": date_str,
        "notified_3days": False,
        "notified_1day": False,
    })
    save_reminders(data)
    return rid


def list_reminders(telegram_id: int) -> list:
    items = load_reminders().get(str(telegram_id), [])
    return sorted(items, key=lambda r: r["date"])


def delete_reminder(telegram_id: int, reminder_id_or_index) -> bool:
    data = load_reminders()
    items = data.get(str(telegram_id), [])
    ordered = sorted(items, key=lambda r: r["date"])
    target = None
    if isinstance(reminder_id_or_index, int) or str(reminder_id_or_index).isdigit():
        i = int(reminder_id_or_index) - 1  # /delreminder is 1-based, matches /listreminders
        if 0 <= i < len(ordered):
            target = ordered[i]
    else:
        target = next((r for r in ordered if r["id"] == reminder_id_or_index), None)
    if not target:
        return False
    items.remove(target)
    save_reminders(data)
    return True


def check_and_fire_reminders(today_date: date) -> list[tuple[int, str]]:
    """Due reminders for today; marks them notified and drops expired ones."""
    data = load_reminders()
    out = []
    changed = False
    for uid, items in list(data.items()):
        keep = []
        for r in items:
            days = (date.fromisoformat(r["date"]) - today_date).days
            if days < 0:
                changed = True  # expired → auto-delete
                continue
            for n, flag in ((3, "notified_3days"), (1, "notified_1day")):
                if days == n and not r[flag]:
                    r[flag] = True
                    changed = True
                    when = "in 3 days" if n == 3 else "tomorrow"
                    when_cn = "还有3天" if n == 3 else "就是明天"
                    out.append((int(uid), (
                        f"⏰ 提醒 / Reminder: {r['description']}\n"
                        f"📅 {r['date']} — {when} / {when_cn}"
                    )))
            keep.append(r)
        data[uid] = keep
    if changed:
        save_reminders(data)
    return out


if __name__ == "__main__":
    REMINDERS_FILE = "_test_reminders.json"
    save_reminders({})
    add_reminder(1, "pay water bill", "2026-07-21")
    add_reminder(1, "old thing", "2026-07-01")
    today = date(2026, 7, 18)
    fired = check_and_fire_reminders(today)
    assert len(fired) == 1 and "water" in fired[0][1], fired
    assert check_and_fire_reminders(today) == []          # not re-fired
    assert len(list_reminders(1)) == 1                    # expired one purged
    fired = check_and_fire_reminders(date(2026, 7, 20))
    assert len(fired) == 1 and "tomorrow" in fired[0][1]
    assert delete_reminder(1, 1) and list_reminders(1) == []
    os.remove(REMINDERS_FILE)
    print("ok")
