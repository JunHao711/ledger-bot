-- A reminder may carry its own opening words (the website lets you choose them). Only ADDS a column.
--   NULL  = the default for its kind ("⏰ 提醒 / Reminder:" for one-off reminders, "⏰" for weekly ones): what every
--           reminder made on Telegram has, so nothing changes for them
--   ''    = no opening words at all, the message is sent exactly as written
--   other = those words, e.g. "🎂"
ALTER TABLE reminder_rules ADD COLUMN prefix TEXT CHECK (char_length(prefix) <= 40 AND prefix !~ '[\n\r]');
