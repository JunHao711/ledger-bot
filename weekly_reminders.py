import json
import os
import uuid

WEEKLY_REMINDERS_FILE = "weekly_reminders.json"


def load_all() -> dict:
    if not os.path.exists(WEEKLY_REMINDERS_FILE):
        return {}
    with open(WEEKLY_REMINDERS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_all(data: dict):
    with open(WEEKLY_REMINDERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def add_weekly_reminder(telegram_id: int, message: str, weekdays: list[int], hour_utc: int, minute_utc: int) -> str:
    data = load_all()
    rid = str(uuid.uuid4())
    data.setdefault(str(telegram_id), []).append({
        "id": rid,
        "message": message,
        "weekdays": sorted(set(weekdays)),
        "hour_utc": hour_utc,
        "minute_utc": minute_utc,
    })
    save_all(data)
    return rid


def list_weekly_reminders(telegram_id: int) -> list:
    return load_all().get(str(telegram_id), [])


def delete_weekly_reminder(telegram_id: int, index_1based: int) -> dict | None:
    """Delete by 1-based index (matches /delreminder convention). Returns the removed entry, or None."""
    data = load_all()
    items = data.get(str(telegram_id), [])
    i = index_1based - 1
    if not (0 <= i < len(items)):
        return None
    removed = items.pop(i)
    save_all(data)
    return removed


if __name__ == "__main__":
    WEEKLY_REMINDERS_FILE = "_test_weekly_reminders.json"
    save_all({})
    add_weekly_reminder(1, "交Parking fee", [0, 1, 2, 3, 4], 1, 30)
    items = list_weekly_reminders(1)
    assert len(items) == 1 and items[0]["weekdays"] == [0, 1, 2, 3, 4]
    assert list_weekly_reminders(2) == []
    removed = delete_weekly_reminder(1, 1)
    assert removed["message"] == "交Parking fee"
    assert list_weekly_reminders(1) == []
    assert delete_weekly_reminder(1, 1) is None
    os.remove(WEEKLY_REMINDERS_FILE)
    print("ok")
