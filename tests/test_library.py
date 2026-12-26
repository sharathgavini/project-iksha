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
        return read_exif(StageInput(handle, "", path.stat().st_size, {}, ""))["exif"]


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


def places(db):
    return {i["name"].decode(): (i["event"], i["taken"] and i["taken"].isoformat()) for i in library.build(db)}


def first_named(db, name):
    return next(i for i in library.build(db) if i["name"] == name.encode())


def test_wrong_clock_is_corrected_for_one_event(trip, db):
    before = snapshot(trip)
    analyse(db, trip)
    late = first_named(db, "IMG_0002.JPG")  # The phone really took it during the first ride.
    saved = library.correct_clock(db, late["year"], late["event"], late["content_id"], "2026-01-01T10:00", False)
    assert saved["event"] == "2026-01-01 08.00" and saved["seconds"] < 0
    assert places(db)["IMG_0002.JPG"] == ("2026-01-01 08.00", "2026-01-01T10:00:00")
    shown = {i["name"]: i for i in library.event(db, "2026", "2026-01-01 08.00", "Google Pixel 9")["items"]}
    assert shown["IMG_0002.JPG"]["written"] == "2026-02-10T18:00:00"
    assert shown["IMG_0001.JPG"]["correction"] == 0  # Same phone, other day.
    # A second correction in the merged event does not undo the first.
    other = next(i for i in library.build(db) if i["name"] == b"IMG_0001.JPG" and i["camera"] == "Google Pixel 9")
    library.correct_clock(db, other["year"], other["event"], other["content_id"], "2026-01-01T13:05", False)
    assert places(db)["IMG_0002.JPG"][1] == "2026-01-01T10:00:00"
    row = next(r for r in library.overview(db)["corrections"] if r["seconds"] < 0)
    library.remove_correction(db, row["correction_id"])
    assert places(db)["IMG_0002.JPG"][0] == "2026-02-10 18.00"
    assert snapshot(trip) == before


def test_whole_camera_correction_covers_companions_and_later_imports(trip, db):
    analyse(db, trip)
    one = first_named(db, "img_0001.jpg")
    library.correct_clock(db, one["year"], one["event"], one["content_id"], "2027-01-01T09:00:00", True)
    photo(trip / "later/IMG_0500.JPG", taken="2026:01:01 08:30:00")
    analyse(db, trip)
    now = places(db)
    assert now["IMG_0500.JPG"] == ("2027-01-01 08.00", "2027-01-01T08:30:00")
    assert now["IMG_0001.CR3"] == ("2027-01-01 08.00", "2027-01-01T08:00:00")  # Follows its JPEG, once.
    # One event can still be an exception, also back to the time as written.
    one = first_named(db, "img_0001.jpg")
    library.correct_clock(db, one["year"], one["event"], one["content_id"], "2026-01-01T09:00:00", False)
    assert places(db)["img_0001.jpg"][1] == "2026-01-01T09:00:00"
    assert [r["seconds"] == 0 for r in library.overview(db)["corrections"]].count(True) == 1


def test_clock_corrections_that_make_no_sense_are_refused(trip, db):
    analyse(db, trip)
    good = first_named(db, "img_0001.jpg")
    raw, undated = first_named(db, "IMG_0001.CR3"), first_named(db, "scan.png")

    def fix(item, actual="2026-01-02T00:00", whole=False, event=None):
        library.correct_clock(db, item["year"], event or item["event"], item["content_id"], actual, whole)

    for actual in (None, 5, "", "soon", "2026-01-02T00:00+05:30", "1900-01-01T00:00"):
        with pytest.raises(ValueError):
            fix(good, actual)
    for item in (raw, undated):  # Neither has a time of its own.
        with pytest.raises(ValueError):
            fix(item)
    with pytest.raises(LookupError):
        fix(good, event="elsewhere")
    for bad in (99, None, "1", True):
        with pytest.raises(LookupError):
            library.remove_correction(db, bad)
    photo(trip / "x/nameless.jpg", "", "", "2026:01:01 08:00:00")
    analyse(db, trip)
    with pytest.raises(ValueError, match="different cameras"):
        fix(first_named(db, "nameless.jpg"), whole=True)
    assert library.overview(db)["corrections"] == []


def test_clock_routes(trip, state, db):
    analyse(db, trip)
    item = first_named(db, "IMG_0002.JPG")
    server = web.serve(str(state))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        client = Client(server)
        body = {"year": item["year"], "event": item["event"], "content_id": item["content_id"], "whole_camera": False}
        client.post("/api/clock", {**body, "actual": "never"}, expect=400)
        assert client.post("/api/clock", {**body, "actual": "2026-01-01T10:00"})["event"] == "2026-01-01 08.00"
        client.post("/api/clock", {**body, "actual": "2026-01-01T10:00"}, expect=404)  # It has moved.
        [row] = client.get("/api/library")["corrections"]
        client.post("/api/clock/remove", {"correction_id": row["correction_id"]})
        client.post("/api/clock/remove", {"correction_id": row["correction_id"]}, expect=404)
    finally:
        server.shutdown()
        server.close()
