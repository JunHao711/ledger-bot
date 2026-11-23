-- The user's own WhatsApp number (where WhatsApp reminders are sent): digits only, country code first,
-- e.g. 60123456789 (E.164 without the plus sign, 8 to 15 digits). NULL = not set yet.
-- Only ADDS a column; nothing existing changes.
ALTER TABLE users ADD COLUMN whatsapp_number TEXT CHECK (whatsapp_number ~ '^[0-9]{8,15}$');
