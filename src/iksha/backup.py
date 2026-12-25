"""Copy the catalogue, with every decision, event name and clip, to a new folder.

The copy opens like any other catalogue, so restoring means using it with --state.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

from . import paths
from .db import FILE_NAME, CatalogueError


def backup(db: sqlite3.Connection, folder: str) -> dict:
    target = Path(os.path.realpath(os.path.expanduser(folder)))
    for row in db.execute("SELECT path FROM roots"):
        root = paths.text(row["path"])
        if paths.inside(root, os.fspath(target)):
            raise paths.PathError(f"the backup folder is inside the source folder {paths.show(root)}")
    try:
        target.mkdir(mode=0o700)  # Never an existing folder, so nothing can be overwritten.
    except FileExistsError:
        raise CatalogueError(f"{paths.show(os.fspath(target))} already exists; choose a new folder") from None
    except OSError as error:
        raise CatalogueError(f"cannot create {paths.show(os.fspath(target))}: {error.strerror or error}") from error
    # A stopped copy keeps this name, so it can never be mistaken for a finished backup.
    unfinished = target / (FILE_NAME + ".unfinished")
    try:
        copy = sqlite3.connect(unfinished, isolation_level=None)
        try:
            db.backup(copy)  # One consistent state, even while a scan is writing.
            copy.execute("PRAGMA journal_mode = DELETE")
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise CatalogueError("the copy is damaged and was removed; check the disk")
        finally:
            copy.close()
        os.replace(unfinished, target / FILE_NAME)
    except BaseException as error:
        shutil.rmtree(target, ignore_errors=True)  # Created above, so it holds nothing else.
        if isinstance(error, (OSError, sqlite3.Error)):
            raise CatalogueError(f"the backup failed and was removed: {error}") from error
        raise
    return {"folder": paths.show(os.fspath(target)), "bytes": (target / FILE_NAME).stat().st_size}
