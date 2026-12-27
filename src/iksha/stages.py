"""Run analysis once per content and stage, and reuse results across folders, sessions and names."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, BinaryIO

from . import paths
from .content import check_same, guarded, scope_filter
from .db import transaction
from .enumerate import LocalFiles, signature
from .ownership import new_owner, process_gone
from .progress import Progress

LEASE_SECONDS = 120
MAX_ATTEMPTS = 3
MATCH = "content_id=? AND stage=? AND version=? AND settings=? AND inputs=? AND context=?"


@dataclass(frozen=True, slots=True)
class StageInput:
    """What a stage may depend on. It has no file name, because results are shared between copies."""
    file: BinaryIO
    path: str  # For tools that open the file themselves. Results must not depend on it.
    size: int
    inputs: dict[str, Any]
    context: str
    tick: Callable[[float], None] = lambda share: None  # Slow stages report progress here, which can also stop them.


@dataclass(frozen=True, slots=True)
class Stage:
    name: str
    version: str
    run: Callable[[StageInput], dict]
    kinds: frozenset[str]
    settings: dict[str, Any] = field(default_factory=dict)
    needs: tuple[str, ...] = ()
    # For stages that use a sidecar or the path. The returned text becomes part of the result key.
    context: Callable[[sqlite3.Connection, sqlite3.Row], str] | None = None
    slow: bool = False  # Its progress is estimated from file sizes instead of from the number of files.


class StageError(RuntimeError):
    """The file itself cannot be analysed, for example because it is damaged. Not retried unasked."""


class StageUnavailable(RuntimeError):
    """The stage cannot run at all now. It says nothing about the file, so no result is stored."""


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Analyzer:
    def __init__(self, db: sqlite3.Connection, stages: list[Stage], files: LocalFiles | None = None, now=time.time,
                 progress: Progress | None = None):
        self.progress = progress or Progress()
        self.db, self.files, self.now = db, files or LocalFiles(), now
        self.stages = _ordered(stages)
        self.owner = new_owner()
        self.problems: dict[str, str] = {}  # Stages that were stopped, with the reason.

    def run(self, folders: list[str] | None = None, *, retry_failed: bool = False) -> dict:
        """Run what is missing for every digested file in the folders. Digest the files first."""
        self.problems.clear()
        where, values = scope_filter(folders)
        counts = {s.name: Counter(ran=0, reused=0, failed=0, busy=0, blocked=0, unavailable=0) for s in self.stages}
        kinds = sorted(frozenset().union(*(s.kinds for s in self.stages)))
        contents = self.db.execute(
            f"SELECT content_id, max(size) FROM locations WHERE content_id IS NOT NULL AND state='present' AND {where} "
            f"AND kind IN ({','.join('?' * len(kinds))}) GROUP BY content_id ORDER BY content_id", (*values, *kinds)).fetchall()
        slow = any(s.slow for s in self.stages)
        self.progress.start("Working through recordings" if slow else "Analysing", len(contents),
                            sum(r[1] for r in contents) if slow else 0, speed=False)
        for content_id, size in contents:
            if self.progress.expired():
                break
            if not slow:
                self.progress.add(files=1)
            self._ticked, fresh = 0, False
            rows = self.db.execute(
                f"SELECT * FROM locations WHERE content_id=? AND state='present' AND {where} ORDER BY path",
                (content_id, *values)).fetchall()
            done: dict[tuple[str, str], sqlite3.Row] = {}
            for stage in self.stages:
                # Copies with a different context, such as another sidecar, need their own result.
                by_context: dict[str, list[sqlite3.Row]] = {}
                for row in rows:
                    if row["kind"] in stage.kinds:
                        context = stage.context(self.db, row) if stage.context else ""
                        by_context.setdefault(context, []).append(row)
                for context, copies in by_context.items():
                    outcome, result = self._stage(stage, content_id, context, copies, done, retry_failed)
                    counts[stage.name][outcome] += 1
                    fresh = fresh or stage.slow and outcome == "ran"
                    if result:
                        for row in copies:
                            done[(stage.name, row["path"])] = result
            if fresh:
                self.progress.add(size - self._ticked, files=1)
            elif slow:  # Known from an earlier run. Counting it would make the estimate far too short.
                self.progress.skip(size)
        return {name: dict(count) for name, count in counts.items()}

    def _stage(self, stage, content_id, context, copies, done, retry_failed):
        inputs = {}
        for need in stage.needs:
            result = done.get((need, copies[0]["path"]))
            if result is None:
                return "blocked", None
            inputs[need] = result
        if stage.name in self.problems and not self._finished(stage, content_id, inputs, context):
            return "unavailable", None
        key = self._key(stage, content_id, inputs, context)
        result_id, existing = self._claim(key, retry_failed)
        if existing is not None:
            return ("reused", existing) if existing["state"] == "done" else (
                "failed" if existing["state"] == "failed" else "busy", None)
        outputs = {name: json.loads(row["output"]) for name, row in inputs.items()}
        error, attempts = None, 0

        def tick(share: float) -> None:
            now = max(self._ticked, int(share * info.st_size))
            now, self._ticked = now - self._ticked, now
            self.progress.add(now)

        for row in copies:
            try:
                with guarded(self.files, paths.text(row["path"])) as (handle, info):
                    if signature(info) != (row["size"], row["mtime_ns"], row["ctime_ns"]):
                        continue
                    with self._renewed(result_id):
                        try:
                            output = canonical(stage.run(
                                StageInput(handle, paths.text(row["path"]), info.st_size, outputs, context, tick)))
                        except StageError:  # A drive that stops answering must not count as a damaged file.
                            check_same(self.files, paths.text(row["path"]), handle, info)
                            raise
            except OSError:
                continue  # Unreadable or changed during the stage. Another copy may still work.
            except StageUnavailable as problem:
                self.problems[stage.name] = str(problem)
                break  # Asking again for every other file would only repeat the same failure.
            except BaseException as problem:
                if not isinstance(problem, Exception):  # Interrupted: give the claim back at once.
                    self.db.execute("DELETE FROM stage_results WHERE result_id=? AND owner=?", (result_id, self.owner))
                    raise
                if isinstance(problem, StageError):
                    error, attempts = str(problem)[:500], MAX_ATTEMPTS
                else:
                    error = f"{type(problem).__name__}: {problem}"[:500]
                break
            # Result and completion are one update. It has no effect if the lease was lost meanwhile.
            stored = self.db.execute(
                "UPDATE stage_results SET state='done', output=?, output_hash=?, error=NULL, owner=NULL, finished_at=? "
                "WHERE result_id=? AND owner=? RETURNING *",
                (output, _hash(output), self.now(), result_id, self.owner)).fetchone()
            return ("ran", stored) if stored else ("busy", None)
        if error is None:
            self.db.execute("DELETE FROM stage_results WHERE result_id=? AND owner=?", (result_id, self.owner))
            return "unavailable", None
        self.db.execute(
            "UPDATE stage_results SET state='failed', error=?, attempts=max(attempts, ?), owner=NULL, finished_at=? "
            "WHERE result_id=? AND owner=?", (error, attempts, self.now(), result_id, self.owner))
        return "failed", None

    @contextmanager
    def _renewed(self, result_id: int):
        """Keep the claim while a long stage runs. A crashed process stops renewing, so its claim expires."""
        file = self.db.execute("PRAGMA database_list").fetchone()["file"]
        finished = threading.Event()

        def renew() -> None:
            own = None
            try:
                while not finished.wait(LEASE_SECONDS / 4):
                    try:
                        own = own or sqlite3.connect(file, timeout=5, isolation_level=None)
                        own.execute("UPDATE stage_results SET lease_until=? WHERE result_id=? AND owner=?",
                                    (self.now() + LEASE_SECONDS, result_id, self.owner))
                    except sqlite3.OperationalError:
                        pass  # The database was busy. The next turn comes well before the claim expires.
            finally:
                if own:
                    own.close()

        thread = threading.Thread(target=renew, daemon=True)
        thread.start()
        try:
            yield
        finally:
            finished.set()
            thread.join()

    @staticmethod
    def _key(stage: Stage, content_id: int, inputs: dict[str, sqlite3.Row], context: str) -> tuple:
        return (content_id, stage.name, stage.version, canonical(stage.settings),
                canonical({name: row["output_hash"] for name, row in inputs.items()}), context)

    def _finished(self, stage: Stage, content_id: int, inputs: dict, context: str) -> bool:
        return self.db.execute(
            f"SELECT EXISTS(SELECT 1 FROM stage_results WHERE state='done' AND {MATCH})",
            self._key(stage, content_id, inputs, context)).fetchone()[0] == 1

    def _claim(self, key: tuple, retry_failed: bool) -> tuple[int | None, sqlite3.Row | None]:
        """Take the job, or return the existing row that makes taking it unnecessary."""
        with transaction(self.db) as db:
            row = db.execute(f"SELECT * FROM stage_results WHERE {MATCH}", key).fetchone()
            now = self.now()
            if row is None:
                return db.execute(
                    "INSERT INTO stage_results(content_id, stage, version, settings, inputs, context, state, owner, "
                    "lease_until) VALUES(?,?,?,?,?,?,'running',?,?)", (*key, self.owner, now + LEASE_SECONDS),
                ).lastrowid, None
            expired = row["state"] == "running" and (row["lease_until"] < now or process_gone(row["owner"]))
            retry = row["state"] == "failed" and (retry_failed or row["attempts"] < MAX_ATTEMPTS)
            if not (expired or retry):
                return None, row
            db.execute(
                "UPDATE stage_results SET state='running', owner=?, lease_until=?, attempts=attempts+1, error=NULL "
                "WHERE result_id=?", (self.owner, now + LEASE_SECONDS, row["result_id"]))
            return row["result_id"], None


def _ordered(stages: list[Stage]) -> list[Stage]:
    known, out = {s.name: s for s in stages}, []
    if len(known) != len(stages):
        raise ValueError("stage names must be unique")
    waiting = dict(known)
    while waiting:
        ready = [s for s in waiting.values() if not any(n in waiting for n in s.needs)]
        if not ready or any(n not in known for s in ready for n in s.needs):
            raise ValueError(f"stages have missing or circular inputs: {sorted(waiting)}")
        for stage in ready:
            out.append(waiting.pop(stage.name))
    return out


# Built-in stages

_MAGIC = (
    (0, b"\xff\xd8\xff", "jpeg"), (0, b"\x89PNG\r\n\x1a\n", "png"), (0, b"GIF8", "gif"),
    (0, b"II*\0", "tiff"), (0, b"MM\0*", "tiff"), (4, b"ftyp", "iso-media"), (0, b"\x1aE\xdf\xa3", "matroska"),
    (8, b"AVI ", "avi"), (8, b"WAVE", "wav"), (8, b"WEBP", "webp"), (0, b"fLaC", "flac"), (0, b"OggS", "ogg"),
    (0, b"ID3", "mp3"),
)


def _container(job: StageInput) -> dict:
    head = job.file.read(16)
    return {"container": next((name for at, magic, name in _MAGIC if head[at:].startswith(magic)), None)}


MEDIA = frozenset({"photo", "raw", "video", "audio"})
BUILT_IN = [Stage("container", "1", _container, MEDIA)]


def outstanding(db: sqlite3.Connection, folder: str, stages: list[Stage]) -> dict[str, dict[str, int]]:
    """Per stage: how many media files below a folder have a current result."""
    where, values = scope_filter([folder])
    out = {}
    for stage in stages:
        kinds = sorted(stage.kinds)
        marks = ",".join("?" * len(kinds))
        row = db.execute(
            f"SELECT count(*) total, count(*) FILTER(WHERE content_id IN (SELECT content_id FROM stage_results "
            "WHERE stage=? AND version=? AND settings=? AND state='done')) "
            f"done FROM locations WHERE state='present' AND size>0 AND kind IN ({marks}) AND {where}",
            (stage.name, stage.version, canonical(stage.settings), *kinds, *values)).fetchone()
        out[stage.name] = {"done": row["done"], "outstanding": row["total"] - row["done"]}
    return out


def waiting(db: sqlite3.Connection, folder: str, stages: list[Stage]) -> int:
    """Media files below a folder that any of the stages has not tried yet."""
    where, values = scope_filter([folder])
    parts, needed = [], []
    for stage in stages:
        kinds = sorted(stage.kinds)
        parts.append(f"(kind IN ({','.join('?' * len(kinds))}) AND (content_id IS NULL OR content_id NOT IN "
                     "(SELECT content_id FROM stage_results WHERE stage=? AND version=? AND settings=? "
                     "AND state IN ('done','failed'))))")
        needed += [*kinds, stage.name, stage.version, canonical(stage.settings)]
    return db.execute(f"SELECT count(*) FROM locations WHERE state='present' AND size>0 AND {where} AND ({' OR '.join(parts)})",
                      (*values, *needed)).fetchone()[0]
