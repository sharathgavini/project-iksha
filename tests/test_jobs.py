"""Long work that is started, watched and stopped on the review page."""

import time

import pytest

from conftest import scan, snapshot
from iksha import fixture, library, web
from iksha.cli import main
from iksha.content import ContentReader
from iksha.jobs import JobBusy, exclusive
from iksha.media import DATE_STAGES
from iksha.progress import Progress, StopWork
from iksha.stages import Analyzer
from test_library import photo
from test_review import client  # noqa: F401


def wait(client):
    deadline = time.monotonic() + 20
    while (job := client.get("/api/job")["job"])["state"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return job


@pytest.fixture
def slow(monkeypatch):
    """Every block takes a moment, so that a job can be watched while it runs."""
    add = Progress.add

    def waiting(self, size=0, files=0):
        time.sleep(0.05)
        add(self, size, files)
    monkeypatch.setattr(Progress, "add", waiting)


def test_dates_are_read_from_the_page(client, db, media):
    root, _ = media
    photo(root / "a.jpg")
    scan(db, root)
    before = snapshot(root)
    waiting = lambda: client.get("/api/overview")["roots"][0]["without_dates_read"]  # noqa: E731
    assert client.get("/api/job") == {"job": None} and waiting() > 5
    client.post("/api/job/start", {"kind": "dates"})
    job = wait(client)
    assert job["state"] == "done" and job["result"]["new"] > 0
    assert waiting() == 0
    assert any(i["camera"] == "Canon EOS R6" for i in library.build(db))
    assert str(root) not in str(job) and snapshot(root) == before


def test_duplicates_are_checked_from_the_page(client, db, media):
    root, _ = media
    fixture.write(root / "new/x.mp4", "fresh", 70_000)
    fixture.write(root / "new/y.mp4", "fresh", 70_000)
    scan(db, root)
    before = snapshot(root)
    assert client.get("/api/plan")["files"] == 2
    client.post("/api/job/start", {"kind": "duplicates"})
    assert wait(client)["result"] == {"new": 3, "problems": 0, "notes": []}
    assert client.get("/api/plan")["files"] == 0
    assert snapshot(root) == before


def test_only_one_job_at_a_time_and_it_can_be_stopped(client, db, media, slow, state, capsys):
    root, _ = media
    for number in range(40):
        fixture.write(root / f"new/{number}.mp4", "fresh", 70_000)
    scan(db, root)
    client.post("/api/job/start", {"kind": "duplicates"})
    client.post("/api/job/start", {"kind": "dates"}, expect=409)
    client.post("/api/scan", {"dir_ids": [client.get("/api/overview")["roots"][0]["dir_id"]]}, expect=409)
    assert main(["--state", str(state), "verify"]) == 1 and "another window" in capsys.readouterr().err
    assert main(["--state", str(state), "verify", "--plan"]) == 0
    while not client.get("/api/job")["job"]["done"]:
        time.sleep(0.01)
    client.post("/api/job/stop", {})
    job = wait(client)
    assert job["state"] == "stopped" and 0 < job["done"] < 40
    assert ContentReader(db).plan()["files"] == 40 - job["done"]  # Finished files are not read again.
    client.post("/api/job/start", {"kind": "duplicates"})
    client.post("/api/job/stop", {})
    wait(client)


def test_closing_the_page_server_stops_the_job(media, db, state, slow):
    root, _ = media
    scan(db, root)
    server = web.serve(str(state))
    server.start_job("duplicates")
    server.close()
    assert not server.job.running
    with exclusive(state):
        with pytest.raises(JobBusy), exclusive(state):
            pass
    with exclusive(state):
        pass


def test_failure_is_shown(client, monkeypatch):
    monkeypatch.setitem(web.KINDS, "dates", lambda *_: 1 / 0)
    client.post("/api/job/start", {"kind": "dates"})
    job = wait(client)
    assert (job["state"], job["error"]) == ("failed", "division by zero")


@pytest.mark.parametrize("kind", [None, 1, [], "delete"])
def test_unknown_jobs_are_refused(client, kind):
    client.post("/api/job/start", {"kind": kind}, expect=400)
    client.post("/api/job/stop", {})


def test_stop_comes_in_the_middle_of_a_file():
    progress = Progress()
    progress.start("Reading", 1, 100)
    progress.add(10)
    progress.stop()
    with pytest.raises(StopWork):
        progress.add(10)
    assert progress.expired() and progress.read == 10


def test_library_is_built_once_and_again_after_any_change(client, db, media, monkeypatch):
    root, _ = media
    photo(root / "a.jpg")
    scan(db, root)
    ContentReader(db).identify_unread()
    Analyzer(db, DATE_STAGES).run()
    built = []
    build = library.build
    monkeypatch.setattr(library, "build", lambda db: built.append(1) or build(db))
    named = lambda: [e["event"] for e in client.get("/api/library")["events"]]  # noqa: E731
    [event] = [e for e in client.get("/api/library")["events"] if "Canon EOS R6" in e["cameras"]]
    path = f"/api/library/event?year={event['year']}&event={event['event'].replace(' ', '%20')}"
    client.get(path)
    client.get(path)
    assert len(built) == 1
    client.post("/api/library/name", {"year": event["year"], "event": event["event"], "name": "Ride"})
    assert "Ride" in named()
    library.rename(db, event["year"], "Ride", "Tour")  # Another window.
    assert "Tour" in named()

    monkeypatch.setattr(web.ReviewServer, "busy", True)  # A job writes all the time, but an edit shows at once.
    db.execute("UPDATE locations SET last_seen_at=last_seen_at+1")
    before = len(built)
    named()
    assert len(built) == before
    client.post("/api/library/name", {"year": event["year"], "event": "Tour", "name": "Trip"})
    assert "Trip" in named()


def test_reachable_copies_are_remembered_for_a_while(tmp_path):
    clock = [0.0]
    files = web.RememberedFiles(now=lambda: clock[0])
    path = tmp_path / "a"
    with pytest.raises(FileNotFoundError):
        files.lstat(str(path))
    path.write_bytes(b"x")
    with pytest.raises(FileNotFoundError):
        files.lstat(str(path))
    clock[0] = 61  # A short interruption of the network must not hide copies for long.
    assert files.lstat(str(path)).st_size == 1
    path.unlink()
    clock[0] = 600
    assert files.lstat(str(path)).st_size == 1
    files.forget()
    with pytest.raises(FileNotFoundError):
        files.lstat(str(path))
