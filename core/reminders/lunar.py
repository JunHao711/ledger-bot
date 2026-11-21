from datetime import date, timedelta
from lunardate import LunarDate

# ponytail: instead of guessing which lunar day numbers sit 3/1 days before 初一/十五
# (lunar months are 29 or 30 days, so that guess is wrong ~half the time), just look
# forward 3 and 1 days and ask what lunar day it lands on. Always correct, 4 lines.

_MESSAGES = {
    (3, 1): "🏮 提醒 / Reminder: 农历初一 in 3 days ({d})\n记得准备相关开销 🙏",
    (1, 1): "🏮 提醒 / Reminder: 明天是农历初一 ({d})！\n记得准备相关开销 🙏",
    (3, 15): "🌕 提醒 / Reminder: 农历十五 in 3 days ({d})",
    (1, 15): "🌕 提醒 / Reminder: 明天是农历十五 ({d})！",
}


def lunar_messages(today: date) -> list[str]:
    """Reminder texts to send today (empty on most days)."""
    out = []
    for delta in (3, 1):
        target = today + timedelta(days=delta)
        lunar_day = LunarDate.from_solar_date(target.year, target.month, target.day).day
        tpl = _MESSAGES.get((delta, lunar_day))
        if tpl:
            out.append(tpl.format(d=target.strftime("%Y-%m-%d")))
    return out


def check_lunar_reminders(today_date: date, telegram_ids) -> list[tuple[int, str]]:
    return [(uid, msg) for msg in lunar_messages(today_date) for uid in telegram_ids]


if __name__ == "__main__":
    # 2026-02-17 is 农历初一 → expect a "3 days" hit on 02-14 and "tomorrow" on 02-16
    assert LunarDate.from_solar_date(2026, 2, 17).day == 1
    assert "3 days" in lunar_messages(date(2026, 2, 14))[0]
    assert "明天是农历初一" in lunar_messages(date(2026, 2, 16))[0]
    assert lunar_messages(date(2026, 2, 10)) == []
    print("ok")
