import shutil
import threading

import pytest

from conftest import scan, snapshot
from iksha import duplicates, fixture, library, web
from iksha.content import ContentReader
from iksha.db import open_catalogue
from iksha.exif import EXIF, read_exif
from iksha.stages import Analyzer, Stage, StageInput
from test_review import Client

JPEG = b"\xff\xd8\xff\xd9"


def photo(path, make="Canon", model="Canon EOS R6", taken="2026:01:01 08:00:00", zone=None, seed=b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(fixture.with_exif(JPEG, fixture.exif_block(make, model, taken, zone)) + seed)


def analyse(db, root):
    scan(db, root)
    ContentReader(db).fingerprint(every_file=True)
    return Analyzer(db, [EXIF]).run()["exif"]


def exif_of(path):
    with open(path, "rb", buffering=0) as handle:
        return read_exif(StageInput(handle, "", 0, {}, ""))["exif"]


@pytest.fixture
def trip(tmp_path):
    root = tmp_path.resolve() / "trip"
    photo(root / "a/IMG_0001.JPG", zone="+05:30")
    photo(root / "b/img_0001.jpg", taken="2026:01:01 09:00:00")
    photo(root / "phone/IMG_0001.JPG", "Google", "Pixel 9", "2026:01:01 13:00:00")
    photo(root / "phone/IMG_0002.JPG", "Google", "Pixel 9", "2026:02:10 18:00:00")
    (root / "a/IMG_0001.CR3").write_bytes(b"raw without its own date")
    (root / "loose").mkdir()
    (root / "loose/scan.png").write_bytes(b"\x89PNG no date")
    (root / "edit.prproj").write_bytes(b"project")
    return root


def test_exif_values(tmp_path):
    photo(tmp_path / "a.jpg", zone="+05:30")
    assert exif_of(tmp_path / "a.jpg") == {
        "captured_at": "2026-01-01T08:00:00", "time_zone": "+05:30", "camera_make": "Canon",
        "camera_model": "Canon EOS R6", "lens": None, "orientation": None, "has_location": False}
    (tmp_path / "a.nef").write_bytes(fixture.exif_block("NIKON", "Z 6", "2026:01:01 08:00:00"))
    assert exif_of(tmp_path / "a.nef")["camera_model"] == "Z 6"


def test_damaged_exif_never_fails_or_hangs(tmp_path):
    whole = fixture.with_exif(JPEG, fixture.exif_block("Canon", "R6", "2026:01:01 08:00:00", "+05:30"))
    file = tmp_path / "x.jpg"
    for cut in range(len(whole)):
        file.write_bytes(whole[:cut])
        exif_of(file)
        file.write_bytes(whole[:cut] + b"\xff" * (len(whole) - cut))
        exif_of(file)


def test_one_event_across_cameras(trip, db):
    before = snapshot(trip)
    analyse(db, trip)
    data = library.overview(db)
    events = {(e["year"], e["event"]): e for e in data["events"]}
    assert set(events) == {("2026", "2026-01-01 08.00"), ("2026", "2026-02-10 18.00"), ("Unclassified", "No capture date")}
    assert events["2026", "2026-01-01 08.00"]["cameras"] == {"Canon EOS R6": 3, "Google Pixel 9": 1}
    items = {i["name"]: i for i in library.event(db, "2026", "2026-01-01 08.00")["items"]}
    assert items["IMG_0001.CR3"]["date_source"] == "companion file IMG_0001.JPG"
    plan = data["if_moved"]
    assert (plan["name_collisions"], plan["without_date"], plan["editor_project_count"]) == (1, 1, 1)
    assert plan["collisions"][0]["files"] == 2  # Same camera and name, apart from letter case.
    assert plan["editor_projects"][0]["program"] == "Premiere Pro"
    assert plan["time_zone_unknown"] == 3
    assert snapshot(trip) == before


def test_event_names_stay_with_their_files(trip, db):
    analyse(db, trip)
    library.rename(db, "2026", "2026-01-01 08.00", "  New Year   ride ")
    photo(trip / "c/earlier.jpg", taken="2026:01:01 05:00:00")  # Moves the automatic start of the event.
    shutil.move(trip / "a", trip / "moved")
    analyse(db, trip)
    events = {e["event"]: e for e in library.overview(db)["events"]}
    assert events["New Year ride"]["files"] == 4 and events["2026-01-01 05.00"]["files"] == 1
    for bad in ("a/b", "x" * 101, 5, "tab\tname"):
        with pytest.raises(ValueError):
            library.rename(db, "2026", "New Year ride", bad)
    library.rename(db, "2026", "New Year ride", "")
    assert "New Year ride" not in {e["event"] for e in library.overview(db)["events"]}


def test_unset_camera_clock_is_not_a_date(tmp_path, db):
    root = tmp_path.resolve() / "r"
    photo(root / "a.jpg", taken="1980:01:01 00:00:00")
    photo(root / "b.jpg", taken="0000:00:00 00:00:00")
    analyse(db, root)
    assert [e["year"] for e in library.overview(db)["events"]] == ["Unclassified"]


def test_library_routes(trip, state, db):
    analyse(db, trip)
    server = web.serve(str(state))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        client = Client(server)
        assert len(client.get("/api/library")["events"]) == 3
        body = {"year": "2026", "event": "2026-02-10 18.00", "name": "Dinner"}
        client.post("/api/library/name", {**body, "name": "a/b"}, expect=400)
        client.post("/api/library/name", body)
        assert client.get("/api/library/event?year=2026&event=Dinner")["files"] == 1
        client.post("/api/library/name", body, expect=404)
    finally:
        server.shutdown()
        server.close()


@pytest.mark.parametrize("raw", ["shoot/RAW/IMG_1.CR3", "shoot/JPEG/RAW/IMG_1.CR3", "shoot/IMG_1.CR3"])
def test_raw_in_a_nearby_folder_protects_the_jpeg(tmp_path, db, raw):
    root = tmp_path.resolve() / "r"
    fixture.write(root / "shoot/JPEG/IMG_1.JPG", "same", 1000)
    fixture.write(root / "backup/deep/IMG_1.JPG", "same", 1000)
    fixture.write(root / raw, "raw", 5000)
    scan(db, root)
    reader = ContentReader(db)
    reader.fingerprint()
    reader.verify()
    group = next(iter(duplicates.groups(db)))
    reasons = [m["excluded_because"] for m in group["members"]]
    assert "may belong to a RAW or JPEG file in a nearby folder" in reasons
    assert group["excess_bytes"] == 0


def test_long_stage_keeps_its_claim(tmp_path, state, db, monkeypatch):
    root = tmp_path.resolve() / "r"
    fixture.write(root / "x.mp4", "x", 100)
    scan(db, root)
    ContentReader(db).fingerprint(every_file=True)
    monkeypatch.setattr("iksha.stages.LEASE_SECONDS", 0.4)
    other, seen = open_catalogue(state), []

    def slow(job):
        threading.Event().wait(1.0)  # Longer than the lease.
        seen.append(Analyzer(other, [Stage("slow", "1", lambda _: {}, frozenset({"video"}))]).run()["slow"])
        return {"by": "first"}

    assert Analyzer(db, [Stage("slow", "1", slow, frozenset({"video"}))]).run()["slow"]["ran"] == 1
    assert seen[0]["busy"] == 1
    other.close()
