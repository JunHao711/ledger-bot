import json
import os

RECURRING_FILE = "recurring.json"
DEFAULT_LOG_TIME = "00:00"  # UTC (8am MYT)


def load_recurring() -> dict:
    if not os.path.exists(RECURRING_FILE):
        return {}
    with open(RECURRING_FILE, "r") as f:
        return json.load(f)


def save_recurring(data: dict):
    with open(RECURRING_FILE, "w") as f:
        json.dump(data, f, indent=2)


def get_user_items(telegram_id: int) -> list:
    data = load_recurring()
    return data.get(str(telegram_id), {}).get("items", [])


def add_item(telegram_id: int, name: str, amount: float, day: int) -> bool:
    data = load_recurring()
    entry = data.setdefault(str(telegram_id), {"items": [], "log_time": DEFAULT_LOG_TIME})
    if any(item["name"].lower() == name.lower() for item in entry["items"]):
        return False
    entry["items"].append({"name": name, "amount": amount, "day": day})
    save_recurring(data)
    return True


def remove_item(telegram_id: int, name: str) -> bool:
    data = load_recurring()
    entry = data.get(str(telegram_id))
    if not entry:
        return False
    before = len(entry["items"])
    entry["items"] = [item for item in entry["items"] if item["name"].lower() != name.lower()]
    if len(entry["items"]) == before:
        return False
    save_recurring(data)
    return True


def get_log_time(telegram_id: int) -> str:
    data = load_recurring()
    return data.get(str(telegram_id), {}).get("log_time", DEFAULT_LOG_TIME)


def set_log_time(telegram_id: int, utc_time_str: str):
    data = load_recurring()
    entry = data.setdefault(str(telegram_id), {"items": [], "log_time": DEFAULT_LOG_TIME})
    entry["log_time"] = utc_time_str
    save_recurring(data)
