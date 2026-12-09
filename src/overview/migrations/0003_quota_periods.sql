-- One row per rate-limit window of a subscription: a five-hour session, a week, or a
-- week of one model. used_percent is the last value read before the window reset.
CREATE TABLE quota_periods (
    provider TEXT NOT NULL,
    account TEXT NOT NULL,
    window_name TEXT NOT NULL,
    resets_at TEXT NOT NULL,
    window_minutes INTEGER NOT NULL,
    used_percent REAL NOT NULL,
    first_read_at TEXT NOT NULL,
    last_read_at TEXT NOT NULL,
    PRIMARY KEY (provider, account, window_name, resets_at)
);
