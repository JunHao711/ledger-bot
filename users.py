import json
import os

USERS_FILE = "users.json"

def load_users() -> dict:
    if not os.path.exists(USERS_FILE):
        return {}
    with open(USERS_FILE, "r") as f:
        return json.load(f)

def save_users(users: dict):
    with open(USERS_FILE, "w") as f:
        json.dump(users, f, indent=2)

def is_approved(telegram_id: int) -> bool:
    users = load_users()
    return str(telegram_id) in users and users[str(telegram_id)]["approved"]

def is_pending(telegram_id: int) -> bool:
    users = load_users()
    return str(telegram_id) in users and not users[str(telegram_id)]["approved"]

def add_pending_user(telegram_id: int, username: str, full_name: str):
    users = load_users()
    if str(telegram_id) not in users:
        users[str(telegram_id)] = {
            "username": username,
            "full_name": full_name,
            "approved": False,
            "sheet_id": None
        }
        save_users(users)

def approve_user(telegram_id: int, sheet_id: str):
    users = load_users()
    if str(telegram_id) in users:
        users[str(telegram_id)]["approved"] = True
        users[str(telegram_id)]["sheet_id"] = sheet_id
        save_users(users)

def reject_user(telegram_id: int):
    users = load_users()
    if str(telegram_id) in users:
        del users[str(telegram_id)]
        save_users(users)

def get_user(telegram_id: int) -> dict:
    users = load_users()
    return users.get(str(telegram_id))

def get_all_users() -> dict:
    return load_users()

def set_user_sheet(telegram_id: int, sheet_id: str):
    users = load_users()
    if str(telegram_id) in users:
        users[str(telegram_id)]["sheet_id"] = sheet_id
        save_users(users)