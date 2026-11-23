-- Copy the data of the old reminder tables into reminder_rules. The old tables are NOT touched or dropped here
-- (a later cleanup migration drops them once the new engine has been verified in production).
-- created_at gets a few milliseconds of offset so the unified list keeps a stable order.

-- 1) One-off reminders that are still in the future.
--    The old engine reminded 3 days and 1 day before at 09:00 and remembered what it had already sent in the
--    notified_* flags. Keep exactly that: lead_days {1,3} (stored ascending), and set last_fired_at so nothing is sent twice.
INSERT INTO reminder_rules (telegram_id, kind, message, time_of_day, once_date, lead_days, last_fired_at, created_at)
SELECT r.telegram_id, 'once', r.description, TIME '09:00', r.date, '{1,3}',
       CASE WHEN r.notified_1day  THEN ((r.date - 1) + TIME '09:00') AT TIME ZONE 'Asia/Kuala_Lumpur'
            WHEN r.notified_3days THEN ((r.date - 3) + TIME '09:00') AT TIME ZONE 'Asia/Kuala_Lumpur'
       END,
       now() + row_number() OVER (ORDER BY r.date, r.id) * interval '1 millisecond'
FROM reminders r
WHERE r.telegram_id IS NOT NULL
  AND r.date >= (now() AT TIME ZONE 'Asia/Kuala_Lumpur')::date;

-- 2) Weekly reminders. The old tables stored the time in UTC and the weekdays in Malaysia numbering
--    (0=Mon); the weekdays are what the user meant, so keep them and convert the time back to Malaysia time.
INSERT INTO reminder_rules (telegram_id, kind, message, time_of_day, weekdays, created_at)
SELECT w.telegram_id, 'weekly', w.message,
       make_time(((w.hour_utc + 8) % 24)::int, w.minute_utc::int, 0), w.weekdays,
       now() + (1000 + row_number() OVER (ORDER BY w.seq)) * interval '1 millisecond'
FROM weekly_reminders w
WHERE w.telegram_id IS NOT NULL;

-- 3) The lunar-date reminders were hard-coded for every approved user (3 and 1 day before 初一 and 十五).
--    Now they are an ordinary rule in each approved user's list.
INSERT INTO reminder_rules (telegram_id, kind, message, time_of_day, lunar_days, lead_days, created_at)
SELECT u.telegram_id, 'lunar', '记得准备相关开销 🙏', TIME '09:00', '{1,15}', '{1,3}',
       now() + (2000 + row_number() OVER (ORDER BY u.telegram_id)) * interval '1 millisecond'
FROM users u
WHERE u.approved;
