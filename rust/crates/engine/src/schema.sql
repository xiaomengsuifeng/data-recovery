-- Each newly created private directory has exactly one session, never migrated in place.
PRAGMA application_id=1397248562;
PRAGMA user_version=1;
CREATE TABLE session(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    identity TEXT NOT NULL DEFAULT (lower(hex(randomblob(16)))),
    config TEXT NOT NULL,
    selection_generation INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE TABLE coverage(
    sequence INTEGER PRIMARY KEY,
    directory INTEGER,
    records INTEGER NOT NULL,
    end_of_directory INTEGER NOT NULL,
    checkpoint TEXT NOT NULL
) STRICT;
CREATE TABLE directories(
    record INTEGER PRIMARY KEY,
    prefix BLOB NOT NULL,
    discovered INTEGER NOT NULL REFERENCES coverage,
    finished INTEGER REFERENCES coverage
) STRICT;
CREATE TABLE diagnostics(
    sequence INTEGER NOT NULL REFERENCES coverage,
    reason TEXT NOT NULL,
    occurrences INTEGER NOT NULL,
    PRIMARY KEY(sequence,reason)
) STRICT;
CREATE TABLE candidates(
    row_no INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE CHECK(length(id)=64),
    sequence INTEGER NOT NULL REFERENCES coverage,
    inode TEXT NOT NULL,
    raw_path BLOB NOT NULL,
    original_path TEXT,
    name_key TEXT NOT NULL,
    size INTEGER NOT NULL CHECK(size>=0),
    mtime INTEGER NOT NULL,
    crtime INTEGER NOT NULL
) STRICT;
CREATE INDEX by_name ON candidates(name_key,id);
CREATE INDEX by_size ON candidates(size,id);
-- fls supplies a logical stream, not physical extents. Never invent a disk address.
CREATE TABLE ranges(
    row_no INTEGER PRIMARY KEY REFERENCES candidates,
    logical_start INTEGER NOT NULL,
    length INTEGER NOT NULL,
    physical_start INTEGER,
    kind TEXT NOT NULL
) STRICT;
CREATE TABLE selection(row_no INTEGER PRIMARY KEY REFERENCES candidates) STRICT;
