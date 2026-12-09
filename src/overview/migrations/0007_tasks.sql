-- Tasks. due_day and done_day are lived days (04:00 to 04:00, see days.py).
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    project_id INTEGER REFERENCES projects (id) ON DELETE SET NULL,
    due_day TEXT,
    repeat TEXT CHECK (repeat IN ('daily', 'weekdays', 'weekly')),
    created_at TEXT NOT NULL,
    done_at TEXT,
    done_day TEXT
);

CREATE INDEX tasks_open ON tasks (done_day, due_day);
