-- Projects and the rules that assign events to them.
CREATE TABLE projects (
    id INTEGER PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    area TEXT NOT NULL DEFAULT 'personal'
        CHECK (area IN ('personal', 'work', 'school', 'olympiad', 'other')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'archived')),
    repo_path TEXT UNIQUE,
    remote_url TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE project_rules (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    kind TEXT NOT NULL
        CHECK (kind IN ('path_prefix', 'remote', 'window_class', 'window_title', 'domain')),
    pattern TEXT NOT NULL,
    UNIQUE (kind, pattern)
);

-- One row per collector run, so a source that stopped working is visible.
CREATE TABLE collector_runs (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    ok INTEGER NOT NULL DEFAULT 0 CHECK (ok IN (0, 1)),
    rows_read INTEGER NOT NULL DEFAULT 0,
    rows_changed INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

CREATE INDEX collector_runs_source ON collector_runs (source, started_at);

-- What each source reported, kept as it arrived. One row per source record:
-- ext_key is the record's stable identity inside its source, and the payload is
-- replaced only when the source itself reports a different value for that record.
-- Every typed table below can be rebuilt from this one.
CREATE TABLE raw_events (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    ext_key TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (source, ext_key)
);

-- AI usage per day, derived from raw_events of source 'ai_usage'.
-- cost_usd is an API list-price estimate, not a subscription charge.
CREATE TABLE ai_usage_daily (
    day TEXT NOT NULL,
    agent TEXT NOT NULL,
    account TEXT NOT NULL,
    project_key TEXT NOT NULL,
    cwd TEXT,
    project_id INTEGER REFERENCES projects (id) ON DELETE SET NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    priced INTEGER NOT NULL DEFAULT 1 CHECK (priced IN (0, 1)),
    PRIMARY KEY (day, agent, account, project_key, model)
);

CREATE INDEX ai_usage_daily_project ON ai_usage_daily (project_id, day);
