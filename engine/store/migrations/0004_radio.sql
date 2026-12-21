-- Solar radio spectra held on disk, and what the burst detector made of each.
CREATE TABLE spectrograms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    station TEXT NOT NULL,
    receiver TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    frequency_min REAL NOT NULL,
    frequency_max REAL NOT NULL,
    sun_altitude REAL,
    bytes INTEGER NOT NULL,
    fetched_at TEXT NOT NULL,
    burst_check TEXT NOT NULL,
    score REAL,
    detector TEXT
);

CREATE INDEX spectrograms_by_time ON spectrograms (started_at);

-- Files that could not be read, so they are not fetched for ever.
CREATE TABLE radio_rejected (
    name TEXT PRIMARY KEY,
    tries INTEGER NOT NULL,
    reason TEXT NOT NULL,
    at TEXT NOT NULL
)
