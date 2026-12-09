-- Groups for time outside projects. A rule gives a site, an app or a title text to one
-- group; project rules win over these.
CREATE TABLE group_rules (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('domain', 'window_class', 'window_title')),
    pattern TEXT NOT NULL,
    time_group TEXT NOT NULL
        CHECK (time_group IN ('learning', 'entertainment', 'communication', 'other')),
    UNIQUE (kind, pattern)
);

ALTER TABLE activity_spans ADD COLUMN time_group TEXT;

-- A starting set for sites and apps whose group is not in doubt. Change any of them with
-- `overview assign`.
INSERT INTO group_rules (kind, pattern, time_group) VALUES
    ('domain', 'youtube.com', 'entertainment'),
    ('domain', 'instagram.com', 'entertainment'),
    ('domain', 'tiktok.com', 'entertainment'),
    ('domain', 'reddit.com', 'entertainment'),
    ('domain', 'x.com', 'entertainment'),
    ('domain', 'twitter.com', 'entertainment'),
    ('domain', 'facebook.com', 'entertainment'),
    ('domain', 'netflix.com', 'entertainment'),
    ('domain', 'twitch.tv', 'entertainment'),
    ('window_class', 'spotify', 'entertainment'),
    ('domain', 'mail.google.com', 'communication'),
    ('domain', 'outlook.office.com', 'communication'),
    ('domain', 'outlook.live.com', 'communication'),
    ('domain', 'web.whatsapp.com', 'communication'),
    ('domain', 'messenger.com', 'communication'),
    ('domain', 'discord.com', 'communication'),
    ('domain', 'teams.microsoft.com', 'communication'),
    ('window_class', 'discord', 'communication');
