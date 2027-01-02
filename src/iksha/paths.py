"""Path rules: which folders may be read, and where Iksha may write."""

from __future__ import annotations

import os
import stat
from fnmatch import fnmatchcase
from pathlib import Path

DEFAULT_EXCLUDES = (
    ".iksha", "iksha-state", "@eaDir", "#recycle", "@Recycle", "#snapshot", ".snapshot", ".snapshots",
    ".zfs", "$RECYCLE.BIN", "System Volume Information", ".Trash", ".Trashes", ".Trash-*",
    ".Spotlight-V100", ".fseventsd", ".TemporaryItems", "lost+found", ".DS_Store", "Thumbs.db",
    "desktop.ini", ".cache",
)


class PathError(ValueError):
    """A folder or state location that Iksha refuses to use."""


def key(path: str) -> bytes:
    """Lossless database key for a path, including names that are not valid Unicode."""
    return os.fsencode(path)


def text(raw: bytes) -> str:
    return os.fsdecode(raw)


def show(path: str | bytes) -> str:
    """Printable form. Undecodable bytes and control characters are escaped."""
    value = text(path) if isinstance(path, bytes) else path
    if value.isprintable():
        return value
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape", "surrogatepass").decode("ascii") for c in value
    )


def prefix_range(path: str) -> tuple[bytes, bytes]:
    """Half-open key range covering everything strictly below ``path``."""
    base = key(path)
    sep = os.sep.encode()
    if not base.endswith(sep):
        base += sep
    return base, base[:-1] + bytes([base[-1] + 1])


def contains(parent: str, child: str) -> bool:
    """Lexical containment for canonical paths. A path contains itself."""
    low, high = prefix_range(parent)
    return parent == child or low <= key(child) < high


def _same(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def inside(parent: str, child: str) -> bool:
    """Containment that also sees through links, letter case and directly aliased mounts."""
    parent, child = os.path.realpath(parent), os.path.realpath(child)
    if contains(os.path.normcase(parent), os.path.normcase(child)):
        return True
    current = child
    while True:
        if _same(parent, current):
            return True
        above = os.path.dirname(current)
        if above == current:
            return False
        current = above


def resolve_root(raw: str) -> str:
    """Canonical path of a folder the user selected. The folder must be readable now."""
    try:
        path = os.path.realpath(os.path.expanduser(raw), strict=True)
        info = os.stat(path)
    except OSError as error:
        raise PathError(f"cannot open folder {show(raw)}: {error.strerror or error}") from error
    if not stat.S_ISDIR(info.st_mode):
        raise PathError(f"not a folder: {show(raw)}")
    return path


def default_state_dir() -> Path:
    if configured := os.environ.get("IKSHA_STATE"):
        return Path(configured)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    else:
        base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return Path(base) / "iksha"


def check_state_outside(state_dir: str | Path, roots: list[str]) -> None:
    """Refuse any overlap between writable state and source folders, in either direction."""
    state = os.fspath(state_dir)
    for root in roots:
        if inside(root, state) or inside(state, root):
            raise PathError(
                f"state folder {show(os.path.realpath(state))} overlaps source folder {show(root)}; "
                "choose another with --state"
            )


def excluded(name: str, relative: str, patterns: list[str] | tuple[str, ...]) -> str | None:
    """Return the first matching pattern. Patterns with a slash match the path below the root."""
    relative = relative.replace(os.sep, "/")
    for pattern in patterns:
        if fnmatchcase(relative if "/" in pattern else name, pattern):
            return pattern
    return None
