-- User commits per repository and day, derived from raw_events of source 'git'.
CREATE TABLE git_commits (
    repo TEXT NOT NULL,
    sha TEXT NOT NULL,
    project_id INTEGER REFERENCES projects (id) ON DELETE SET NULL,
    day TEXT NOT NULL,
    authored_at TEXT NOT NULL,
    files INTEGER NOT NULL,
    insertions INTEGER NOT NULL,
    deletions INTEGER NOT NULL,
    PRIMARY KEY (repo, sha)
);

CREATE INDEX git_commits_project ON git_commits (project_id, day);
