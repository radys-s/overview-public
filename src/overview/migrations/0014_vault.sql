-- Notes of the Obsidian vault, derived from raw_events of source 'vault': project notes
-- with the project they describe, and handoffs with their status. Never the note text.
CREATE TABLE vault_notes (
    path TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('project', 'handoff')),
    title TEXT NOT NULL,
    status TEXT,
    modified_at TEXT NOT NULL,
    project_id INTEGER REFERENCES projects (id) ON DELETE SET NULL
);

CREATE INDEX vault_notes_project ON vault_notes (project_id);
