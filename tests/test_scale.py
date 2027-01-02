"""Behaviour that matters for libraries of many terabytes: little reading, visible progress and time limits."""

import io
import os

import pytest

from conftest import scan, snapshot
from iksha import clips, duplicates, fixture, library
from iksha.cli import main
from iksha.content import SAMPLE, SAMPLE_FROM, UNREAD, ContentReader
from iksha.enumerate import LocalFiles
from iksha.exif import EXIF
from iksha.progress import Progress
from iksha.stages import Analyzer
from test_library import photo

BIG = SAMPLE_FROM + 12345


def reader(db, **more):
    return ContentReader(db, sleep=lambda _: None, **more)


@pytest.fixture
def same_size(tmp_path):
    """Six recordings of equal size. Two are copies, and two differ only where no sample looks."""
    root = tmp_path.resolve() / "r"
    for name in ("a", "b", "c"):
        fixture.write(root / f"{name}.mp4", name, BIG)
    fixture.write(root / "copy of a.mp4", "a", BIG)
    data = bytearray((root / "b.mp4").read_bytes())
    data[SAMPLE + 10] ^= 1
    (root / "almost b.mp4").write_bytes(data)
    return root


def test_samples_rule_out_files_without_reading_them(same_size, db):
    before = snapshot(same_size)
    scan(db, same_size)
    assert reader(db).plan() == {"files": 5, "bytes": 5 * BIG, "samples": 5, "sample_bytes": 15 * SAMPLE,
                                 "groups_to_compare": 0, "compare_bytes": 0}
    counts = reader(db).fingerprint()
    assert (counts["read"], counts["ruled_out"], counts["bytes_read"]) == (4, 1, 4 * BIG + 5 * 3 * SAMPLE)
    assert reader(db).fingerprint()["bytes_read"] == 0
    assert duplicates.unresolved(db)["count"] == 0
    assert [g["size"] for g in duplicates.groups(db)] == [BIG]  # Equal samples alone never make a copy.
    assert snapshot(same_size) == before


def test_plan_and_work_agree(same_size, db):
    scan(db, same_size)
    reader(db).fingerprint(every_file=True)  # Read in full, as an earlier version did, so without samples.
    plan = reader(db).plan()
    assert (plan["files"], plan["samples"], plan["groups_to_compare"], plan["compare_bytes"]) == (0, 0, 1, 2 * BIG)
    assert reader(db).fingerprint()["bytes_read"] == 0
    assert reader(db).verify()["bytes_read"] == 2 * BIG
    assert reader(db).plan()["compare_bytes"] == 0
    fixture.write(same_size / "new.mp4", "new", BIG)
    scan(db, same_size)
    assert reader(db).plan()["samples"] == 6
    counts = reader(db).fingerprint()
    assert (counts["read"], counts["bytes_read"]) == (0, 6 * 3 * SAMPLE)


def test_sample_of_a_changed_file_is_not_used(same_size, db):
    scan(db, same_size)
    reader(db).fingerprint()
    fixture.write(same_size / "c.mp4", "a", BIG)
    os.utime(same_size / "c.mp4", ns=(5, 5))
    scan(db, same_size)
    assert reader(db).fingerprint()["read"] == 1
    [group] = duplicates.groups(db)
    assert len(group["members"]) == 3


def test_copy_that_cannot_be_sampled_is_still_considered(same_size, tmp_path, db):
    away = tmp_path.resolve() / "drive"
    fixture.write(away / "c copy.mp4", "c", BIG)
    scan(db, same_size, away)
    os.rename(away, tmp_path / "unplugged")
    assert reader(db).fingerprint([str(same_size)])["read"] == 5


def test_time_limit_keeps_finished_work(same_size, db, state):
    scan(db, same_size)
    clock = iter(range(10**6))
    progress = Progress(minutes=20 / 60, now=lambda: next(clock))
    first = reader(db, progress=progress).fingerprint()
    assert progress.stopped and first["read"] < 4
    assert main(["--state", str(state), "verify", "--minutes", "0"]) == 4
    second = reader(db).fingerprint()
    assert first["read"] + second["read"] == 4
    assert main(["--state", str(state), "verify"]) == 0


def test_progress_shows_an_estimate_but_no_names(same_size, db):
    scan(db, same_size)
    out, clock = io.StringIO(), iter(range(0, 10**7, 5))
    reader(db, progress=Progress(out=out, now=lambda: next(clock))).fingerprint()
    assert "Reading: " in out.getvalue() and " of 4 files" in out.getvalue() and "left" in out.getvalue()
    assert "mp4" not in out.getvalue() and str(same_size) not in out.getvalue()


def test_plan_reads_nothing(same_size, db, state, monkeypatch, capsys):
    scan(db, same_size)
    monkeypatch.setattr(LocalFiles, "open", None)
    assert main(["--state", str(state), "verify", "--plan"]) == 0
    assert "5 files" in capsys.readouterr().out


def test_library_works_before_anything_is_read_in_full(tmp_path, db, monkeypatch):
    root = tmp_path.resolve() / "r"
    photo(root / "a.jpg", seed=b"x" * BIG)
    photo(root / "b.jpg", seed=b"x" * BIG)
    scan(db, root)
    assert reader(db).identify_unread() == 2
    with monkeypatch.context() as patch:
        patch.setattr(ContentReader, "_digest", None)
        assert Analyzer(db, [EXIF]).run()["exif"]["ran"] == 2
    [event] = library.overview(db)["events"]
    assert event["files"] == 2 and event["cameras"] == {"Canon EOS R6": 2}
    assert list(duplicates.groups(db)) == [] and duplicates.unresolved(db)["count"] == 2
    assert reader(db).identify_unread() == 0

    # Decisions made now survive the full reading, and then belong to both copies.
    library.rename(db, "2026", event["event"], "Ride")
    first = library.build(db)[0]["content_id"]
    db.execute("INSERT INTO clips(content_id,start_us,end_us,note,created_at,updated_at) VALUES(?,0,5,'',1,1)", (first,))
    counts = reader(db).fingerprint()
    assert (counts["read"], counts["silent_changes"]) == (2, 0)
    reader(db).verify()
    assert Analyzer(db, [EXIF]).run()["exif"] == {
        "ran": 0, "reused": 1, "failed": 0, "busy": 0, "blocked": 0, "unavailable": 0}
    [event] = library.overview(db)["events"]
    assert (event["event"], event["files"]) == ("Ride", 1)
    assert [c["source"]["state"] for c in clips.listing(db)] == ["ready"]
    assert db.execute("SELECT count(*) FROM contents WHERE algorithm=?", (UNREAD,)).fetchone()[0] == 0
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_changed_file_does_not_inherit_quick_results(tmp_path, db):
    root = tmp_path.resolve() / "r"
    photo(root / "a.jpg")
    scan(db, root)
    reader(db).identify_unread()
    Analyzer(db, [EXIF]).run()
    photo(root / "a.jpg", taken="2027:01:01 08:00:00", seed=b"new")
    reader(db).fingerprint(every_file=True)  # Before any scan has noticed the change.
    assert library.build(db) == []  # Not shown with the old date, nor as undated.
    assert Analyzer(db, [EXIF]).run()["exif"]["ran"] == 1
    assert library.build(db)[0]["taken"].year == 2027


def test_dates_only_needs_no_other_program(tmp_path, state, monkeypatch):
    root = tmp_path.resolve() / "r"
    photo(root / "a.jpg")
    monkeypatch.setattr("iksha.media.run_tool", None)
    assert main(["--state", str(state), "scan", str(root)]) == 0
    assert main(["--state", str(state), "analyze", "--dates"]) == 0


def test_files_waiting_for_analysis_do_not_look_undated(tmp_path, db, state, capsys):
    root = tmp_path.resolve() / "secret folder"
    photo(root / "holiday.jpg")
    scan(db, root)
    reader(db).fingerprint(every_file=True)
    photo(root / "later.jpg", taken="2026:01:02 08:00:00")
    scan(db, root)
    data = library.overview(db)
    assert (data["events"], data["not_analysed"], data["if_moved"]["without_date"]) == ([], 2, 0)
    Analyzer(db, [EXIF]).run()
    data = library.overview(db)
    assert (len(data["events"]), data["not_analysed"]) == (1, 1)
    assert main(["--state", str(state), "coverage"]) == 0
    out = capsys.readouterr().out
    assert "Canon EOS R6: 1 (jpg 1)" in out and "EXIF 1" in out
    assert not any(word in out for word in ("holiday", "later", "secret", "2026"))


def test_photo_details_take_few_reads(tmp_path):
    from iksha.exif import read_exif
    from iksha.stages import StageInput

    photo(tmp_path / "a.jpg", seed=b"x" * 500_000)

    class Counting:
        reads = 0

        def __init__(self, handle):
            self.seek, self._read = handle.seek, handle.read

        def read(self, length):
            Counting.reads += 1
            return self._read(length)

    with open(tmp_path / "a.jpg", "rb", buffering=0) as handle:
        assert read_exif(StageInput(Counting(handle), "", 0, {}, ""))["exif"]["camera_model"] == "Canon EOS R6"
    assert Counting.reads == 1


def test_mac_helper_files_are_not_media(tmp_path, db):
    root = tmp_path.resolve() / "r"
    photo(root / "a.jpg")
    for name in ("._a.jpg", "._b.mpg", "sub/._c.CR3"):
        fixture.write(root / name, "helper", 4096)
    before = snapshot(root)
    scan(db, root)
    assert reader(db).plan()["files"] == 0
    assert reader(db).fingerprint(every_file=True)["read"] == 1
    assert reader(db).verify()["compared"] == 0
    assert duplicates.unresolved(db)["count"] == 0 and list(duplicates.groups(db)) == []
    Analyzer(db, [EXIF]).run()
    data = library.overview(db)
    assert (sum(e["files"] for e in data["events"]), data["not_analysed"]) == (1, 0)
    assert [t["type"] for t in library.coverage(db)["types"]] == ["jpg"]
    assert snapshot(root) == before


def test_rescan_puts_helper_files_right(tmp_path, db):
    """A catalogue from an earlier version has them as photos that were already read."""
    root = tmp_path.resolve() / "r"
    for name in ("._a.jpg", "._b.jpg"):
        fixture.write(root / name, "helper", 4096)
    scan(db, root)
    db.execute("UPDATE locations SET kind='photo'")
    reader(db).fingerprint()
    assert len(list(duplicates.groups(db))) == 1
    scan(db, root)
    assert list(duplicates.groups(db)) == [] and library.coverage(db)["types"] == []


def test_coverage_counts_copies_under_their_own_type(tmp_path, db):
    root = tmp_path.resolve() / "r"
    fixture.write(root / "a.mpg", "same", 5000)
    fixture.write(root / "b.mp4", "same", 5000)
    fixture.write(root / "DJI_19700101000000_0001_D.mp4", "clock", 5000)
    scan(db, root)
    reader(db).fingerprint(every_file=True)
    Analyzer(db, [EXIF]).run()
    db.execute("INSERT INTO stage_results(content_id,stage,version,settings,inputs,context,state,attempts,error,finished_at) "
               "SELECT content_id,'metadata','4','{}','[]','','failed',3,'secret name.mpg: odd',1 FROM locations WHERE ext='mpg'")
    data = library.coverage(db)
    assert {t["type"]: (t["files"], t["analysed"], t["date_from"]) for t in data["types"]} == {
        "mp4": (2, 2, {"none": 1, "clock was not set": 1}), "mpg": (1, 1, {"none": 1})}
    assert {p["reason"] for p in data["problems"]} == {"another error"} and "secret" not in str(data)
