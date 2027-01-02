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
from .classify import HELPER
from .enumerate import LocalFiles, error_code, signature
from .progress import Progress

ALGORITHM = "sha256-full-v1"
# Stands for one version of one file that has not been read in full. It is never shared by two files.
UNREAD = "unread-v1"
CHUNK = 1 << 20
SAMPLE, SAMPLE_FROM = 1 << 16, 1 << 20  # Sample files from 1 MiB on, in three parts of 64 KiB.
ATTEMPTS = 3


class Unstable(OSError):
    """The file changed while it was being read."""


@contextmanager
def guarded(files: LocalFiles, path: str) -> Iterator[tuple[BinaryIO, os.stat_result]]:
    """Open a file and fail afterwards if it changed or was replaced while in use."""
    with files.open(path) as handle:
        before = files.fstat(handle)
        yield handle, before
        check_same(files, path, handle, before)


def check_same(files: LocalFiles, path: str, handle: BinaryIO, before: os.stat_result) -> None:
    """Raise OSError if an open file changed, was replaced or cannot be reached any more."""
    after, named = files.fstat(handle), files.lstat(path)
    if not signature(before) == signature(after) == signature(named) or not os.path.samestat(before, named):
        raise Unstable(errno.EAGAIN, "file changed while it was being read", path)


def chunks(handle: BinaryIO) -> Iterator[bytes]:
    while block := handle.read(CHUNK):
        yield block


def scope_filter(folders: list[str] | None, column: str = "path") -> tuple[str, list[bytes]]:
    """SQL condition limiting rows to the given files or folders, without the helper files that a Mac leaves."""
    useful = f"{column.removesuffix('path')}kind<>'{HELPER}'"
    if not folders:
        return useful, []
    parts, values = [], []
    for folder in folders:
        parts.append(f"({column}=? OR ({column}>=? AND {column}<?))")
        values += [paths.key(folder), *paths.prefix_range(folder)]
    return f"({useful} AND (" + " OR ".join(parts) + "))", values


def unread(table: str) -> str:
    """SQL condition: the file has no full digest."""
    return (f"({table}.content_id IS NULL OR EXISTS(SELECT 1 FROM contents u "
            f"WHERE u.content_id={table}.content_id AND u.algorithm='{UNREAD}'))")


def may_match(table: str) -> str:
    """SQL condition: another known file has the same size, and samples do not rule it out."""
    other = f"EXISTS(SELECT 1 FROM locations o WHERE o.size={table}.size AND o.location_id<>{table}.location_id"
    return (f"(({table}.sample IS NULL AND {other})) OR {other} AND o.sample IS NULL) "
            f"OR {other} AND o.sample={table}.sample))")


# A file that was read in full needs a sample only to rule out another one that was not.
_SAMPLED = ("EXISTS(SELECT 1 FROM locations o WHERE o.size=locations.size AND o.location_id<>locations.location_id "
            f"AND ({unread('locations')} OR {unread('o')}))")


class ContentReader:
    """Reads catalogued files only. Every method commits after each file, so work can be interrupted."""

    def __init__(self, db: sqlite3.Connection, files: LocalFiles | None = None, now=time.time, sleep=time.sleep,
                 progress: Progress | None = None):
        self.progress = progress or Progress()
        self.db, self.files, self.now, self.sleep = db, files or LocalFiles(), now, sleep
        self.bytes_read = 0
        self._dead: set[bytes] = set()

    def fingerprint(self, folders: list[str] | None = None, *, every_file: bool = False, full: bool = False) -> dict:
        """Digest files that lack one.

        By default only files that may have a copy are read: another file has the same size, and small
        samples of both do not differ.
        ``every_file`` prepares unique files for analysis. ``full`` reads files again even if
        their size and times are unchanged, which finds silent changes.
        """
        self.bytes_read = 0
        where, values = scope_filter(folders)
        shared = "EXISTS(SELECT 1 FROM locations o WHERE o.size=locations.size AND o.location_id<>locations.location_id)"
        ruled_out = 0
        if not (every_file or full):
            self._sample_all(f"{where} AND {_SAMPLED}", values)
            ruled_out = self.db.execute(
                f"SELECT count(*) FROM locations WHERE state='present' AND size>0 AND {where} AND {shared} "
                f"AND NOT {may_match('locations')}", values).fetchone()[0]
        if not full:
            where += " AND " + unread("locations")
        if not every_file:
            where += " AND " + (shared if full else may_match("locations"))
        # Large files first, so that a run with a time limit finds the most space.
        wanted = self.db.execute(
            f"SELECT location_id, size FROM locations WHERE state='present' AND size>0 AND {where} "
            f"ORDER BY {'path' if every_file else 'size DESC, path'}", values).fetchall()
        ids = [r[0] for r in wanted]
        self.progress.start("Reading", len(ids), sum(r[1] for r in wanted))
        counts = Counter(read=0, reused=0, ruled_out=ruled_out, failed=0, silent_changes=0)
        if not full:
            counts["reused"] = self.db.execute(
                f"SELECT count(*) FROM locations WHERE state='present' AND NOT {unread('locations')} AND "
                + scope_filter(folders)[0], values).fetchone()[0]
        for location_id in ids:
            if self.progress.expired():
                break
            row = self.db.execute("SELECT * FROM locations WHERE location_id=?", (location_id,)).fetchone()
            outcome = self._digest(row)
            counts["read" if outcome else "failed"] += 1
            counts["silent_changes"] += outcome == "silent-change"
            self.progress.add(files=1)
        return {**counts, "bytes_read": self.bytes_read}

    def plan(self, folders: list[str] | None = None) -> dict:
        """What verify would have to look at. Reads nothing from the sources."""
        where, values = scope_filter(folders)
        row = self.db.execute(
            "SELECT count(*) files, coalesce(sum(size),0) bytes FROM locations "
            f"WHERE state='present' AND size>0 AND {where} AND {unread('locations')} AND {may_match('locations')}",
            values).fetchone()
        samples = self.db.execute(
            f"SELECT count(*) FROM locations WHERE state='present' AND size>=? AND sample IS NULL AND {where} AND {_SAMPLED}",
            (SAMPLE_FROM, *values)).fetchone()[0]
        pairs = self._pairs(folders)
        return {**dict(row), "samples": samples, "sample_bytes": samples * 3 * SAMPLE,
                "groups_to_compare": sum(size > 0 for size in pairs.values()), "compare_bytes": sum(pairs.values())}

    def _pairs(self, folders: list[str] | None) -> dict[int, int]:
        """Contents with several copies, and how many bytes are still to be compared. Hard links are not known here."""
        where, values = scope_filter(folders)
        return {r[0]: r[1] for r in self.db.execute(
            "SELECT content_id, max(0, count(*) - 1 - (SELECT count(*) FROM comparisons JOIN locations f "
            "ON f.location_id=first_id WHERE f.content_id=l.content_id)) * 2 * max(size) "
            "FROM locations l WHERE state='present' AND content_id IN "
            f"(SELECT content_id FROM locations WHERE state='present' AND content_id IS NOT NULL AND {where}) "
            "GROUP BY content_id HAVING count(*)>1", values)}

    def _sample_all(self, where: str, values: list) -> None:
        ids = [r[0] for r in self.db.execute(
            f"SELECT location_id FROM locations WHERE state='present' AND size>=? AND sample IS NULL AND {where} "
            "ORDER BY path", (SAMPLE_FROM, *values))]
        self.progress.start("Sampling files of equal size", len(ids), 0)
        for location_id in ids:
            if self.progress.expired():
                return
            row = self.db.execute("SELECT * FROM locations WHERE location_id=?", (location_id,)).fetchone()
            self._sample(row)
            self.progress.add(files=1)

    def _sample(self, row: sqlite3.Row) -> None:
        """Store a digest of three small parts. A file that cannot be read stays without one."""
        root, known = self._root(row["path"]), (row["size"], row["mtime_ns"], row["ctime_ns"])
        if root in self._dead:
            return
        digest = hashlib.sha256()
        try:
            with guarded(self.files, paths.text(row["path"])) as (handle, info):
                if signature(info) != known:
                    return
                for at in (0, (row["size"] - SAMPLE) // 2, row["size"] - SAMPLE):
                    handle.seek(at)
                    part = _exactly(handle, SAMPLE)
                    digest.update(part)
                    self.bytes_read += len(part)
        except OSError:
            if root is not None and not self._reachable(root):
                self._dead.add(root)
            return
        self.db.execute("UPDATE locations SET sample=? WHERE location_id=? AND size=? AND mtime_ns=? AND ctime_ns=?",
                        (digest.digest(), row["location_id"], *known))

    def identify_unread(self, folders: list[str] | None = None) -> int:
        """Let media files be analysed before they are read in full. Copies are not recognised as such yet."""
        where, values = scope_filter(folders)
        with transaction(self.db) as db:
            rows = db.execute(
                "SELECT location_id, size, mtime_ns, ctime_ns FROM locations WHERE state='present' AND size>0 "
                f"AND content_id IS NULL AND kind IN ('photo','raw','video','audio') AND {where}", values).fetchall()
            for row in rows:
                digest = hashlib.sha256(":".join(map(str, tuple(row))).encode()).digest()
                db.execute("INSERT OR IGNORE INTO contents(algorithm, digest, size) VALUES(?,?,?)", (UNREAD, digest, row["size"]))
                content_id = db.execute("SELECT content_id FROM contents WHERE algorithm=? AND digest=? AND size=?",
                                        (UNREAD, digest, row["size"])).fetchone()[0]
                db.execute("UPDATE locations SET content_id=? WHERE location_id=?", (content_id, row["location_id"]))
                db.execute("INSERT OR IGNORE INTO content_history VALUES(?,?,?,?)",
                           (row["location_id"], content_id, self.now(), self.now()))
        return len(rows)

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
                        self.progress.add(len(block))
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
            temporary = db.execute("SELECT 1 FROM contents WHERE content_id=? AND algorithm=?",
                                   (row["content_id"], UNREAD)).fetchone() is not None
            silent = not changed and not temporary and row["content_id"] not in (None, content_id)
            # The next scan must still report a change that was first noticed here.
            unreported = row["unreported_size"]
            if unreported is None and (changed or silent):
                unreported = row["size"]
            stored = db.execute(
                "UPDATE locations SET content_id=?, content_read_at=?, read_error=NULL, size=?, mtime_ns=?, ctime_ns=?, "
                "dev=?, ino=?, nlink=?, unreported_size=?, sample=CASE WHEN ? THEN NULL ELSE sample END "
                "WHERE location_id=? AND size=? AND mtime_ns=? AND ctime_ns=? AND state='present'",
                (content_id, now, size, mtime, ctime, str(info.st_dev), str(info.st_ino), info.st_nlink, unreported,
                 changed or silent, row["location_id"], *known),
            ).rowcount
            if not stored:  # A concurrent scan saw something newer, so this reading is already out of date.
                return None
            if changed:  # Rewritten since it was compared, even if the digest is the same.
                db.execute("DELETE FROM comparisons WHERE first_id=? OR second_id=?", (row["location_id"],) * 2)
            db.execute(
                "INSERT INTO content_history VALUES(?,?,?,?) ON CONFLICT DO UPDATE SET last_read_at=excluded.last_read_at",
                (row["location_id"], content_id, now, now),
            )
            if temporary and not changed:  # Otherwise earlier results describe a version that is gone.
                _hand_over(db, row["content_id"], content_id)
        return "silent-change" if silent else "read"

    def verify(self, folders: list[str] | None = None) -> dict:
        """Compare copies byte by byte. Copies outside the given folders are read as well."""
        self.bytes_read = 0
        counts = Counter(compared=0, already_verified=0, mismatched=0, failed=0)
        # Each comparison reads two files. Pairs that were compared before are not read again.
        sizes = self._pairs(folders)
        wanted = sorted(sizes, key=lambda i: (-sizes[i], i))
        self.progress.start("Comparing copies", len(wanted), sum(sizes.values()))
        for content_id in wanted:
            if self.progress.expired():
                break
            self._verify_content(content_id, counts)
            self.progress.add(files=1)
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
                    self.progress.add(len(one) + len(two))
        except OSError:
            return "failed"
        return "compared" if equal else "mismatched"


def _hand_over(db: sqlite3.Connection, temporary: int, content_id: int) -> None:
    """Move results and decisions to the real identity. If a copy already has some, those are kept."""
    for table in ("stage_results", "content_events", "clips", "decisions", "review_decisions", "content_history"):
        db.execute(f"UPDATE OR IGNORE {table} SET content_id=? WHERE content_id=?", (content_id, temporary))
        db.execute(f"DELETE FROM {table} WHERE content_id=?", (temporary,))
    db.execute("DELETE FROM contents WHERE content_id=?", (temporary,))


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
