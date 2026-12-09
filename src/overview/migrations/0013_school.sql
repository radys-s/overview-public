-- School items: tests announced in i4 and grades, later Teams assignments. Derived from
-- raw_events of each school source. day is the test's or grade's date, the due date of an
-- assignment; value is the grade.
CREATE TABLE school_items (
    item_key TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('test', 'grade', 'assignment')),
    subject TEXT NOT NULL,
    topic TEXT NOT NULL,
    day TEXT NOT NULL,
    value TEXT,
    first_seen_at TEXT NOT NULL,
    PRIMARY KEY (source, item_key)
);

CREATE INDEX school_items_day ON school_items (kind, day);
