-- Calendar occurrences, derived from raw_events of source 'calendar'.
-- day and last_day are the lived days (04:00 to 04:00) the event touches; an all-day
-- event starts at local midnight and covers each date up to its exclusive end.
CREATE TABLE calendar_events (
    event_key TEXT PRIMARY KEY,
    uid TEXT NOT NULL,
    day TEXT NOT NULL,
    last_day TEXT NOT NULL,
    start_at TEXT NOT NULL,
    end_at TEXT,
    all_day INTEGER NOT NULL CHECK (all_day IN (0, 1)),
    title TEXT NOT NULL,
    location TEXT
);

CREATE INDEX calendar_events_day ON calendar_events (day, last_day);
