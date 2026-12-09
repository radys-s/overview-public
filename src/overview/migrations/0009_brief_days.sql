-- The days the morning brief was shown as a notification, so it comes once a day.
CREATE TABLE brief_days (
    day TEXT PRIMARY KEY,
    shown_at TEXT NOT NULL
);
