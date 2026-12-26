"""Using Iksha without a command line: adding folders on the page, and the icon that starts it."""

import os
import subprocess
import sys
import threading
import time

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
    text = (folder / "Iksha.cmd").read_bytes().decode()
    assert os.path.abspath(state).replace("%", "%%") in text and text.count("\r\n") == text.count("\n")
    (folder / "Iksha.cmd").write_text("mine")
    assert main(["--state", str(state), "shortcut", "--folder", str(folder)]) == 1
    assert (folder / "Iksha.cmd").read_text() == "mine"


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
    monkeypatch.setattr("iksha.cli.webbrowser.open", lambda address: opened.append(address) or True)
    monkeypatch.setattr(web.ReviewServer, "serve_forever", lambda self: None)
    assert main(["--state", str(tmp_path / "s"), "start"]) == 0
    assert (tmp_path / "s").is_dir() and len(opened) == (os.name == "nt")
    assert "http://127.0.0.1" in capsys.readouterr().out
