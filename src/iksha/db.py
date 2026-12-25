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


def open_catalogue(state_dir: str | Path, *, create: bool = False) -> sqlite3.Connection:
    """Open the catalogue. Check the folder with ``paths.check_state_outside`` before creating it."""
    state = Path(state_dir)
    path = state / FILE_NAME
    if not path.exists() and not create:
        raise CatalogueError(f"no catalogue in {state}; run a scan first")
    if create:
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix" and not path.exists():
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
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
        _migrate(db)
    except sqlite3.DatabaseError as error:
        db.close()
        raise CatalogueError(f"cannot open {path}: {error}") from error
    except BaseException:
        db.close()
        raise
    return db
