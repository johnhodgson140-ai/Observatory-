CREATE TABLE events (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    type TEXT NOT NULL,
    status TEXT NOT NULL,
    sort_time TEXT NOT NULL,
    strength REAL NOT NULL,
    updated_at TEXT NOT NULL,
    body TEXT NOT NULL,
    original TEXT NOT NULL,
    UNIQUE (source, source_key)
);
CREATE INDEX events_by_time ON events (sort_time DESC, id DESC);
CREATE INDEX events_by_type ON events (type, sort_time);

CREATE TABLE event_changes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES events (id),
    kind TEXT NOT NULL,
    at TEXT NOT NULL,
    body TEXT NOT NULL,
    original TEXT NOT NULL
);

CREATE TABLE snapshots (
    name TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    etag TEXT,
    last_modified TEXT,
    body TEXT NOT NULL
);

CREATE TABLE kp_intervals (
    start TEXT PRIMARY KEY,
    kp REAL,
    alert_k REAL
);

CREATE TABLE noaa_messages (
    id INTEGER PRIMARY KEY,
    ref TEXT NOT NULL,
    issued TEXT NOT NULL,
    message TEXT NOT NULL,
    event_key TEXT,
    UNIQUE (ref, message)
);

CREATE TABLE sun_images (
    id INTEGER PRIMARY KEY,
    wavelength TEXT NOT NULL,
    file TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    etag TEXT,
    last_modified TEXT,
    fetched_at TEXT NOT NULL
);
CREATE INDEX sun_images_newest ON sun_images (wavelength, fetched_at DESC);
