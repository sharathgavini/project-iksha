"""Using Iksha without a command line: adding folders on the page, and the icon that starts it."""

import os
import runpy
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import scan, snapshot
from iksha import desktop, fixture, web
from iksha.cli import main
from iksha.db import open_catalogue
from test_review import Client, client  # noqa: F401


@pytest.fixture
def fresh(tmp_path):
    """The page before any folder was added."""
    state = tmp_path / "new state"
    open_catalogue(state, create=True).close()
    server = web.serve(str(state))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield Client(server)
    server.shutdown()
    server.close()


def finished(page):
    deadline = time.monotonic() + 10
    while (data := page.get("/api/overview"))["last_scan"]["status"] != "complete":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return data


def test_first_folder_is_added_on_the_page(fresh, tmp_path):
    root = tmp_path.resolve() / "Été photos"
    fixture.write(root / "a/1.jpg", "x", 5000)
    before = snapshot(root)
    assert fresh.get("/api/overview")["roots"] == []
    assert fresh.post("/api/folder/add", {"path": f' "{root}" '})["path"] == str(root)
    data = finished(fresh)
    assert [r["path"] for r in data["roots"]] == [str(root)] and data["inventory"]["files"] == 1
    assert "already part of" in fresh.post("/api/folder/add", {"path": str(root / "a")}, expect=409)["error"]
    assert snapshot(root) == before


@pytest.mark.parametrize("path, status", [
    (None, 400), (5, 400), ("", 400), ("  ", 400), ("relative/folder", 400), ("x" * 5000, 400), ("/a\0b", 400)])
def test_unusable_folders_are_refused(fresh, path, status):
    fresh.post("/api/folder/add", {"path": path}, expect=status)
    assert fresh.get("/api/overview")["roots"] == []


def test_missing_folder_file_and_state_are_refused(fresh, tmp_path):
    fixture.write(tmp_path / "file.jpg", "x", 5)
    for path in (tmp_path / "none", tmp_path / "file.jpg", tmp_path, tmp_path / "new state"):
        assert fresh.post("/api/folder/add", {"path": str(path)}, expect=409)["error"]
    assert fresh.get("/api/overview")["roots"] == []


def test_adding_needs_the_session_and_the_page(client, tmp_path):  # noqa: F811
    body = {"path": str(tmp_path)}
    for route in ("/api/folder/add", "/api/folder/choose"):
        assert client.send("POST", route, body, Origin="http://evil.example")[0].status == 403
        assert client.send("POST", route, body, Cookie="x=1")[0].status == 403


def test_folder_window(fresh, monkeypatch):
    def use(code):
        monkeypatch.setattr(desktop.FolderDialog, "command", (sys.executable, "-c", code))
    use("import sys; sys.stdout.buffer.write('D:/Été'.encode())")
    assert fresh.post("/api/folder/choose", {})["path"] == "D:/Été"
    use("")
    assert fresh.post("/api/folder/choose", {})["path"] is None
    use("raise SystemExit(1)")
    assert "type or paste" in fresh.post("/api/folder/choose", {}, expect=409)["error"]


def test_open_folder_window_closes_with_the_server(monkeypatch):
    monkeypatch.setattr(desktop.FolderDialog, "command", (sys.executable, "-c", "import time; time.sleep(60)"))
    dialog, ended = desktop.FolderDialog(), threading.Event()

    def ask():
        try:
            dialog.ask()
        except desktop.DesktopError:
            ended.set()
    threading.Thread(target=ask, daemon=True).start()
    while dialog._process is None:
        time.sleep(0.01)
    with pytest.raises(desktop.DesktopError, match="already open"):
        dialog.ask()
    dialog.close()
    assert ended.wait(10)


def test_icon(media, db, state, tmp_path, capsys):
    folder = tmp_path / "100% desk"
    folder.mkdir()
    assert main(["--state", str(tmp_path / "typo"), "shortcut", "--folder", str(folder)]) == 1
    for _ in range(2):  # Made again after an update.
        assert main(["--state", str(state), "shortcut", "--folder", str(folder)]) == 0
    text = (folder / desktop.ICON_NAME).read_bytes().decode()
    assert desktop.start_command(state) in text and (os.name != "nt" or text.count("\r\n") == text.count("\n"))
    (folder / desktop.ICON_NAME).write_text("mine")
    assert main(["--state", str(state), "shortcut", "--folder", str(folder)]) == 1
    assert (folder / desktop.ICON_NAME).read_text() == "mine"


def test_the_icon_with_the_old_name_is_replaced(db, state, tmp_path):
    folder, old = tmp_path, tmp_path / desktop.OLD_NAME
    icon = desktop.make_icon(str(state), folder)
    old.write_bytes(icon.read_bytes())
    icon.unlink()
    assert make_new_icon(tmp_path / "second", folder) == 1 and old.exists()  # It opens another catalogue.
    assert make_new_icon(state, folder) == 0 and icon.exists() and not old.exists()
    old.write_text("mine")
    assert make_new_icon(state, folder) == 0 and old.read_text() == "mine"


@pytest.mark.skipif(os.name == "nt", reason="needs a system with sh")
def test_icon_starts_iksha_on_a_mac(db, state, tmp_path):
    folder = tmp_path / "it's a desk"
    folder.mkdir()
    icon = desktop.make_icon(str(state), folder)
    icon.write_text(icon.read_text().replace(" start\n", " summary\n"))
    done = subprocess.run([str(icon)], cwd=folder, capture_output=True, timeout=60)
    assert done.returncode == 0 and b"Catalogue" in done.stdout, done


def test_a_mac_opens_the_page_without_showing_the_address(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(desktop.os, "name", "posix")
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    monkeypatch.setattr(desktop.subprocess, "run", lambda words, check: seen.append((words, Path(words[1]).read_text()))
                        or subprocess.CompletedProcess(words, 0))
    assert desktop.open_page("http://127.0.0.1:1/?token=secret", tmp_path)
    [(words, page)] = seen
    assert "secret" not in " ".join(words) and "token=secret" in page


def make_new_icon(state, folder):
    folder.mkdir(exist_ok=True)
    return main(["--state", str(state), "shortcut", "--new", "--folder", str(folder)])


def test_a_new_icon_needs_no_catalogue(tmp_path, capsys):
    state, folder = tmp_path / "new state", tmp_path / "desk"
    assert make_new_icon(state, folder) == 0
    assert desktop.start_command(state) in (folder / desktop.ICON_NAME).read_text("utf-8")
    db = open_catalogue(state)
    assert db.execute("SELECT count(*) FROM roots").fetchone()[0] == 0
    db.close()
    assert "new, empty catalogue" in capsys.readouterr().out


def test_a_new_icon_keeps_an_existing_catalogue(media, db, state, tmp_path, capsys):
    scan(db, media[0])
    count = "SELECT count(*) FROM locations"
    before = db.execute(count).fetchone()[0]
    for _ in range(2):  # Setup may be run again.
        assert make_new_icon(state, tmp_path / "desk") == 0
    assert db.execute(count).fetchone()[0] == before > 0
    assert "new, empty catalogue" not in capsys.readouterr().out


def test_without_new_a_missing_catalogue_is_still_an_error(tmp_path, capsys):
    assert main(["--state", str(tmp_path / "typo"), "shortcut", "--folder", str(tmp_path)]) == 1
    assert "no catalogue" in capsys.readouterr().err
    assert not (tmp_path / "typo").exists() and not (tmp_path / desktop.ICON_NAME).exists()


def test_a_new_icon_never_hides_another_catalogue(db, state, tmp_path, capsys):
    """Setup on a computer that already uses Iksha must not lead to an empty library."""
    folder = tmp_path / "desk"
    assert make_new_icon(state, folder) == 0
    icon = (folder / desktop.ICON_NAME).read_bytes()
    assert make_new_icon(tmp_path / "second", folder) == 1
    assert "another catalogue" in capsys.readouterr().err
    (folder / desktop.ICON_NAME).write_text("mine")
    assert make_new_icon(tmp_path / "second", folder) == 1
    assert (folder / desktop.ICON_NAME).read_text() == "mine" and not (tmp_path / "second").exists()
    (folder / desktop.ICON_NAME).write_bytes(icon.replace(sys.executable.encode(), b"/old place/python"))
    assert make_new_icon(state, folder) == 0  # The program was moved, but the catalogue is the same.
    assert (folder / desktop.ICON_NAME).read_bytes() == icon


def test_a_new_icon_says_what_is_missing_without_ffmpeg(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    for name in ("IKSHA_FFMPEG", "IKSHA_FFPROBE"):
        monkeypatch.delenv(name, raising=False)
    assert make_new_icon(tmp_path / "s", tmp_path / "desk") == 0
    assert "FFmpeg is not installed" in capsys.readouterr().out
    monkeypatch.setenv("IKSHA_FFMPEG", "here")
    monkeypatch.setenv("IKSHA_FFPROBE", "here")
    assert make_new_icon(tmp_path / "s", tmp_path / "desk") == 0
    assert "FFmpeg" not in capsys.readouterr().out


@pytest.mark.skipif(os.name != "nt", reason="needs Windows")
def test_icon_starts_iksha_on_windows(tmp_path):
    """The real file is run. Its last word is changed, because the page would wait forever."""
    state, folder, media = (tmp_path / name for name in ("state 100% Été", "desk & top", "media"))
    folder.mkdir()
    (folder / "iksha").mkdir()
    (folder / "iksha/__init__.py").write_text("raise SystemExit('wrong program')")
    fixture.write(media / "a.jpg", "x", 5)
    db = open_catalogue(state, create=True)
    scan(db, media.resolve())
    db.close()
    icon = desktop.make_icon(str(state), folder)
    assert desktop.desktop_folder().name
    icon.write_bytes(icon.read_bytes().replace(b" start\r\n", b" summary\r\n"))
    # Explorer also adds a second pair of quotes, because cmd removes the first one.
    done = subprocess.run(f'cmd /s /c ""{icon}""', cwd=folder, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    assert done.returncode == 0 and b"Catalogue: 1 files" in done.stdout, done


@pytest.mark.skipif(os.name != "nt", reason="needs Windows")
def test_folder_window_is_available_on_windows():
    assert subprocess.run([sys.executable, "-c", "import tkinter; tkinter.Tk().destroy()"], timeout=60).returncode == 0


def test_start_works_before_the_first_scan(tmp_path, monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(desktop, "open_page", lambda address, state: opened.append(address) or True)
    monkeypatch.setattr(web.ReviewServer, "serve_forever", lambda self: None)
    assert main(["--state", str(tmp_path / "s"), "start"]) == 0
    assert (tmp_path / "s").is_dir() and len(opened) == 1
    assert "http://127.0.0.1" in capsys.readouterr().out


def test_windows_folder_gets_a_readable_setup_and_deletes_nothing(tmp_path):
    folder = Path(__file__).parents[1] / "tools/windows"
    tool = runpy.run_path(str(folder / "build.py"))
    for raw in (b"a\nb\n", b"a\r\nb\r\n"):  # Git may change line ends.
        assert tool["windows_text"](raw) == b"a\r\nb\r\n"
    assert (folder / "Setup.cmd").read_bytes().isascii()
    fixture.write(tmp_path / "iksha-windows/mine.txt", "x", 5)
    before = snapshot(tmp_path)
    with pytest.raises(SystemExit, match="not empty"):
        tool["build"](tmp_path)
    assert snapshot(tmp_path) == before
