"""Scan selected folders into the catalogue, one directory at a time."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import dataclass
from itertools import batched

from . import paths
from .classify import classify
from .db import transaction
from .enumerate import Entry, LocalFiles, entry_type, error_code

BATCH = 500


@dataclass(frozen=True, slots=True)
class Scope:
    path: str
    role: str = "source"
    recursive: bool = True


class Scanner:
    def __init__(self, db: sqlite3.Connection, files: LocalFiles | None = None, now=time.time):
        self.db = db
        self.files = files or LocalFiles()
        self.now = now

    def start(self, scopes: list[Scope], excludes: tuple[str, ...] = ()) -> int:
        """Record a new scan and queue its selected folders."""
        if not scopes:
            raise ValueError("select at least one folder")
        patterns = [*paths.DEFAULT_EXCLUDES, *excludes]
        with transaction(self.db) as db:
            scan_id = db.execute(
                "INSERT INTO scans(status, excludes, created_at) VALUES('pending', ?, ?)",
                (json.dumps(patterns), self.now()),
            ).lastrowid
            for scope in scopes:
                raw = paths.key(scope.path)
                db.execute(
                    "INSERT OR IGNORE INTO scan_scopes(scan_id, path, role, recursive) VALUES(?,?,?,?)",
                    (scan_id, raw, scope.role, scope.recursive),
                )
                db.execute("INSERT OR IGNORE INTO directories(path) VALUES(?)", (raw,))
                db.execute(
                    "INSERT OR IGNORE INTO scan_dirs(scan_id, path, root, recursive) VALUES(?,?,?,?)",
                    (scan_id, raw, raw, scope.recursive),
                )
        return scan_id

    def run(self, scan_id: int) -> str:
        """Work through the queue and return the final status."""
        self.db.execute("UPDATE scans SET status='running' WHERE scan_id=?", (scan_id,))
        patterns = json.loads(
            self.db.execute("SELECT excludes FROM scans WHERE scan_id=?", (scan_id,)).fetchone()[0]
        )
        while row := self.db.execute(
            "SELECT * FROM scan_dirs WHERE scan_id=? AND state='pending' ORDER BY path LIMIT 1", (scan_id,)
        ).fetchone():
            self._directory(scan_id, row, patterns)
        return self._finish(scan_id)

    def _directory(self, scan_id: int, row: sqlite3.Row, patterns: list[str]) -> None:
        path = paths.text(row["path"])
        with transaction(self.db) as db:
            enum = db.execute(
                "UPDATE counters SET value=value+1 WHERE name='enumeration' RETURNING value"
            ).fetchone()[0]
            dir_id = db.execute(
                "UPDATE directories SET last_attempt_at=? WHERE path=? RETURNING dir_id",
                (self.now(), row["path"]),
            ).fetchone()[0]
        try:
            for batch in batched(self.files.entries(path), BATCH):
                with transaction(self.db):
                    for entry in batch:
                        self._entry(scan_id, row, dir_id, enum, entry, patterns)
        except OSError as error:
            with transaction(self.db) as db:
                self._issue(scan_id, row["path"], error_code(error), "error", error.strerror or str(error))
                db.execute("UPDATE directories SET state='partial' WHERE dir_id=?", (dir_id,))
                db.execute(
                    "UPDATE scan_dirs SET state='error' WHERE scan_id=? AND path=?", (scan_id, row["path"])
                )
            return
        with transaction(self.db) as db:
            db.execute(
                "UPDATE directories SET state='complete', last_complete_at=? WHERE dir_id=?",
                (self.now(), dir_id),
            )
            db.execute("UPDATE scan_dirs SET state='done' WHERE scan_id=? AND path=?", (scan_id, row["path"]))

    def _entry(self, scan_id, row, dir_id: int, enum: int, entry: Entry, patterns: list[str]) -> None:
        raw = paths.key(entry.path)
        relative = os.path.relpath(entry.path, paths.text(row["root"]))
        if pattern := paths.excluded(entry.name, relative, patterns):
            self._issue(scan_id, raw, "excluded", "skip", pattern)
            return
        if entry.info is None:
            self._issue(scan_id, raw, error_code(entry.error), "error", entry.error.strerror or "")
            return
        kind = entry_type(entry.info)
        if kind == "link":
            self._issue(scan_id, raw, "link", "skip", "links and reparse points are not followed")
        elif kind == "special":
            self._issue(scan_id, raw, "special-file", "skip", "not a regular file")
        elif kind == "dir":
            self.db.execute(
                "INSERT INTO directories(path, last_enum) VALUES(?,?) "
                "ON CONFLICT(path) DO UPDATE SET last_enum=max(last_enum, excluded.last_enum)",
                (raw, enum),
            )
            if row["recursive"]:
                self.db.execute(
                    "INSERT OR IGNORE INTO scan_dirs(scan_id, path, root, recursive) VALUES(?,?,?,1)",
                    (scan_id, raw, row["root"]),
                )
        else:
            self._file(dir_id, enum, raw, entry)

    def _file(self, dir_id: int, enum: int, raw: bytes, entry: Entry) -> None:
        info, now = entry.info, self.now()
        kind, ext = classify(entry.name)
        self.db.execute(
            """INSERT INTO locations(dir_id, path, kind, ext, size, mtime_ns, ctime_ns, dev, ino, nlink,
                                     first_seen_at, last_seen_at, last_enum)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET dir_id=excluded.dir_id, size=excluded.size,
                 mtime_ns=excluded.mtime_ns, ctime_ns=excluded.ctime_ns, dev=excluded.dev, ino=excluded.ino,
                 nlink=excluded.nlink, state='present', last_seen_at=excluded.last_seen_at,
                 last_enum=max(last_enum, excluded.last_enum)""",
            (dir_id, raw, kind, ext, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
             str(info.st_dev), str(info.st_ino), info.st_nlink, now, now, enum),
        )

    def _issue(self, scan_id: int, raw: bytes, code: str, severity: str, detail: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO scan_issues VALUES(?,?,?,?,?)", (scan_id, raw, code, severity, detail)
        )

    def _finish(self, scan_id: int) -> str:
        with transaction(self.db) as db:
            errors = db.execute(
                "SELECT count(*) FROM scan_issues WHERE scan_id=? AND severity='error'", (scan_id,)
            ).fetchone()[0]
            status = "partial" if errors else "complete"
            db.execute(
                "UPDATE scans SET status=?, finished_at=? WHERE scan_id=?", (status, self.now(), scan_id)
            )
            db.execute("UPDATE scan_scopes SET status=? WHERE scan_id=?", (status, scan_id))
        return status
