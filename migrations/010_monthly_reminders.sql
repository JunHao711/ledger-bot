-- Monthly reminders: "every month on day N". Only ADDS a column and widens the list of kinds; existing rows are not touched.
-- A month without that day (e.g. 31 in February) uses its last day (see core/reminders/schedule.py).
-- Rolling back to older code: delete the monthly rows first, the older code does not understand them.
ALTER TABLE reminder_rules ADD COLUMN month_day SMALLINT;      -- kind = monthly: 1..31

ALTER TABLE reminder_rules DROP CONSTRAINT reminder_rules_kind_check;
ALTER TABLE reminder_rules ADD CONSTRAINT reminder_rules_kind_check CHECK (kind IN ('once', 'weekly', 'lunar', 'monthly'));
ALTER TABLE reminder_rules ADD CONSTRAINT reminder_rules_monthly_check
    CHECK (kind <> 'monthly' OR (month_day IS NOT NULL AND month_day BETWEEN 1 AND 31));
