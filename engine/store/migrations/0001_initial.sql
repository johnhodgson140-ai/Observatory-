CREATE TABLE source_status (
    name TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    last_success TEXT,
    last_error_at TEXT,
    last_error TEXT,
    failures INTEGER NOT NULL DEFAULT 0,
    next_check TEXT
);

CREATE TABLE simbad_cache (
    query TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    server TEXT NOT NULL,
    raw TEXT NOT NULL,
    found INTEGER NOT NULL
);
