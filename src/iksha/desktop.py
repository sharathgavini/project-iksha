"""What makes Iksha usable without a command line: a folder dialog and an icon to double-click."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

ICON_NAME, MARK = "Iksha.cmd", "rem Made by: iksha shortcut"


class DesktopError(RuntimeError):
    pass


class FolderDialog:
    """The folder window of the system, in a process of its own because it needs the main thread."""

    command = (sys.executable, "-P", "-m", "iksha.desktop")

    def __init__(self):
        self._lock, self._process = threading.Lock(), None

    def ask(self) -> str | None:
        """The chosen folder, or None if the window was closed."""
        if not self._lock.acquire(blocking=False):
            raise DesktopError("the folder window is already open; it may be behind this one")
        try:
            self._process = subprocess.Popen(self.command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL)
            try:
                out, _ = self._process.communicate(timeout=600)
            except subprocess.TimeoutExpired:
                self.close()
                return None
            if self._process.returncode:
                raise DesktopError("the folder window could not be opened; type or paste the folder instead")
            return out.decode("utf-8", "surrogateescape") or None
        finally:
            self._lock.release()

    def close(self) -> None:
        if self._process and self._process.poll() is None:
            self._process.kill()
            self._process.wait()


def _show_dialog() -> None:
    import tkinter
    from tkinter import filedialog
    if os.name == "nt":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # Otherwise the window is blurred on large screens.
        except (AttributeError, OSError):
            pass
    window = tkinter.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    chosen = filedialog.askdirectory(parent=window, title="Choose a folder with photos and videos", mustexist=True)
    window.destroy()
    if chosen:
        sys.stdout.buffer.write(os.path.normpath(chosen).encode("utf-8", "surrogateescape"))


def desktop_folder() -> Path:
    """The desktop may have been moved, for example into OneDrive."""
    if os.name != "nt":
        raise DesktopError("a double-click icon is only made on Windows; run: iksha start")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
        return Path(os.path.expandvars(winreg.QueryValueEx(key, "Desktop")[0]))


def picture_setup() -> str | None:
    """The file that sets up the picture model, if Iksha runs from the Windows folder."""
    file = Path(sys.executable).parent.parent / "Set up picture search.cmd"
    return str(file) if file.is_file() else None


def quoted(value: str) -> str:
    """A path for a .cmd file."""
    if '"' in value or "\n" in value or "\r" in value:
        raise DesktopError("this path cannot be used in a double-click file")
    return '"' + value.replace("%", "%%") + '"'


def check_icon(state: str, folder: Path, same_catalogue: bool = False) -> Path:
    """Where the icon goes. Refuses a file of someone else and, if asked, an icon of another catalogue."""
    if not folder.is_dir():
        raise DesktopError(f"no such folder: {folder}")
    target = folder / ICON_NAME
    if target.exists():
        text = target.read_text("utf-8", "replace")
        if MARK not in text:
            raise DesktopError(f"{target} already exists and was not made by Iksha")
        if same_catalogue and f"--state {quoted(os.path.abspath(state))} start" not in text:
            raise DesktopError(f"{target} opens another catalogue, so it was left as it is. "
                               "To start with a new one, rename that icon first")
    return target


def make_icon(state: str, folder: Path) -> Path:
    """Write a small file that starts Iksha with this catalogue. Never replaces a file of someone else."""
    target = check_icon(state, folder)
    lines = ["@echo off", MARK, "chcp 65001 >nul", "title Project Iksha",
             # -P: a folder named iksha next to this file must not be run instead.
             f"{quoted(sys.executable)} -P -m iksha --state {quoted(os.path.abspath(state))} start",
             "if errorlevel 1 pause", ""]
    target.write_bytes("\r\n".join(lines).encode("utf-8"))
    return target


if __name__ == "__main__":
    _show_dialog()
