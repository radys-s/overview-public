-- A fifth kind of feed, "world": general news. SQLite cannot widen a CHECK, and the table
-- is derived from raw_events, so it is rebuilt empty; the next read fills it.
DROP TABLE news_items;

CREATE TABLE news_items (
    item_key TEXT PRIMARY KEY,
    feed TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('release', 'lab', 'olympiad', 'tech', 'world')),
    title TEXT NOT NULL,
    link TEXT,
    published_at TEXT,
    first_seen_at TEXT NOT NULL
);

CREATE INDEX news_items_published ON news_items (coalesce(published_at, first_seen_at));
