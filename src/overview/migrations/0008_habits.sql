-- A challenge: a stretch of days (90 by default) in which its habits are kept daily.
CREATE TABLE challenges (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(name)) > 0),
    start_day TEXT NOT NULL,
    days INTEGER NOT NULL DEFAULT 90 CHECK (days > 0)
);

-- A habit: something to do each day, or to stay away from. A habit in a challenge runs
-- over the challenge's days; one outside a challenge runs from its own start_day on.
CREATE TABLE habits (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(name)) > 0),
    kind TEXT NOT NULL DEFAULT 'do' CHECK (kind IN ('do', 'avoid')),
    challenge_id INTEGER REFERENCES challenges (id) ON DELETE CASCADE,
    start_day TEXT,
    limit_minutes INTEGER NOT NULL DEFAULT 5 CHECK (limit_minutes >= 0),
    CHECK ((challenge_id IS NULL) <> (start_day IS NULL))
);

-- Pages an "avoid" habit watches on the laptop: a site ("instagram.com") or a site and a
-- path ("youtube.com/shorts"). More tracked time on them in a day than the habit's limit
-- marks that day broken, unless the person answered otherwise.
CREATE TABLE habit_watches (
    habit_id INTEGER NOT NULL REFERENCES habits (id) ON DELETE CASCADE,
    pattern TEXT NOT NULL,
    PRIMARY KEY (habit_id, pattern)
);

-- The person's own answer for a day: kept (1) or not (0).
CREATE TABLE habit_days (
    habit_id INTEGER NOT NULL REFERENCES habits (id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    kept INTEGER NOT NULL CHECK (kept IN (0, 1)),
    answered_at TEXT NOT NULL,
    PRIMARY KEY (habit_id, day)
);
