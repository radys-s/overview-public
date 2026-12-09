-- News items from feeds, derived from raw_events of source 'news'.
CREATE TABLE news_items (
    item_key TEXT PRIMARY KEY,
    feed TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('release', 'lab', 'olympiad', 'tech')),
    title TEXT NOT NULL,
    link TEXT,
    published_at TEXT,
    first_seen_at TEXT NOT NULL
);

CREATE INDEX news_items_published ON news_items (coalesce(published_at, first_seen_at));
