-- Public archive images found for an object, and the owner's own photos.
CREATE TABLE archive_searches (
    object TEXT NOT NULL,
    source TEXT NOT NULL,
    searched_at TEXT NOT NULL,
    found INTEGER NOT NULL,
    PRIMARY KEY (object, source)
);

CREATE TABLE archive_images (
    id TEXT PRIMARY KEY,
    object TEXT NOT NULL,
    source TEXT NOT NULL,
    place INTEGER NOT NULL,
    details TEXT NOT NULL,
    preview_bytes INTEGER NOT NULL
);

CREATE INDEX archive_images_by_object ON archive_images (object, source);

-- One row for each file in the owner's folder. photo_id comes from the contents, so a photo that
-- is renamed or moved keeps its tag.
CREATE TABLE photo_files (
    file TEXT PRIMARY KEY,
    bytes INTEGER NOT NULL,
    modified REAL NOT NULL,
    photo_id TEXT,
    problem TEXT,
    details TEXT,
    seen_at TEXT NOT NULL
);

CREATE INDEX photo_files_by_id ON photo_files (photo_id);

-- What the owner said. Kept even if the file goes away.
CREATE TABLE photo_tags (
    photo_id TEXT PRIMARY KEY,
    object TEXT,
    telescope TEXT,
    at TEXT NOT NULL
)
