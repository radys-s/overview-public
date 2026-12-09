-- Inbox headers of the last two weeks, derived from raw_events of source 'mail'.
-- Never bodies. primary_tab is NULL where the server has no Gmail tabs.
CREATE TABLE mail_messages (
    message_key TEXT PRIMARY KEY,
    account TEXT NOT NULL,
    received_at TEXT NOT NULL,
    sender TEXT NOT NULL,
    sender_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    to_me INTEGER NOT NULL CHECK (to_me IN (0, 1)),
    from_me INTEGER NOT NULL CHECK (from_me IN (0, 1)),
    bulk INTEGER NOT NULL CHECK (bulk IN (0, 1)),
    unread INTEGER NOT NULL CHECK (unread IN (0, 1)),
    answered INTEGER NOT NULL CHECK (answered IN (0, 1)),
    flagged INTEGER NOT NULL CHECK (flagged IN (0, 1)),
    primary_tab INTEGER CHECK (primary_tab IN (0, 1))
);

CREATE INDEX mail_messages_received ON mail_messages (received_at);
