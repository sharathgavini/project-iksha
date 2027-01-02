"""Opening a file of the catalogue in the program that the computer uses for it."""

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from iksha import desktop
from iksha.content import ContentReader
from test_review import client  # noqa: F401


@pytest.fixture
def opened(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop, "open_file", lambda path, folder=False: calls.append((path, folder)))
    return calls


def by_name(db, name):
    return next(r["location_id"] for r in db.execute("SELECT location_id, path FROM locations") if os.fsdecode(r["path"]).lower().endswith(name))


def test_a_file_opens_in_its_program_and_in_its_folder(client, db, media, opened):  # noqa: F811
    path = media[0] / "imports/old/renamed-ride.mp4"
    location = by_name(db, "renamed-ride.mp4")
    client.post("/api/open", {"location_id": location})
    client.post("/api/open", {"location_id": location, "folder": True})
    assert opened == [(str(path), False), (str(path), True)]


def test_the_second_lens_opens_the_whole_360_recording(client, db, opened):  # noqa: F811
    client.post("/api/open", {"location_id": by_name(db, "_10_001.insv")})
    assert opened[0][0].endswith("VID_20260101_080000_00_001.insv")


def test_only_media_of_the_catalogue_can_be_opened(client, db, media, opened):  # noqa: F811
    for name in ("notes.bin", ".xmp"):  # Another program could run what is in such a file.
        client.post("/api/open", {"location_id": by_name(db, name)}, expect=404)
    client.post("/api/open", {"location_id": 999999}, expect=404)
    client.post("/api/open", {"path": "/etc/passwd"}, expect=400)
    location = by_name(db, "renamed-ride.mp4")
    (media[0] / "imports/old/renamed-ride.mp4").write_bytes(b"something else")  # Changed since the scan.
    client.post("/api/open", {"location_id": location}, expect=404)
    db.execute("DELETE FROM roots")
    client.post("/api/open", {"location_id": location}, expect=404)
    assert opened == []


def test_commands_of_a_mac(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="darwin", executable=sys.executable))
    monkeypatch.setattr(desktop.os, "name", "posix")
    monkeypatch.setattr(desktop.subprocess, "run", lambda command, **_: calls.append(command) or SimpleNamespace(returncode=len(calls) // 3))
    desktop.open_file("/v/a b.insv")
    desktop.open_file("/v/a b.insv", folder=True)
    assert calls == [["open", "/v/a b.insv"], ["open", "-R", "/v/a b.insv"]]
    with pytest.raises(desktop.DesktopError, match="Insta360 Studio"):
        desktop.open_file("/v/a b.insv")


@pytest.mark.skipif(os.name != "nt", reason="needs Windows")
def test_windows_asks_for_a_program_if_none_is_set(monkeypatch):
    calls = []

    def start(path, operation="open"):
        calls.append((path, operation))
        if operation == "open":
            raise OSError(22, "no program", path, 1155)
    monkeypatch.setattr(os, "startfile", start)
    desktop.open_file("C:\\v\\a.insv")
    assert calls == [("C:\\v\\a.insv", "open"), ("C:\\v\\a.insv", "openas")]
    monkeypatch.setattr(subprocess, "Popen", lambda command, **_: calls.append(command))
    desktop.open_file("C:\\v v\\a.insv", folder=True)
    assert calls[-1].endswith('explorer.exe" /select,"C:\\v v\\a.insv"')


def test_the_chosen_theme_is_in_the_page_from_the_start(client):  # noqa: F811
    session = client.headers["Cookie"]
    for cookie, expected in (("", b'<html lang="en">'), ("; iksha_theme=dark", b'<html lang="en" data-theme="dark">'),
                             ('; iksha_theme="x><script>"', b'<html lang="en">')):
        _, page = client.send("GET", "/", Cookie=session + cookie)
        assert expected in page


def test_events_have_pictures_to_show(client, db):  # noqa: F811
    from iksha.media import DATE_STAGES
    from iksha.stages import Analyzer
    ContentReader(db).identify_unread()
    Analyzer(db, DATE_STAGES).run()
    events = client.get("/api/library")["events"]
    assert events and all(len(e["samples"]) <= 3 for e in events) and any(e["samples"] for e in events)
    visible = {r[0] for r in db.execute("SELECT content_id FROM locations WHERE kind IN ('video','photo','raw')")}
    assert {i for e in events for i in e["samples"]} <= visible
