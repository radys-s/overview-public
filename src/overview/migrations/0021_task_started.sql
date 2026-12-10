-- A task can be in progress: "Working on it" between to do and done.
ALTER TABLE tasks ADD COLUMN started_at TEXT;
