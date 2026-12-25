"""Identify file contents: guarded reads, full digests and byte comparison."""

from __future__ import annotations

import errno
import hashlib
import os
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO

from . import paths
from .db import transaction
from .enumerate import LocalFiles, error_code, signature

ALGORITHM = "sha256-full-v1"
CHUNK = 1 << 20
ATTEMPTS = 3


class Unstable(OSError):
    """The file changed while it was being read."""


@contextmanager
def guarded(files: LocalFiles, path: str) -> Iterator[tuple[BinaryIO, os.stat_result]]:
    """Open a file and fail afterwards if it changed or was replaced while in use."""
    with files.open(path) as handle:
        before = os.fstat(handle.fileno())
        yield handle, before
        after, named = os.fstat(handle.fileno()), files.lstat(path)
        if not signature(before) == signature(after) == signature(named) or not os.path.samestat(before, named):
            raise Unstable(errno.EAGAIN, "file changed while it was being read", path)


def chunks(handle: BinaryIO) -> Iterator[bytes]:
    while block := handle.read(CHUNK):
        yield block


def scope_filter(folders: list[str] | None, column: str = "path") -> tuple[str, list[bytes]]:
    """SQL condition limiting rows to the given files or folders."""
    if not folders:
        return "1", []
    parts, values = [], []
    for folder in folders:
        parts.append(f"({column}=? OR ({column}>=? AND {column}<?))")
        values += [paths.key(folder), *paths.prefix_range(folder)]
    return "(" + " OR ".join(parts) + ")", values


class ContentReader:
    """Reads catalogued files only. Every method commits after each file, so work can be interrupted."""

    def __init__(self, db: sqlite3.Connection, files: LocalFiles | None = None, now=time.time, sleep=time.sleep):
        self.db, self.files, self.now, self.sleep = db, files or LocalFiles(), now, sleep
        self.bytes_read = 0
        self._dead: set[bytes] = set()

    def fingerprint(self, folders: list[str] | None = None, *, every_file: bool = False, full: bool = False) -> dict:
        """Digest files that lack one.

        By default only files whose size also occurs elsewhere in the catalogue are read.
        ``every_file`` prepares unique files for analysis. ``full`` reads files again even if
        their size and times are unchanged, which finds silent changes.
        """
        self.bytes_read = 0
        where, values = scope_filter(folders)
        if not full:
            where += " AND content_id IS NULL"
        if not every_file:
            where += " AND (SELECT count(*) FROM (SELECT 1 FROM locations o WHERE o.size=locations.size LIMIT 2))=2"
        ids = [r[0] for r in self.db.execute(
            f"SELECT location_id FROM locations WHERE state='present' AND size>0 AND {where} ORDER BY path", values)]
        counts = Counter(read=0, reused=0, failed=0, silent_changes=0)
        if not full:
            counts["reused"] = self.db.execute(
                "SELECT count(*) FROM locations WHERE state='present' AND content_id IS NOT NULL AND "
                + scope_filter(folders)[0], values).fetchone()[0]
        for location_id in ids:
            row = self.db.execute("SELECT * FROM locations WHERE location_id=?", (location_id,)).fetchone()
            outcome = self._digest(row)
            counts["read" if outcome else "failed"] += 1
            counts["silent_changes"] += outcome == "silent-change"
        return {**counts, "bytes_read": self.bytes_read}

    def _root(self, raw: bytes) -> bytes | None:
        roots = [r[0] for r in self.db.execute("SELECT path FROM roots")]
        return max((r for r in roots if paths.contains(paths.text(r), paths.text(raw))), key=len, default=None)

    def _failed(self, row: sqlite3.Row, code: str) -> None:
        self.db.execute("UPDATE locations SET read_error=? WHERE location_id=?", (code, row["location_id"]))

    def _digest(self, row: sqlite3.Row) -> str | None:
        """Digest one file. Return None if no stable reading was possible."""
        path, root = paths.text(row["path"]), self._root(row["path"])
        if root in self._dead:
            self._failed(row, "offline")
            return None
        code = "io-error"
        for attempt in range(1, ATTEMPTS + 1):
            try:
                digest = hashlib.sha256()
                with guarded(self.files, path) as (handle, info):
                    for block in chunks(handle):
                        digest.update(block)
                        self.bytes_read += len(block)
            except OSError as error:
                code = "unstable" if isinstance(error, Unstable) else error_code(error)
                if root is not None and not self._reachable(root):
                    self._dead.add(root)
                    code = "offline"
                if code not in ("unstable", "io-error"):
                    break
                if attempt < ATTEMPTS:
                    self.sleep(0.2 * 2**attempt)
                continue
            return self._store(row, digest.digest(), info)
        self._failed(row, code)
        return None

    def _reachable(self, root: bytes) -> bool:
        try:
            self.files.lstat(paths.text(root))
        except OSError:
            return False
        return True

    def _store(self, row: sqlite3.Row, digest: bytes, info: os.stat_result) -> str | None:
        size, mtime, ctime = signature(info)
        known = (row["size"], row["mtime_ns"], row["ctime_ns"])
        changed, now = (size, mtime, ctime) != known, self.now()
        with transaction(self.db) as db:
            db.execute("INSERT OR IGNORE INTO contents(algorithm, digest, size) VALUES(?,?,?)", (ALGORITHM, digest, size))
            content_id = db.execute(
                "SELECT content_id FROM contents WHERE algorithm=? AND digest=? AND size=?", (ALGORITHM, digest, size)
            ).fetchone()[0]
            silent = not changed and row["content_id"] not in (None, content_id)
            # The next scan must still report a change that was first noticed here.
            unreported = row["unreported_size"]
            if unreported is None and (changed or silent):
                unreported = row["size"]
            stored = db.execute(
                "UPDATE locations SET content_id=?, content_read_at=?, read_error=NULL, size=?, mtime_ns=?, ctime_ns=?, "
                "dev=?, ino=?, nlink=?, unreported_size=? "
                "WHERE location_id=? AND size=? AND mtime_ns=? AND ctime_ns=? AND state='present'",
                (content_id, now, size, mtime, ctime, str(info.st_dev), str(info.st_ino), info.st_nlink, unreported,
                 row["location_id"], *known),
            ).rowcount
            if not stored:  # A concurrent scan saw something newer, so this reading is already out of date.
                return None
            if changed:  # Rewritten since it was compared, even if the digest is the same.
                db.execute("DELETE FROM comparisons WHERE first_id=? OR second_id=?", (row["location_id"],) * 2)
            db.execute(
                "INSERT INTO content_history VALUES(?,?,?,?) ON CONFLICT DO UPDATE SET last_read_at=excluded.last_read_at",
                (row["location_id"], content_id, now, now),
            )
        return "silent-change" if silent else "read"

    def verify(self, folders: list[str] | None = None) -> dict:
        """Compare copies byte by byte. Copies outside the given folders are read as well."""
        self.bytes_read = 0
        where, values = scope_filter(folders)
        counts = Counter(compared=0, already_verified=0, mismatched=0, failed=0)
        wanted = [r[0] for r in self.db.execute(
            f"SELECT DISTINCT content_id FROM locations WHERE content_id IS NOT NULL AND state='present' AND {where} "
            "AND content_id IN (SELECT content_id FROM locations WHERE state='present' "
            "GROUP BY content_id HAVING count(*)>1) ORDER BY content_id", values)]
        for content_id in wanted:
            self._verify_content(content_id, counts)
        return {**counts, "bytes_read": self.bytes_read}

    def _verify_content(self, content_id: int, counts: Counter) -> None:
        rows = self.db.execute(
            "SELECT * FROM locations WHERE content_id=? AND state='present' ORDER BY location_id", (content_id,)
        ).fetchall()
        linked = components(self.db, content_id)
        anchor = None
        seen_files = set()
        for row in rows:
            identity = (row["dev"], row["ino"])
            if row["ino"] != "0" and identity in seen_files:
                continue  # Another name for a file that is already part of this comparison.
            seen_files.add(identity)
            if anchor is None:
                if self._matches_catalogue(row):
                    anchor = row
                else:
                    counts["failed"] += 1
                continue
            if linked[anchor["location_id"]] == linked[row["location_id"]]:
                counts["already_verified"] += 1
                continue
            result = self._compare(anchor, row)
            counts[result] += 1
            if result == "compared":
                with transaction(self.db) as db:
                    pair = sorted((anchor["location_id"], row["location_id"]))
                    # Both links must still hold, or the comparison describes bytes that are gone.
                    db.execute(
                        "INSERT OR REPLACE INTO comparisons SELECT ?,?,? WHERE 2=(SELECT count(*) FROM locations "
                        "WHERE location_id IN (?,?) AND content_id=?)", (*pair, self.now(), *pair, content_id))
            elif result == "mismatched":
                # Equal digests with different bytes mean one of the reads was wrong. Trust neither.
                self.db.execute(
                    "UPDATE locations SET content_id=NULL, read_error='mismatch' WHERE location_id IN (?,?)",
                    (anchor["location_id"], row["location_id"]))
                return

    def _matches_catalogue(self, row: sqlite3.Row) -> bool:
        try:
            info = self.files.lstat(paths.text(row["path"]))
        except OSError as error:
            self._failed(row, error_code(error))
            return False
        return signature(info) == (row["size"], row["mtime_ns"], row["ctime_ns"])

    def _compare(self, a: sqlite3.Row, b: sqlite3.Row) -> str:
        try:
            with guarded(self.files, paths.text(a["path"])) as (left, left_info), \
                    guarded(self.files, paths.text(b["path"])) as (right, right_info):
                for row, info in ((a, left_info), (b, right_info)):
                    if signature(info) != (row["size"], row["mtime_ns"], row["ctime_ns"]):
                        return "failed"  # Changed since the scan. The next scan will pick it up.
                equal, position = True, 0
                while equal and position < a["size"]:
                    one, two = _exactly(left, CHUNK), _exactly(right, CHUNK)
                    equal = one == two and bool(one)
                    position += len(one)
                    self.bytes_read += len(one) + len(two)
        except OSError:
            return "failed"
        return "compared" if equal else "mismatched"


def _exactly(handle: BinaryIO, count: int) -> bytes:
    """Unbuffered reads may return less than asked for, at different points in each file."""
    parts = []
    while count and (block := handle.read(count)):
        parts.append(block)
        count -= len(block)
    return b"".join(parts)


def components(db: sqlite3.Connection, content_id: int) -> dict[int, int]:
    """Map each location of a content to the lowest location ID it is byte-verified against."""
    ids = [r[0] for r in db.execute("SELECT location_id FROM locations WHERE content_id=?", (content_id,))]
    parent = {i: i for i in ids}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in db.execute(
        "SELECT first_id, second_id FROM comparisons JOIN locations ON location_id=first_id WHERE content_id=?",
        (content_id,),
    ):
        if a in parent and b in parent:
            low, high = sorted((find(a), find(b)))
            parent[high] = low
    return {i: find(i) for i in ids}
