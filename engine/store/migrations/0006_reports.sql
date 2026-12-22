CREATE TABLE reports (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    since TEXT NOT NULL,
    until TEXT NOT NULL,
    explain INTEGER NOT NULL,
    message TEXT
);
