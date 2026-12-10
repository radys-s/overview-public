-- Small settings the pages keep, such as the layout of Today, as JSON under a key.
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
