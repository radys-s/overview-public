-- Stretches of active computer time with one front window, derived from raw_events of
-- source 'activity' (ActivityWatch window, afk and browser-tab events).
-- start_at and end_at are UTC; day is the local calendar day, and a stretch that crosses
-- local midnight is stored as two rows.
CREATE TABLE activity_spans (
    id INTEGER PRIMARY KEY,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    day TEXT NOT NULL,
    seconds REAL NOT NULL CHECK (seconds > 0),
    app TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    url TEXT,
    domain TEXT,
    project_id INTEGER REFERENCES projects (id) ON DELETE SET NULL,
    matched_by TEXT
);

CREATE INDEX activity_spans_day ON activity_spans (day, project_id);

-- Lets a rebuild of the last days read only the events that end in them.
CREATE INDEX raw_events_activity_end
    ON raw_events (json_extract(payload, '$.end'))
    WHERE source = 'activity';
