"""Try the built zip the way a person would, on Windows: python tools/windows/check.py ZIP

It is unpacked in a folder with a space and an accent, and gets its own desktop and state folder.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path


def clean_environment(local: Path) -> dict[str, str]:
    """A computer without FFmpeg, without another Python, and with an own place for the catalogue."""
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith(("IKSHA_", "PYTHON"))}
    system = os.environ["SYSTEMROOT"]
    env["PATH"] = os.pathsep.join((rf"{system}\System32", system))
    assert not shutil.which("ffmpeg", path=env["PATH"]) and not shutil.which("python", path=env["PATH"])
    env["LOCALAPPDATA"] = str(local)
    browser = local / "browser.cmd"
    browser.write_text("@exit /b 0\n")
    env["BROWSER"] = str(browser)  # Otherwise a real browser opens and keeps running.
    env["PYTHONUNBUFFERED"] = "1"  # The address has to arrive while Iksha still runs.
    return env


def run(command: str | list[str], env: dict[str, str], cwd: Path, expect: int = 0) -> str:
    done = subprocess.run(command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=300)
    text = done.stdout.decode("utf-8", "replace")
    print(text, flush=True)
    assert done.returncode == expect, f"exit code {done.returncode} instead of {expect}"
    return text


def double_click(*words: str | Path) -> str:
    """What Explorer runs. cmd removes the first and last quote, so there is a second pair."""
    return 'cmd /s /c "' + " ".join(f'"{word}"' for word in words) + '"'


def stop(process: subprocess.Popen) -> None:
    """Stop only the icon's own window and the Iksha that it started."""
    if process.poll() is None:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], stdout=subprocess.DEVNULL, check=False)


def check_page(command: str, env: dict[str, str], cwd: Path) -> None:
    """Start the icon, read the address that it prints, and ask the page for the empty catalogue."""
    process = subprocess.Popen(command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT)
    timer = threading.Timer(120, stop, [process])
    timer.start()
    try:
        address = None
        for line in process.stdout:
            if found := re.search(rb"http://127\.0\.0\.1:\d+/\S*", line):
                address = found[0].decode()
                break
        assert address, "Iksha ended without an address"
        jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        browser = urllib.request.build_opener(urllib.request.ProxyHandler({}), jar)
        assert b"<main" in browser.open(address, timeout=30).read()
        base = address.split("/?")[0]
        for route in ("/app.js", "/api/library", "/api/find?q=test"):
            browser.open(base + route, timeout=30).read()
        assert "Set up picture search.cmd" in json.load(browser.open(base + "/api/find/pictures?q=test", timeout=30))["reason"]
        assert json.load(browser.open(base + "/api/overview", timeout=30))["roots"] == []
    finally:
        timer.cancel()
        stop(process)
        process.stdout.close()
        process.wait(30)


def main(archive: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="iksha-check-", ignore_cleanup_errors=True) as temp:
        place, desktop, local = (Path(temp).resolve() / name for name in ("Été 100% (1)", "My désk", "Local"))
        for folder in (place, desktop, local):
            folder.mkdir()
        with zipfile.ZipFile(archive) as packed:
            assert all(name.startswith("project-iksha-windows/") for name in packed.namelist())
            packed.extractall(place)
        folder, env = place / "project-iksha-windows", clean_environment(local)
        python, catalogue = folder / "python/python.exe", local / "iksha/catalogue.iksha.db"

        print("== Licence texts", flush=True)
        texts = {file.stem for file in (folder / "licences").iterdir() if file.stat().st_size > 500}
        assert texts >= {"bzip2", "expat", "libffi", "liblzma", "mpdecimal", "openssl-3", "python-parts", "sqlite", "tcl", "tix", "zlib"}
        assert (folder / "LICENSE").is_file() and (folder / "LICENSE-Python.txt").is_file()

        print("== Setup, twice", flush=True)
        setup = double_click(folder / "Setup.cmd", "--folder", desktop)
        text = run(setup, env, folder)
        assert "new, empty catalogue" in text and "FFmpeg is not installed" in text and "Set up picture search.cmd" in text and "Setup is done" in text
        assert catalogue.is_file()
        assert "Kept the catalogue" in run(setup, env, folder)
        icon = desktop / "Project Iksha.cmd"
        assert str(python).replace("%", "%%") in icon.read_text("utf-8")

        print("== Setup keeps a file of someone else and reports the failure", flush=True)
        other = Path(temp, "other")
        other.mkdir()
        (other / "Project Iksha.cmd").write_text("mine")
        text = run(double_click(folder / "Setup.cmd", "--folder", other), env, folder, expect=1)
        assert "Setup did not finish" in text and (other / "Project Iksha.cmd").read_text() == "mine"

        print("== The icon opens the page before the first scan", flush=True)
        check_page(double_click(icon), env, desktop)

        print("== The picture search is not set up without a yes", flush=True)
        text = run(double_click(folder / "Set up picture search.cmd"), env, desktop, expect=1)
        assert "Apache-2.0" in text and "Nothing was downloaded or changed" in text
        assert "FFmpeg 9.1" in text and "GPL" in text and not (local / "iksha/ffmpeg").exists()
        assert not (local / "iksha/picture-search").exists() and not (local / "iksha/providers.json").exists()

        print("== Folder window and program come from the unpacked folder", flush=True)
        code = "import tkinter; tkinter.Tk().destroy(); import iksha; print(ascii(iksha.__file__))"
        assert ascii(str(folder))[1:-1] in run([str(python), "-P", "-c", code], env, desktop)

        print("== Demo", flush=True)
        assert "matches the generated manifest" in run([str(python), "-P", "-m", "iksha", "demo"], env, desktop)
    print("The Windows folder works")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    if os.name != "nt":
        raise SystemExit("this check needs Windows")
    sys.stdout.reconfigure(errors="backslashreplace")  # The log of the workflow cannot show every letter.
    main(Path(sys.argv[1]).resolve())
