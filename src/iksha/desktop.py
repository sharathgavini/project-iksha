"""What makes Iksha usable without a command line: a folder dialog and an icon to double-click."""

from __future__ import annotations

import html
import os
import shlex
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

ICON_NAME = "Project Iksha.cmd" if os.name == "nt" else "Project Iksha.command"  # What Windows and a Mac can double-click.
OLD_NAME, MARK = "Iksha.cmd", "Made by: iksha shortcut"
OPEN_PAGE = "open.html"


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
    if sys.platform == "darwin":
        return Path.home() / "Desktop"
    if os.name != "nt":
        raise DesktopError("a double-click icon is only made on Windows and on a Mac; run: iksha start")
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


def start_command(state: str) -> str:
    # -P: a folder named iksha next to the icon must not be run instead.
    quote = quoted if os.name == "nt" else shlex.quote
    return f"{quote(sys.executable)} -P -m iksha --state {quote(os.path.abspath(state))} start"


def check_icon(state: str, folder: Path, same_catalogue: bool = False) -> Path:
    """Where the icon goes. Refuses a file of someone else and, if asked, an icon of another catalogue."""
    if not folder.is_dir():
        raise DesktopError(f"no such folder: {folder}")
    wanted = start_command(state).split(" -P ", 1)[1]
    for target in (folder / OLD_NAME, folder / ICON_NAME):
        text = target.read_text("utf-8", "replace") if target.exists() else None
        if text is None or MARK not in text and target.name == OLD_NAME:
            continue
        if MARK not in text:
            raise DesktopError(f"{target} already exists and was not made by Iksha")
        if same_catalogue and wanted not in text:
            raise DesktopError(f"{target} opens another catalogue, so it was left as it is. "
                               "To start with a new one, rename that icon first")
    return folder / ICON_NAME


def make_icon(state: str, folder: Path) -> Path:
    """Write a small file that starts Iksha with this catalogue. Never replaces a file of someone else."""
    target, command = check_icon(state, folder), start_command(state)
    if os.name == "nt":
        lines = ["@echo off", f"rem {MARK}", "chcp 65001 >nul", "title Project Iksha", command, "if errorlevel 1 pause", ""]
        target.write_bytes("\r\n".join(lines).encode("utf-8"))
    else:
        target.write_text(f"#!/bin/sh\n# {MARK}\n{command}\n", "utf-8")
        target.chmod(0o755)
    old = folder / OLD_NAME  # The name before 27 December 2026. Two icons for one catalogue would be confusing.
    if old.exists() and command.split(" -P ", 1)[1] in (text := old.read_text("utf-8", "replace")) and MARK in text:
        old.unlink()
    return target


def open_file(path: str, folder: bool = False) -> None:
    """Open a file in the program that this computer uses for it, or show it in its folder. Iksha itself changes nothing."""
    try:
        if os.name == "nt":
            if folder:  # A name cannot contain a quotation mark on Windows. The Explorer wants the quotes exactly here.
                explorer = Path(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
                subprocess.Popen(f'"{explorer}" /select,"{path}"')
                return
            try:
                os.startfile(path)
            except OSError as error:
                if error.winerror != 1155:  # No program is set for this kind of file.
                    raise
                os.startfile(path, "openas")  # Windows asks which one to use, and can remember it.
            return
        if sys.platform == "darwin":
            command = ["open", "-R", path] if folder else ["open", path]
        else:
            command = ["xdg-open", os.path.dirname(path) if folder else path]
        done = subprocess.run(command, check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        done = False
    if not done:
        kind = os.path.splitext(path)[1].lower()
        need = {".insv": " Install Insta360 Studio first.", ".360": " Install GoPro Player first."}.get(kind, "")
        raise DesktopError(f"This computer has no program for {kind or 'this'} files, or it did not start.{need}")


def open_page(address: str, state: str | Path) -> bool:
    """Show the page in the browser. The address is private, and other users of a Mac could see it in the process list."""
    if os.name == "nt":
        return webbrowser.open(address)
    if sys.platform != "darwin":
        return False
    page = Path(state, OPEN_PAGE)
    page.unlink(missing_ok=True)
    with open(os.open(page, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as file:
        file.write(f'<!doctype html><meta http-equiv="refresh" content="0;url={html.escape(address)}">')
    return subprocess.run(["open", str(page)], check=False).returncode == 0


if __name__ == "__main__":
    _show_dialog()
