"""Long work that the command line and the review page share: reading dates and checking duplicates."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from . import moments, speech
from .content import ContentReader
from .db import FILE_NAME, open_catalogue
from .footage import LOOK_STAGES
from .media import DATE_STAGES
from .progress import Progress, StopWork
from .providers import Provider, load_settings
from .stages import Analyzer, Stage


class JobBusy(RuntimeError):
    pass


@contextmanager
def exclusive(state: str | Path) -> Iterator[None]:
    """One long job per catalogue, also across programs. The system frees the lock if a program is killed."""
    with open(Path(state) / f"{FILE_NAME}-job", "ab") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise JobBusy("Iksha is already reading files in another window. Stop that first, or wait until it ends.") from error
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            # Closing the file frees it on other systems.


def read_dates(db: sqlite3.Connection, progress: Progress, folders: list[str] | None = None) -> dict:
    return _analyse(db, progress, folders, DATE_STAGES)


def look(db: sqlite3.Connection, progress: Progress, folders: list[str] | None = None) -> dict:
    return _analyse(db, progress, folders, LOOK_STAGES)


def see(db: sqlite3.Connection, progress: Progress, folders: list[str] | None = None) -> dict:
    """Let the selected model look at videos, so that they can be found by what they show."""
    return _ask_model(db, progress, folders, "picture-search", moments.stages)


def hear(db: sqlite3.Connection, progress: Progress, folders: list[str] | None = None) -> dict:
    """Let the selected model write down what people say, so that moments can be found by it."""
    return _ask_model(db, progress, folders, "transcription", speech.stages)


def _ask_model(db: sqlite3.Connection, progress: Progress, folders: list[str] | None, capability: str,
               stages: Callable[[Provider], list[Stage]]) -> dict:
    provider = load_settings(Path(db.execute("PRAGMA database_list").fetchone()["file"]).parent).select(capability)
    try:
        return _analyse(db, progress, folders, stages(provider))
    finally:
        provider.close()


def _analyse(db: sqlite3.Connection, progress: Progress, folders: list[str] | None, stages: list[Stage]) -> dict:
    ContentReader(db, progress=progress).identify_unread(folders)
    analyzer = Analyzer(db, stages, progress=progress)
    counts = analyzer.run(folders).values()
    return {"new": max(c["ran"] for c in counts) if any(s.slow for s in stages) else sum(c["ran"] for c in counts), "problems": sum(c["failed"] + c["unavailable"] for c in counts),
            "notes": list(analyzer.problems.values())}


def check_duplicates(db: sqlite3.Connection, progress: Progress, folders: list[str] | None = None) -> dict:
    reader = ContentReader(db, progress=progress)
    read, compared = reader.fingerprint(folders), reader.verify(folders)
    return {"new": read["read"] + compared["compared"],
            "problems": read["failed"] + compared["failed"] + compared["mismatched"], "notes": []}


KINDS: dict[str, Callable[..., dict]] = {
    "dates": read_dates, "duplicates": check_duplicates, "look": look, "see": see, "hear": hear}


class Job:
    """One run in the background. Its state is only in memory, because all finished work is in the catalogue."""

    def __init__(self, state: str | Path, kind: str, folders: list[str] | None = None):
        self.folders, self.kind, self.progress = folders, kind, Progress()
        self.state, self.result, self.error = "running", None, None
        self._folder, self._ready = state, threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait()
        if isinstance(self.error, JobBusy):
            raise self.error

    @property
    def running(self) -> bool:
        return self.state == "running"

    def stop(self) -> None:
        self.progress.stop()

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    def _run(self) -> None:
        state = "failed"
        try:
            with exclusive(self._folder):
                self._ready.set()
                db = open_catalogue(self._folder)  # Connections belong to one thread.
                try:
                    self.result = KINDS[self.kind](db, self.progress, self.folders)
                finally:
                    db.close()
            state = "stopped" if self.progress.stopped else "done"
        except StopWork:
            state = "stopped"
        except Exception as error:  # Shown on the page, because nobody may be watching the terminal.
            self.error = error
        finally:
            self.state = state
            self._ready.set()

    def show(self) -> dict:
        p = self.progress
        passed = max(time.monotonic() - p.began, 0.001)
        size, read = (p.size, p.read) if p.speed else (0, 0)
        return {"kind": self.kind, "state": self.state, "stopping": self.running and p.stopped, "step": p.title,
                "done": p.done, "files": p.files, "read": read, "size": size, "speed": read / passed,
                "share": p.share(), "seconds_left": p.left(), "result": self.result,
                "error": self.error and (str(self.error) or type(self.error).__name__)}
