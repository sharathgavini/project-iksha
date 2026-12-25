"""Read one directory without following links or leaving its canonical path."""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

if os.name == "nt":
    from .winstat import fstat as _fstat, lstat as _lstat
else:
    _fstat, _lstat = os.fstat, os.lstat


@dataclass(frozen=True, slots=True)
class Entry:
    name: str
    path: str
    info: os.stat_result | None
    error: OSError | None = None


class Unsafe(OSError):
    """The directory is no longer where its path says it is."""


class Suspicious(OSError):
    """The listing looks like a disconnected or replaced volume rather than a real change."""


class LocalFiles:
    """All metadata access goes through here, so tests can simulate failing storage."""

    def lstat(self, path: str) -> os.stat_result:
        return _lstat(path)

    def fstat(self, handle: BinaryIO) -> os.stat_result:
        """Like lstat, for a file that is already open. The two can be compared."""
        return _fstat(handle.fileno())

    def open(self, path: str) -> BinaryIO:
        """Open a regular file for reading, without following links or updating its access time."""
        flags = os.O_RDONLY
        for name in ("O_BINARY", "O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_NOINHERIT"):
            flags |= getattr(os, name, 0)
        try:
            handle = os.open(path, flags | getattr(os, "O_NOATIME", 0))
        except PermissionError:  # Only the owner of a file may ask for O_NOATIME.
            handle = os.open(path, flags)
        try:
            if entry_type(os.fstat(handle)) != "file" or os.path.realpath(path) != path:
                raise Unsafe(errno.EXDEV, "file moved behind a link or is no longer a regular file", path)
            return os.fdopen(handle, "rb", buffering=0)
        except BaseException:
            os.close(handle)
            raise

    def entries(self, path: str) -> Iterator[Entry]:
        if os.name == "nt":
            target: str | int = path
        else:
            target = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            # Checked after opening, so replacing a parent with a link cannot redirect the listing.
            if os.path.realpath(path) != path:
                raise Unsafe(errno.EXDEV, "folder moved behind a link", path)
            if isinstance(target, int) and not os.path.samestat(os.fstat(target), os.lstat(path)):
                raise Unsafe(errno.EXDEV, "folder was replaced while opening", path)
            with os.scandir(target) as listing:
                for item in listing:
                    full = os.path.join(path, item.name)
                    try:
                        # Windows directory listings omit the volume, file index and link count.
                        info = _lstat(full) if os.name == "nt" else item.stat(follow_symlinks=False)
                    except OSError as error:
                        yield Entry(item.name, full, None, error)
                    else:
                        yield Entry(item.name, full, info)
        finally:
            if isinstance(target, int):
                os.close(target)


def signature(info: os.stat_result) -> tuple[int, int, int]:
    """Size and times used to notice a change without reading the file. It is never proof of equality."""
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns


def entry_type(info: os.stat_result) -> str:
    """Return 'file', 'dir', 'link' or 'special'. Any Windows reparse point counts as a link."""
    if stat.S_ISLNK(info.st_mode):
        return "link"
    if getattr(info, "st_file_attributes", 0) & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
        return "link"
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    return "file" if stat.S_ISREG(info.st_mode) else "special"


def error_code(error: OSError) -> str:
    if isinstance(error, Suspicious):
        return "suspected-disconnect"
    if isinstance(error, PermissionError):
        return "permission-denied"
    if isinstance(error, FileNotFoundError):
        return "vanished"
    if isinstance(error, Unsafe) or error.errno in (errno.ELOOP, errno.ENOTDIR):
        return "changed-to-link"
    return "io-error"
