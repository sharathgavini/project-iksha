"""Scan selected folders into the catalogue, one directory at a time.

A scan is a durable queue of directories. Each directory is finished in one transaction, so a
crashed or paused scan resumes with the directories that are still queued. Files are marked
missing only after their folder was listed completely and each absence was checked again.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import batched

from . import paths
from .classify import classify
from .companions import group_key
from .db import transaction
from .enumerate import Entry, LocalFiles, Suspicious, entry_type, error_code, signature
from .ownership import new_owner, process_gone

BATCH = 500
LEASE_SECONDS = 120
ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class Scope:
    path: str
    role: str = "source"
    recursive: bool = True


class ScanBusy(RuntimeError):
    """Another live process owns this scan, or it can no longer be resumed."""


class _Stop(Exception):
    """The user asked for a pause or a cancellation."""


class _Offline(Exception):
    """A selected folder stopped being reachable."""


def _identity(info: os.stat_result) -> str:
    return f"{info.st_dev}:{info.st_ino}"


class Scanner:
    def __init__(self, db: sqlite3.Connection, files: LocalFiles | None = None, now=time.time, sleep=time.sleep):
        self.db = db
        self.files = files or LocalFiles()
        self.now = now
        self.sleep = sleep
        self.owner = new_owner()

    # Starting, claiming and stopping

    def start(self, scopes: list[Scope], excludes: tuple[str, ...] = (), *, accept_empty: bool = False) -> int:
        """Record a new scan and queue its selected folders. Overlapping selections share one queue."""
        if not scopes:
            raise ValueError("select at least one folder")
        patterns = [*paths.DEFAULT_EXCLUDES, *excludes]
        with transaction(self.db) as db:
            scan_id = db.execute(
                "INSERT INTO scans(status, excludes, created_at, accept_empty) VALUES('pending', ?, ?, ?)",
                (json.dumps(patterns), self.now(), accept_empty),
            ).lastrowid
            for scope in scopes:
                raw = paths.key(scope.path)
                db.execute(
                    "INSERT INTO scan_scopes(scan_id, path, role, recursive) VALUES(?,?,?,?) "
                    "ON CONFLICT DO UPDATE SET recursive=max(recursive, excluded.recursive)",
                    (scan_id, raw, scope.role, scope.recursive),
                )
                db.execute("INSERT OR IGNORE INTO directories(path) VALUES(?)", (raw,))
                outer = _covering_scope(scope, scopes, patterns)
                db.execute(
                    "INSERT INTO scan_dirs(scan_id, path, root, recursive) VALUES(?,?,?,?) "
                    "ON CONFLICT DO UPDATE SET recursive=max(recursive, excluded.recursive)",
                    (scan_id, raw, paths.key(outer.path), outer.recursive),
                )
        return scan_id

    def run(self, scan_id: int) -> str:
        """Run or resume a scan and return its resulting status."""
        self._claim(scan_id)
        row = self.db.execute("SELECT excludes, accept_empty FROM scans WHERE scan_id=?", (scan_id,)).fetchone()
        patterns, accept_empty = json.loads(row["excludes"]), bool(row["accept_empty"])
        try:
            offline = self._check_roots(scan_id)
            while row := self._next(scan_id, offline):
                try:
                    self._directory(scan_id, row, patterns, accept_empty)
                except _Offline as reason:
                    offline.add(row["root"])
                    self._set_offline(scan_id, row["root"], str(reason))
            return self._finish(scan_id, offline)
        except _Stop as stop:
            return self._release(scan_id, str(stop))
        except KeyboardInterrupt:
            self._release(scan_id, "paused")
            raise

    def request(self, scan_id: int, action: str) -> None:
        """Ask for 'pause' or 'cancel'. A live worker stops at its next step."""
        status = {"pause": "paused", "cancel": "cancelled"}[action]
        with transaction(self.db) as db:
            row = db.execute("SELECT status, owner, heartbeat FROM scans WHERE scan_id=?", (scan_id,)).fetchone()
            if row is None:
                raise LookupError(f"no scan {scan_id}")
            if row["status"] == "running" and not self._abandoned(row):
                db.execute("UPDATE scans SET request=? WHERE scan_id=?", (status, scan_id))
            elif row["status"] in ("complete", "cancelled"):
                raise ScanBusy(f"scan {scan_id} is already {row['status']}")
            else:
                db.execute("UPDATE scans SET status=?, owner=NULL WHERE scan_id=?", (status, scan_id))

    def _abandoned(self, row: sqlite3.Row) -> bool:
        return row["owner"] is None or row["heartbeat"] < self.now() - LEASE_SECONDS or process_gone(row["owner"])

    def _claim(self, scan_id: int) -> None:
        with transaction(self.db) as db:
            row = db.execute("SELECT status, owner, heartbeat FROM scans WHERE scan_id=?", (scan_id,)).fetchone()
            if row is None:
                raise LookupError(f"no scan {scan_id}")
            if row["status"] in ("complete", "cancelled"):
                raise ScanBusy(f"scan {scan_id} is {row['status']}; start a new scan instead")
            if row["status"] == "running" and not self._abandoned(row):
                raise ScanBusy(f"scan {scan_id} is running in another process")
            db.execute(
                "UPDATE scans SET status='running', owner=?, heartbeat=?, request=NULL, finished_at=NULL "
                "WHERE scan_id=?", (self.owner, self.now(), scan_id),
            )
            # Failed folders get another try, and their old errors no longer describe this attempt.
            db.execute("UPDATE scan_dirs SET state='pending' WHERE scan_id=? AND state='error'", (scan_id,))
            db.execute("DELETE FROM scan_issues WHERE scan_id=? AND severity='error'", (scan_id,))
            db.execute("UPDATE scan_scopes SET status='running' WHERE scan_id=?", (scan_id,))

    @contextmanager
    def _step(self, scan_id: int):
        """A write transaction that also proves this process still owns the scan."""
        with transaction(self.db) as db:
            row = db.execute(
                "UPDATE scans SET heartbeat=? WHERE scan_id=? AND owner=? AND status='running' RETURNING request",
                (self.now(), scan_id, self.owner),
            ).fetchone()
            if row is None:
                raise ScanBusy(f"scan {scan_id} was taken over by another process")
            if row["request"]:
                raise _Stop(row["request"])
            yield db

    def _release(self, scan_id: int, status: str) -> str:
        with transaction(self.db) as db:
            db.execute(
                "UPDATE scans SET status=?, owner=NULL, request=NULL WHERE scan_id=? AND owner=?",
                (status, scan_id, self.owner),
            )
        return status

    # Reachability of the selected folders

    def _check_roots(self, scan_id: int) -> set[bytes]:
        offline = set()
        for raw in [r[0] for r in self.db.execute(
            "SELECT path FROM scan_scopes WHERE scan_id=? UNION SELECT root FROM scan_dirs WHERE scan_id=?",
            (scan_id, scan_id),
        )]:
            try:
                info = self.files.lstat(paths.text(raw))
                if entry_type(info) != "dir":
                    raise NotADirectoryError(20, "not a folder")
            except OSError as error:
                offline.add(raw)
                self._set_offline(scan_id, raw, error.strerror or str(error))
                continue
            with self._step(scan_id) as db:
                db.execute("UPDATE scan_scopes SET identity=? WHERE scan_id=? AND path=?",
                           (_identity(info), scan_id, raw))
                now = self.now()
                db.execute(
                    "INSERT INTO roots VALUES(?,1,?,?) ON CONFLICT DO UPDATE "
                    "SET online=1, last_attempt_at=excluded.last_attempt_at, last_online_at=excluded.last_online_at",
                    (raw, now, now),
                )
        return offline

    def _set_offline(self, scan_id: int, raw: bytes, reason: str) -> None:
        with self._step(scan_id) as db:
            self._issue(scan_id, raw, "offline", "error", reason)
            db.execute(
                "INSERT INTO roots VALUES(?,0,?,NULL) ON CONFLICT DO UPDATE "
                "SET online=0, last_attempt_at=excluded.last_attempt_at", (raw, self.now()),
            )

    def _root_is_same(self, scan_id: int, raw: bytes) -> bool:
        known = self.db.execute(
            "SELECT identity FROM scan_scopes WHERE scan_id=? AND path=?", (scan_id, raw)
        ).fetchone()[0]
        try:
            return _identity(self.files.lstat(paths.text(raw))) == known
        except OSError:
            return False

    def _is_gone(self, raw: bytes) -> bool:
        try:
            self.files.lstat(paths.text(raw))
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError:
            pass
        return False

    # One directory

    def _next(self, scan_id: int, offline: set[bytes]) -> sqlite3.Row | None:
        marks = ",".join("?" * len(offline))
        return self.db.execute(
            "SELECT * FROM scan_dirs WHERE scan_id=? AND state='pending' "
            f"AND root NOT IN ({marks}) ORDER BY path LIMIT 1", (scan_id, *offline),
        ).fetchone()

    def _directory(self, scan_id: int, row: sqlite3.Row, patterns: list[str], accept_empty: bool) -> None:
        for attempt in range(1, ATTEMPTS + 1):
            try:
                self._list(scan_id, row, patterns, accept_empty)
                return
            except OSError as error:
                if not self._root_is_same(scan_id, row["root"]):
                    raise _Offline(error.strerror or "folder is no longer reachable") from error
                code = error_code(error)
                if code == "vanished" and not self._is_gone(row["path"]):
                    code = "io-error"
                if code == "io-error" and attempt < ATTEMPTS:
                    self.sleep(0.5 * 2**attempt)
                    continue
                with self._step(scan_id) as db:
                    if code == "vanished":  # Deleted after its parent was listed. The root is still there.
                        self._mark_folder_missing(scan_id, row["path"])
                        state = "done"
                    else:
                        self._issue(scan_id, row["path"], code, "error", error.strerror or str(error))
                        db.execute("UPDATE directories SET state='partial', last_attempt_at=? WHERE path=?",
                                   (self.now(), row["path"]))
                        state = "error"
                    self._set_dir(scan_id, row["path"], state)
                return

    def _list(self, scan_id: int, row: sqlite3.Row, patterns: list[str], accept_empty: bool) -> None:
        path = paths.text(row["path"])
        before = self.files.lstat(path)
        with self._step(scan_id) as db:
            enum = db.execute(
                "UPDATE counters SET value=value+1 WHERE name='enumeration' RETURNING value"
            ).fetchone()[0]
            folder = db.execute(
                "UPDATE directories SET last_attempt_at=? WHERE path=? RETURNING *", (self.now(), row["path"])
            ).fetchone()
        dir_id = folder["dir_id"]
        entries = failures = 0
        for batch in batched(self.files.entries(path), BATCH):
            with self._step(scan_id):
                for entry in batch:
                    entries += 1
                    failures += self._entry(scan_id, row, dir_id, enum, entry, patterns)

        if not entries and not accept_empty:
            remounted = folder["dev"] not in (None, str(before.st_dev))
            if (row["path"] == row["root"] or remounted) and self._has_known_children(dir_id, row["path"]):
                # An unmounted share usually looks like an empty folder.
                if row["path"] == row["root"]:
                    raise _Offline("folder is empty but had files before; use --accept-empty if this is intended")
                raise Suspicious(None, "mounted folder is empty but had files before")

        gone = self._confirm_absent(row, dir_id, enum, patterns)
        if gone and _identity(self.files.lstat(path)) != _identity(before):
            raise Suspicious(None, "folder was replaced during the scan")
        if gone and not self._root_is_same(scan_id, row["root"]):
            raise _Offline("folder disappeared during the scan")
        with self._step(scan_id) as db:
            for raw, is_dir in gone:
                if is_dir:
                    self._mark_folder_missing(scan_id, raw)
                else:
                    self._mark_missing(scan_id, "path = ?", (raw,))
            if failures:
                db.execute("UPDATE directories SET state='partial', dev=? WHERE dir_id=?",
                           (str(before.st_dev), dir_id))
            else:
                db.execute("UPDATE directories SET state='complete', dev=?, last_complete_at=? WHERE dir_id=?",
                           (str(before.st_dev), self.now(), dir_id))
            self._set_dir(scan_id, row["path"], "error" if failures else "done")

    def _set_dir(self, scan_id: int, raw: bytes, state: str) -> None:
        self.db.execute("UPDATE scan_dirs SET state=? WHERE scan_id=? AND path=?", (state, scan_id, raw))

    def _entry(self, scan_id, row, dir_id: int, enum: int, entry: Entry, patterns: list[str]) -> bool:
        """Store one entry. Return True if it could not be read."""
        raw = paths.key(entry.path)
        if pattern := _excluded(entry.path, row["root"], patterns):
            self._issue(scan_id, raw, "excluded", "skip", pattern)
            return False
        if entry.info is None:
            code = error_code(entry.error)
            if code == "vanished":
                return False
            self._issue(scan_id, raw, code, "error", entry.error.strerror or "")
            return True
        kind = entry_type(entry.info)
        if kind == "link":
            self._issue(scan_id, raw, "link", "skip", "links and reparse points are not followed")
        elif kind == "special":
            self._issue(scan_id, raw, "special-file", "skip", "not a regular file")
        elif kind == "dir":
            self.db.execute(
                "INSERT INTO directories(path, parent_id, last_enum) VALUES(?,?,?) ON CONFLICT(path) DO UPDATE SET "
                "parent_id=excluded.parent_id, last_enum=max(last_enum, excluded.last_enum), "
                "state=CASE state WHEN 'missing' THEN 'unscanned' ELSE state END",
                (raw, dir_id, enum),
            )
            if row["recursive"]:
                self.db.execute(
                    "INSERT OR IGNORE INTO scan_dirs(scan_id, path, root, recursive) VALUES(?,?,?,1)",
                    (scan_id, raw, row["root"]),
                )
        else:
            self._file(scan_id, dir_id, enum, raw, entry)
        return False

    def _file(self, scan_id: int, dir_id: int, enum: int, raw: bytes, entry: Entry) -> None:
        info, now = entry.info, self.now()
        old = self.db.execute(
            "SELECT size, mtime_ns, ctime_ns, state, unreported_size FROM locations WHERE path=?", (raw,)
        ).fetchone()
        size, mtime, ctime = signature(info)
        if old is None:
            change = "added"
        elif old["state"] == "missing":
            change = "reappeared"
        elif old["unreported_size"] is not None or (old["size"], old["mtime_ns"]) != (size, mtime):
            change = "modified"
        elif old["ctime_ns"] != ctime:
            change = "metadata"
        else:
            change = None
        if change:
            old_size = None
            if old:
                old_size = old["size"] if old["unreported_size"] is None else old["unreported_size"]
            self.db.execute(
                "INSERT INTO scan_changes VALUES(?,?,?,?,?) ON CONFLICT DO UPDATE SET new_size=excluded.new_size, "
                "change=CASE WHEN change IN ('missing','metadata') THEN excluded.change ELSE change END",
                (scan_id, raw, change, old_size, size),
            )
        label = paths.show(entry.name)  # Text columns cannot hold undecodable names.
        kind, ext = classify(label)
        self.db.execute(
            """INSERT INTO locations(dir_id, path, kind, ext, size, mtime_ns, ctime_ns, dev, ino, nlink,
                                     first_seen_at, last_seen_at, last_enum, group_key)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET
                 content_id=CASE WHEN size=excluded.size AND mtime_ns=excluded.mtime_ns
                   AND ctime_ns=excluded.ctime_ns THEN content_id END,
                 sample=CASE WHEN size=excluded.size AND mtime_ns=excluded.mtime_ns
                   AND ctime_ns=excluded.ctime_ns THEN sample END,
                 read_error=NULL, unreported_size=NULL, group_key=excluded.group_key,
                 kind=excluded.kind, ext=excluded.ext, dir_id=excluded.dir_id, size=excluded.size,
                 mtime_ns=excluded.mtime_ns, ctime_ns=excluded.ctime_ns, dev=excluded.dev, ino=excluded.ino,
                 nlink=excluded.nlink, state='present', last_seen_at=excluded.last_seen_at,
                 last_enum=max(last_enum, excluded.last_enum)""",
            (dir_id, raw, kind, ext, size, mtime, ctime, str(info.st_dev), str(info.st_ino), info.st_nlink,
             now, now, enum, group_key(label)),
        )

    def _issue(self, scan_id: int, raw: bytes, code: str, severity: str, detail: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO scan_issues VALUES(?,?,?,?,?)", (scan_id, raw, code, severity, detail)
        )

    # Reconciling what was not seen

    def _has_known_children(self, dir_id: int, raw: bytes) -> bool:
        low, high = paths.prefix_range(paths.text(raw))
        return self.db.execute(
            "SELECT EXISTS(SELECT 1 FROM locations WHERE path>=? AND path<? AND state='present')", (low, high)
        ).fetchone()[0] == 1

    def _confirm_absent(self, row, dir_id: int, enum: int, patterns: list[str]) -> list[tuple[bytes, bool]]:
        """Known children this listing did not show, limited to those that are provably gone."""
        low, high = paths.prefix_range(paths.text(row["path"]))
        unseen = [(r["path"], False) for r in self.db.execute(
            "SELECT path FROM locations WHERE dir_id=? AND last_enum<? AND state='present'", (dir_id, enum))]
        unseen += [(r["path"], True) for r in self.db.execute(
            "SELECT path FROM directories WHERE parent_id=? AND last_enum<? AND state<>'missing'", (dir_id, enum))]
        # Folders selected directly in the past, whose own parent was never listed.
        unseen += [(r["path"], True) for r in self.db.execute(
            "SELECT path FROM directories WHERE parent_id IS NULL AND path>=? AND path<? AND state<>'missing'",
            (low, high))]
        gone = []
        for raw, is_dir in unseen:
            path = paths.text(raw)
            if _excluded_below(path, paths.text(row["root"]), patterns):
                continue
            try:
                info = self.files.lstat(path)
            except (FileNotFoundError, NotADirectoryError):
                gone.append((raw, is_dir))
            except OSError:
                continue
            else:
                if stat.S_ISDIR(info.st_mode) != is_dir or entry_type(info) == "link":
                    gone.append((raw, is_dir))
        return gone

    def _mark_missing(self, scan_id: int, where: str, values: tuple) -> None:
        self.db.execute(
            f"""INSERT INTO scan_changes SELECT ?, path, 'missing', size, NULL FROM locations
                WHERE {where} AND state='present'
                ON CONFLICT DO UPDATE SET new_size=NULL,
                  change=CASE change WHEN 'added' THEN 'added' ELSE 'missing' END""",
            (scan_id, *values),
        )
        # Added and removed within the same scan: no net change.
        self.db.execute(
            f"DELETE FROM scan_changes WHERE scan_id=? AND {where} AND change='added' AND new_size IS NULL",
            (scan_id, *values),
        )
        self.db.execute(f"UPDATE locations SET state='missing' WHERE {where} AND state='present'", values)

    def _mark_folder_missing(self, scan_id: int, raw: bytes) -> None:
        below = paths.prefix_range(paths.text(raw))
        self._mark_missing(scan_id, "path>=? AND path<?", below)
        self.db.execute(
            "UPDATE directories SET state='missing' WHERE path=? OR (path>=? AND path<?)", (raw, *below)
        )

    # Finishing

    def _finish(self, scan_id: int, offline: set[bytes]) -> str:
        with self._step(scan_id) as db:
            clean = True
            for scope in db.execute("SELECT path, role FROM scan_scopes WHERE scan_id=?", (scan_id,)).fetchall():
                path = paths.text(scope["path"])
                low, high = paths.prefix_range(path)
                unfinished = any(
                    db.execute(
                        f"SELECT EXISTS(SELECT 1 FROM {table} WHERE scan_id=? AND {condition} "
                        "AND (path=? OR (path>=? AND path<?)))", (scan_id, scope["path"], low, high),
                    ).fetchone()[0]
                    for table, condition in (("scan_dirs", "state<>'done'"), ("scan_issues", "severity='error'"))
                )
                if any(paths.contains(paths.text(root), path) for root in offline):
                    status = "offline"
                else:
                    status = "partial" if unfinished else "complete"
                clean &= status == "complete"
                db.execute(
                    "UPDATE scan_scopes SET status=?, finished_at=? WHERE scan_id=? AND path=? AND role=?",
                    (status, self.now(), scan_id, scope["path"], scope["role"]),
                )
            status = "complete" if clean else "partial"
            db.execute("UPDATE scans SET status=?, finished_at=?, owner=NULL WHERE scan_id=?",
                       (status, self.now(), scan_id))
        return status


def _excluded(path: str, root: bytes, patterns: list[str]) -> str | None:
    return paths.excluded(os.path.basename(path), os.path.relpath(path, paths.text(root)), patterns)


def _excluded_below(path: str, root: str, patterns: list[str]) -> bool:
    """Whether the path or any folder between it and the root is excluded."""
    while path != root:
        if _excluded(path, paths.key(root), patterns):
            return True
        path = os.path.dirname(path)
    return False


def _covering_scope(scope: Scope, scopes: list[Scope], patterns: list[str]) -> Scope:
    """The outermost recursive selection whose traversal reaches this one, or the selection itself."""
    for outer in sorted(scopes, key=lambda s: len(s.path)):
        if outer.path == scope.path or not outer.recursive or not paths.contains(outer.path, scope.path):
            continue
        if not _excluded_below(scope.path, outer.path, patterns):
            return outer
    return scope
