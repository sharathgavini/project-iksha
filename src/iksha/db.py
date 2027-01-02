"""SQLite storage: opening, migrations and explicit transactions."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

FILE_NAME = "catalogue.iksha.db"
APPLICATION_ID = 0x494B5348  # "IKSH"


class CatalogueError(RuntimeError):
    pass


# Append only. Paths are raw bytes, because file names need not be valid Unicode.
# Device and inode numbers are text, because Windows values exceed 63 bits.
MIGRATIONS: list[tuple[str, ...]] = [
    (
        """CREATE TABLE scans(
            scan_id INTEGER PRIMARY KEY,
            status TEXT NOT NULL CHECK(status IN
                ('pending','running','paused','partial','complete','cancelled')),
            excludes TEXT NOT NULL,
            created_at REAL NOT NULL,
            finished_at REAL)""",
        """CREATE TABLE scan_scopes(
            scan_id INTEGER NOT NULL REFERENCES scans,
            path BLOB NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('source','target')),
            recursive INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            PRIMARY KEY(scan_id, path, role)) WITHOUT ROWID""",
        """CREATE TABLE scan_dirs(
            scan_id INTEGER NOT NULL REFERENCES scans,
            path BLOB NOT NULL,
            root BLOB NOT NULL,
            recursive INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','done','error')),
            PRIMARY KEY(scan_id, path)) WITHOUT ROWID""",
        "CREATE INDEX scan_dirs_state ON scan_dirs(scan_id, state, path)",
        """CREATE TABLE scan_issues(
            scan_id INTEGER NOT NULL REFERENCES scans,
            path BLOB NOT NULL,
            code TEXT NOT NULL,
            severity TEXT NOT NULL CHECK(severity IN ('skip','error')),
            detail TEXT NOT NULL,
            PRIMARY KEY(scan_id, path, code)) WITHOUT ROWID""",
        """CREATE TABLE directories(
            dir_id INTEGER PRIMARY KEY,
            path BLOB NOT NULL UNIQUE,
            state TEXT NOT NULL DEFAULT 'unscanned',
            dev TEXT,
            last_attempt_at REAL,
            last_complete_at REAL,
            last_enum INTEGER NOT NULL DEFAULT 0)""",
        """CREATE TABLE locations(
            location_id INTEGER PRIMARY KEY,
            dir_id INTEGER NOT NULL REFERENCES directories,
            path BLOB NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            ext TEXT NOT NULL,
            size INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            ctime_ns INTEGER NOT NULL,
            dev TEXT NOT NULL,
            ino TEXT NOT NULL,
            nlink INTEGER NOT NULL,
            state TEXT NOT NULL DEFAULT 'present' CHECK(state IN ('present','missing')),
            first_seen_at REAL NOT NULL,
            last_seen_at REAL NOT NULL,
            last_enum INTEGER NOT NULL)""",
        "CREATE INDEX locations_dir ON locations(dir_id, last_enum)",
        "CREATE TABLE counters(name TEXT PRIMARY KEY, value INTEGER NOT NULL) WITHOUT ROWID",
        "INSERT INTO counters VALUES('enumeration', 0)",
    ),
    (
        "ALTER TABLE scans ADD COLUMN owner TEXT",
        "ALTER TABLE scans ADD COLUMN heartbeat REAL",
        "ALTER TABLE scans ADD COLUMN request TEXT",
        "ALTER TABLE scans ADD COLUMN accept_empty INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE scan_scopes ADD COLUMN identity TEXT",
        # NULL until the parent folder itself has been listed.
        "ALTER TABLE directories ADD COLUMN parent_id INTEGER REFERENCES directories",
        "CREATE INDEX directories_parent ON directories(parent_id, path)",
        "ALTER TABLE scan_scopes ADD COLUMN finished_at REAL",
        """CREATE TABLE scan_changes(
            scan_id INTEGER NOT NULL REFERENCES scans,
            path BLOB NOT NULL,
            change TEXT NOT NULL CHECK(change IN ('added','modified','metadata','missing','reappeared')),
            old_size INTEGER,
            new_size INTEGER,
            PRIMARY KEY(scan_id, path)) WITHOUT ROWID""",
        """CREATE TABLE roots(
            path BLOB PRIMARY KEY,
            online INTEGER NOT NULL,
            last_attempt_at REAL NOT NULL,
            last_online_at REAL) WITHOUT ROWID""",
    ),
    (
        """CREATE TABLE contents(
            content_id INTEGER PRIMARY KEY,
            algorithm TEXT NOT NULL,
            digest BLOB NOT NULL,
            size INTEGER NOT NULL,
            UNIQUE(algorithm, digest, size))""",
        # The content link is valid only for the size and times stored in the same row.
        "ALTER TABLE locations ADD COLUMN content_id INTEGER REFERENCES contents",
        "ALTER TABLE locations ADD COLUMN content_read_at REAL",
        "ALTER TABLE locations ADD COLUMN read_error TEXT",
        # Set when a read noticed a change that no scan has reported yet.
        "ALTER TABLE locations ADD COLUMN unreported_size INTEGER",
        "ALTER TABLE locations ADD COLUMN group_key TEXT",
        "CREATE INDEX locations_content ON locations(content_id)",
        "CREATE INDEX locations_size ON locations(size)",
        "CREATE INDEX locations_group ON locations(dir_id, group_key)",
        """CREATE TABLE content_history(
            location_id INTEGER NOT NULL REFERENCES locations,
            content_id INTEGER NOT NULL REFERENCES contents,
            first_read_at REAL NOT NULL,
            last_read_at REAL NOT NULL,
            PRIMARY KEY(location_id, content_id)) WITHOUT ROWID""",
        """CREATE TABLE comparisons(
            first_id INTEGER NOT NULL REFERENCES locations,
            second_id INTEGER NOT NULL REFERENCES locations,
            compared_at REAL NOT NULL,
            PRIMARY KEY(first_id, second_id), CHECK(first_id < second_id)) WITHOUT ROWID""",
        "CREATE INDEX comparisons_second ON comparisons(second_id)",
        """CREATE TRIGGER comparison_voided AFTER UPDATE OF content_id ON locations
           WHEN OLD.content_id IS NOT NEW.content_id BEGIN
             DELETE FROM comparisons WHERE first_id=OLD.location_id;
             DELETE FROM comparisons WHERE second_id=OLD.location_id;
           END""",
        """CREATE TABLE protections(
            path BLOB PRIMARY KEY,
            reason TEXT NOT NULL,
            created_at REAL NOT NULL) WITHOUT ROWID""",
        """CREATE TABLE stage_results(
            result_id INTEGER PRIMARY KEY,
            content_id INTEGER NOT NULL REFERENCES contents,
            stage TEXT NOT NULL,
            version TEXT NOT NULL,
            settings TEXT NOT NULL,
            inputs TEXT NOT NULL,
            context TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('running','done','failed')),
            owner TEXT,
            lease_until REAL,
            attempts INTEGER NOT NULL DEFAULT 1,
            output TEXT,
            output_hash TEXT,
            error TEXT,
            finished_at REAL,
            UNIQUE(content_id, stage, version, settings, inputs, context))""",
    ),
    (
        # location_id is 0 for a decision about the whole group, or the copy to keep.
        """CREATE TABLE decisions(
            content_id INTEGER NOT NULL REFERENCES contents,
            location_id INTEGER NOT NULL,
            decision TEXT NOT NULL CHECK(decision IN ('dismiss','revisit','keep')),
            known_copies INTEGER NOT NULL,
            decided_at REAL NOT NULL,
            PRIMARY KEY(content_id, location_id),
            CHECK((decision='keep') = (location_id<>0))) WITHOUT ROWID""",
    ),
    (
        # Microseconds from the start of the recording. The start is included and the end is not.
        """CREATE TABLE clips(
            clip_id INTEGER PRIMARY KEY,
            content_id INTEGER NOT NULL REFERENCES contents,
            start_us INTEGER NOT NULL CHECK(start_us>=0),
            end_us INTEGER NOT NULL,
            note TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            CHECK(end_us>start_us))""",
        "CREATE INDEX clips_content ON clips(content_id, start_us)",
        """CREATE TABLE clip_labels(
            clip_id INTEGER NOT NULL REFERENCES clips,
            label TEXT NOT NULL,
            PRIMARY KEY(clip_id, label)) WITHOUT ROWID""",
        "CREATE INDEX clip_labels_label ON clip_labels(label, clip_id)",
        "CREATE INDEX content_history_content ON content_history(content_id)",
    ),
    (
        """CREATE TABLE content_events(
            content_id INTEGER PRIMARY KEY REFERENCES contents,
            name TEXT NOT NULL,
            named_at REAL NOT NULL)""",
    ),
    (
        # first and last are times as the camera wrote them. Without them the whole camera is corrected.
        """CREATE TABLE clock_corrections(
            correction_id INTEGER PRIMARY KEY,
            camera TEXT NOT NULL,
            first TEXT,
            last TEXT,
            seconds INTEGER NOT NULL,
            made_at REAL NOT NULL,
            CHECK((first IS NULL) = (last IS NULL)))""",
    ),
    (
        # A digest of a few small parts. Different samples prove different contents. Equal ones prove nothing.
        "ALTER TABLE locations ADD COLUMN sample BLOB",
        "DROP INDEX locations_size",
        "CREATE INDEX locations_size ON locations(size, sample)",
    ),
    (
        """CREATE TABLE review_decisions(
            content_id INTEGER PRIMARY KEY REFERENCES contents,
            decision TEXT NOT NULL CHECK(decision IN ('keep','discard','unsure')),
            decided_at REAL NOT NULL)""",
    ),
    (
        # Where the owner wants to keep a file that has copies elsewhere. A lower position wins.
        """CREATE TABLE main_folders(
            path BLOB PRIMARY KEY,
            position INTEGER NOT NULL UNIQUE)""",
    ),
]


@contextmanager
def transaction(db: sqlite3.Connection):
    """One write transaction. Rolls back on any exception, including interruption."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _migrate(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS):
        return
    with transaction(db):  # The lock also serialises two processes that open an old file together.
        version = db.execute("PRAGMA user_version").fetchone()[0]
        for number in range(version, len(MIGRATIONS)):
            for statement in MIGRATIONS[number]:
                db.execute(statement)
        db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
        db.execute(f"PRAGMA application_id = {APPLICATION_ID}")


def open_catalogue(state_dir: str | Path, *, create: bool = False, shared: bool = False,
                   upgrade: bool = True) -> sqlite3.Connection:
    """Open the catalogue. Check the folder with ``paths.check_state_outside`` before creating it.

    ``upgrade=False`` keeps the format of an older version, so that it can be copied before anything changes it.
    """
    state = Path(state_dir)
    path = state / FILE_NAME
    if not path.exists() and not create:
        raise CatalogueError(f"no catalogue in {state}; run a scan first")
    if create:
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix" and not path.exists():
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=not shared)
    try:
        db.row_factory = sqlite3.Row
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise CatalogueError("this catalogue was written by a newer version of Iksha")
        app = db.execute("PRAGMA application_id").fetchone()[0]
        tables = db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if tables and app != APPLICATION_ID:
            raise CatalogueError(f"{path} is not an Iksha catalogue")
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")
        if upgrade:
            _migrate(db)
    except sqlite3.DatabaseError as error:
        db.close()
        raise CatalogueError(f"cannot open {path}: {error}") from error
    except BaseException:
        db.close()
        raise
    return db
