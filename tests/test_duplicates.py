import csv
import io
import json
import os
import shutil
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import scan, snapshot
from iksha import db as store
from iksha import duplicates, fixture, paths
from iksha.cli import main
from iksha.companions import group_key
from iksha.content import ContentReader
from iksha.db import open_catalogue
from iksha.enumerate import LocalFiles
from iksha.stages import Analyzer, Stage, StageError


def quiet(db, files=None):
    return ContentReader(db, files, sleep=lambda _: None)


def confirm(db, *folders):
    scan(db, *folders)
    quiet(db).fingerprint()
    return quiet(db).verify()


def by_name(group):
    return {Path(m["path"]).name: m for m in group["members"]}


def only(db, folders=None, files=None):
    found = [g for g in duplicates.groups(db, folders, files)]
    assert len(found) == 1
    return found[0]


class CountingStage:
    """Stands in for expensive inference and counts its calls."""

    def __init__(self):
        self.calls = []

    def stage(self, name="tag", version="1", needs=(), **settings):
        def run(job):
            self.calls.append(name)
            return {"seen": len(job.file.read()), "settings": settings, "from": sorted(job.inputs)}
        return Stage(name, version, run, frozenset({"video", "photo"}), settings, needs)


# Finding and confirming copies

def test_fixture_duplicates_are_confirmed_and_sources_stay_unchanged(media, db):
    root, manifest = media
    before = snapshot(root)
    result = confirm(db, root)
    assert (result["compared"], result["bytes_read"]) == (2, 200_000)
    group = only(db)
    assert sorted(os.path.relpath(m["path"], root).replace(os.sep, "/") for m in group["members"]) == [
        paths.show(p) for p in manifest["duplicates"][0]]
    assert (group["status"], group["excess_copies"], group["excess_bytes"]) == ("confirmed", 2, 100_000)
    assert all(m["compared_at"] and m["digest_read_at"] for m in group["members"])
    assert "same-size-different.mp4" not in by_name(group)
    assert snapshot(root) == before


def test_only_size_candidates_are_read_and_rescans_read_nothing(media, db):
    root, _ = media
    scan(db, root)
    counts = quiet(db).fingerprint()
    # Four 50000-byte clips, two 4096-byte photos and two 20000-byte recordings.
    assert (counts["read"], counts["bytes_read"]) == (8, 4 * 50000 + 2 * 4096 + 2 * 20000)
    scan(db, root)
    assert quiet(db).fingerprint()["bytes_read"] == 0


def test_equal_digest_alone_is_not_confirmed(media, db):
    root, _ = media
    scan(db, root)
    quiet(db).fingerprint()
    group = only(db)
    assert (group["status"], group["excess_bytes"], group["suggested_keeper"]) == ("same-digest", 0, None)


def test_wrong_digest_is_caught_by_byte_comparison(media, db):
    root, _ = media
    scan(db, root)
    quiet(db).fingerprint()
    wrong = db.execute("SELECT content_id FROM locations WHERE CAST(path AS TEXT) LIKE '%renamed-ride%'").fetchone()[0]
    db.execute("UPDATE locations SET content_id=? WHERE CAST(path AS TEXT) LIKE '%same-size-different%'", (wrong,))
    assert quiet(db).verify()["mismatched"] == 1
    assert all(g["status"] != "confirmed" or "same-size-different.mp4" not in by_name(g)
               for g in duplicates.groups(db))


def test_file_changing_during_read_is_retried_then_reported(media, db):
    root, _ = media
    target = root / "imports/old/renamed-ride.mp4"
    scan(db, root)

    class Growing(LocalFiles):
        """Appends to the file after it was opened and read, as a running copy would."""
        times = 99

        def lstat(self, path):
            if path == str(target) and self.times:
                self.times -= 1
                with open(target, "ab") as out:
                    out.write(b"x")
            return super().lstat(path)

    files = Growing()
    assert quiet(db, files).fingerprint()["failed"] == 1
    row = db.execute("SELECT * FROM locations WHERE CAST(path AS TEXT) LIKE '%renamed-ride%'").fetchone()
    assert (row["read_error"], row["content_id"]) == ("unstable", None)
    assert files.times == 96
    reasons = {Path(i["path"]).name: i["reason"] for i in duplicates.unresolved(db)["items"]}
    assert reasons == {"renamed-ride.mp4": "unstable"}

    files.times = 1  # Settles after one retry.
    assert quiet(db, files).fingerprint()["failed"] == 0
    scan_id, _ = scan(db, root)
    change = db.execute("SELECT change, old_size FROM scan_changes WHERE scan_id=?", (scan_id,)).fetchall()
    assert [tuple(r) for r in change] == [("modified", 50000)]  # Noticed by the read, reported by the scan.


def test_changed_copy_voids_its_evidence(media, db):
    root, _ = media
    confirm(db, root)
    fixture.write(root / "imports/old/renamed-ride.mp4", "edited", 50000)
    group = only(db)  # Not rescanned yet, but no longer trusted.
    assert by_name(group)["renamed-ride.mp4"]["availability"] == "changed"
    assert group["excess_copies"] == 1
    scan(db, root)
    assert db.execute("SELECT count(*) FROM comparisons").fetchone()[0] <= 1
    quiet(db).fingerprint()
    quiet(db).verify()
    assert set(by_name(only(db))) == {"ride.mp4", "ride copy.mp4"}


def test_rewriting_the_same_bytes_needs_a_new_comparison(media, db):
    root, _ = media
    confirm(db, root)
    fixture.write(root / "imports/old/renamed-ride.mp4", "ride", 50000)
    quiet(db).fingerprint(full=True)
    # The other copies were compared with this one, so their evidence depended on it.
    assert (only(db)["status"], only(db)["excess_copies"]) == ("same-digest", 0)
    quiet(db).verify()
    assert only(db)["excess_copies"] == 2


def test_full_read_finds_a_silent_change(media, db):
    root, _ = media
    confirm(db, root)
    clip = root / "imports/old/renamed-ride.mp4"
    clip.write_bytes(b"!" + clip.read_bytes()[1:])
    info = LocalFiles().lstat(str(clip))
    # Pretend the storage reported unchanged size and times.
    db.execute("UPDATE locations SET mtime_ns=?, ctime_ns=? WHERE path=?",
               (info.st_mtime_ns, info.st_ctime_ns, paths.key(str(clip))))
    assert quiet(db).fingerprint()["read"] == 0
    assert quiet(db).fingerprint(full=True)["silent_changes"] == 1
    assert "renamed-ride.mp4" not in by_name(only(db))


# What counts as excess

def copies(root, *names, size=1000, seed="same"):
    for name in names:
        fixture.write(root / name, seed, size)


def test_three_independent_copies_count_twice_and_protected_ones_do_not(tmp_path, db, state):
    root = tmp_path.resolve() / "r"
    copies(root, "a/x.mp4", "b/y.mp4", "c/z.mp4")
    confirm(db, root)
    assert only(db)["excess_bytes"] == 2000
    main(["--state", str(state), "protect", str(root / "c"), "--reason", "nightly backup"])
    group = only(db)
    assert group["excess_bytes"] == 1000
    assert group["suggested_keeper"] == {"path": str(root / "c/z.mp4"), "reason": "protected: nightly backup"}
    main(["--state", str(state), "protect", str(root / "b")])
    assert only(db)["excess_bytes"] == 0


def test_hard_links_are_aliases_not_copies(tmp_path, db):
    root = tmp_path.resolve() / "r"
    copies(root, "a/x.mp4")
    (root / "b").mkdir()
    os.link(root / "a/x.mp4", root / "b/y.mp4")
    confirm(db, root)
    group = only(db)
    assert (group["status"], group["excess_bytes"]) == ("aliases-only", 0)
    copies(root, "c/z.mp4")
    confirm(db, root)
    group = only(db)
    assert (group["status"], group["excess_bytes"]) == ("confirmed", 0)
    assert sum(m["alias_of"] is not None for m in group["members"]) == 1


@pytest.mark.parametrize("companion", ["x.CR3", "x.xmp", "X.JPG.xmp", "x_proxy.mov"])
def test_companion_files_block_cleanup(tmp_path, db, companion):
    root = tmp_path.resolve() / "r"
    copies(root, "a/x.JPG", "b/y.JPG")
    copies(root, f"a/{companion}", seed="other", size=5)
    confirm(db, root)
    group = only(db)
    assert group["status"] == "confirmed" and group["excess_bytes"] == 0
    assert by_name(group)["x.JPG"]["excluded_because"] == "has companion files"


def left_out(db):
    """The reasons on the page, after checking that every identical copy is accounted for."""
    data = duplicates.summary(db)
    reasons = {r["reason"]: r["copies"] for r in data["not_counted"]}
    assert data["identical_copies"] == data["excess_copies"] + sum(
        n for r, n in reasons.items() if r not in ("missing", "gone", "unreachable", "changed", "touched", "not compared"))
    return data["identical_copies"], data["excess_copies"], reasons


def test_every_copy_that_is_not_counted_has_a_reason(tmp_path, db, state):
    root = tmp_path.resolve() / "r"
    for folder in ("a", "b", "c"):  # A photo in RAW and JPEG, copied twice as a whole.
        copies(root, f"{folder}/1/x.JPG")
        copies(root, f"{folder}/1/x.CR3", seed="raw")
    confirm(db, root)
    assert left_out(db) == (4, 0, {"set": 4})
    assert duplicates.summary(db)["identical_bytes"] == 4000
    copies(root, "c/1/x.xmp", seed="edits", size=5)  # Now one of the sets has something that the others lack.
    confirm(db, root)
    assert left_out(db) == (4, 0, {"set": 2, "companions": 2})
    copies(root, "d/x.JPG")
    confirm(db, root)
    assert left_out(db)[:2] == (5, 0)

    main(["--state", str(state), "protect", str(root)])
    assert left_out(db) == (5, 0, {"protected": 5})
    main(["--state", str(state), "protect", str(root), "--remove"])
    os.rename(root / "b", tmp_path / "gone")
    assert left_out(db)[2]["gone"] == 2
    scan(db, root)
    assert left_out(db)[2]["missing"] == 2


def test_reasons_tell_a_change_from_a_drive_that_does_not_answer(tmp_path, db):
    root = tmp_path.resolve() / "r"
    copies(root, "a/x.mp4", "b/y.mp4")
    confirm(db, root)
    y = root / "b/y.mp4"
    info = y.stat()

    class Away(LocalFiles):
        answer = OSError("the network name is no longer available")

        def lstat(self, path):
            if path.endswith("y.mp4"):
                if isinstance(self.answer, Exception):
                    raise self.answer
                return self.answer
            return super().lstat(path)

    def seen(answer):
        files = Away()
        files.answer = answer
        data = duplicates.summary(db, files=files)
        assert (data["excess_bytes"], data["groups_total"], data["away"]) == (0, 1, 1)
        return [r["reason"] for r in data["not_counted"]]
    known = LocalFiles().lstat(str(y))

    def like(**other):
        return SimpleNamespace(**{n: getattr(known, n) for n in ("st_size", "st_mtime_ns", "st_ctime_ns", "st_mode")} | other)
    assert seen(OSError("x")) == ["unreachable"]
    assert seen(like(st_ctime_ns=0)) == ["unreachable"]
    assert seen(like(st_ctime_ns=known.st_ctime_ns + 1)) == ["touched"]
    assert seen(like(st_mtime_ns=info.st_mtime_ns + 10**9)) == ["changed"]


def test_totals_do_not_depend_on_the_number_of_groups_shown(tmp_path, db):
    root = tmp_path.resolve() / "r"
    copies(root, "a/x.mp4", "b/y.mp4")
    copies(root, "a/1.mp4", "b/2.mp4", seed="other")
    confirm(db, root)
    for limit in (0, 1, 5):
        data = duplicates.summary(db, limit=limit)
        assert (len(data["groups"]), data["groups_total"], data["excess_bytes"]) == (min(limit, 2), 2, 2000)


def test_two_copies_beside_each_other_are_not_a_set_of_their_own(tmp_path, db):
    root = tmp_path.resolve() / "r"
    copies(root, "a/x.JPG", "a/x.jpeg")
    confirm(db, root)
    assert left_out(db) == (1, 0, {"companions": 1})


def test_kept_dismissed_and_uncompared_copies(tmp_path, db):
    root = tmp_path.resolve() / "r"
    copies(root, "a/x.mp4", "b/y.mp4")
    scan(db, root)
    quiet(db).fingerprint()
    assert left_out(db) == (0, 0, {"not compared": 1})
    quiet(db).verify()
    assert left_out(db) == (1, 1, {})
    group = only(db)
    for member in group["members"]:
        duplicates.decide(db, group["content_id"], "keep", member["location_id"])
    assert left_out(db) == (1, 0, {"kept": 1})
    duplicates.decide(db, group["content_id"], "dismiss")
    assert left_out(db) == (0, 0, {})


def test_multipart_recordings_are_never_counted(tmp_path, db):
    root = tmp_path.resolve() / "r"
    copies(root, "a/VID_20260101_080000_00_001.insv", "b/VID_20260101_080000_00_001.insv", "c/GX010042.MP4")
    confirm(db, root)
    assert only(db)["excess_bytes"] == 0


@pytest.mark.parametrize("a, b, same", [
    ("IMG_0001.CR3", "img_0001.jpg", True), ("IMG_0001.HEIC", "IMG_0001.MOV", True),
    ("IMG_0001.HEIC", "IMG_E0001.HEIC", True), ("C0001.MP4", "C0001M01.XML", True),
    ("C0001.MP4", "C0002.MP4", False), ("clip.mov", "clip_proxy.mov", True),
    ("VID_20260101_080000_00_001.insv", "VID_20260101_080000_10_001.insv", True),
    ("VID_20260101_080000_00_001.insv", "LRV_20260101_080000_01_001.lrv", True),
    ("GX010042.MP4", "GX020042.MP4", True), ("GX010042.MP4", "GX010043.MP4", False),
    ("ride.mp4", "ride copy.mp4", False),
])
def test_group_keys(a, b, same):
    assert (group_key(a) == group_key(b)) is same


def test_incomplete_folder_and_unavailable_copies_are_not_counted(tmp_path, db):
    root, away = tmp_path.resolve() / "r", tmp_path.resolve() / "drive"
    copies(root, "x.mp4")
    copies(away, "y.mp4")
    confirm(db, root, away)
    assert only(db)["excess_bytes"] == 1000
    db.execute("UPDATE directories SET state='partial' WHERE path=?", (paths.key(str(away)),))
    assert only(db)["excess_bytes"] == 0
    db.execute("UPDATE directories SET state='complete'")
    os.rename(away, tmp_path / "unplugged")
    group = only(db)
    assert (group["status"], group["excess_bytes"]) == ("single-available-copy", 0)
    assert by_name(group)["y.mp4"]["availability"] == "unavailable"


# Later folders, global matching and reuse

def test_renamed_copy_in_a_later_folder_reuses_everything(tmp_path, state):
    a, b = tmp_path.resolve() / "A", tmp_path.resolve() / "B"
    copies(a, "original.mp4", size=3000)
    copies(a, "other.mp4", seed="other", size=2000)
    before = snapshot(a)
    counter = CountingStage()
    db = open_catalogue(state, create=True)
    scan(db, a)
    quiet(db).fingerprint(every_file=True)
    Analyzer(db, [counter.stage()]).run()
    assert counter.calls == ["tag", "tag"]
    db.close()

    # New session. Only B is selected.
    b.mkdir()
    shutil.copy2(a / "original.mp4", b / "renamed.mp4")
    copies(b, "decoy.mp4", seed="not the same", size=3000)
    os.utime(b / "decoy.mp4", ns=(fixture.FIXED_TIME_NS,) * 2)
    db = open_catalogue(state)
    scan(db, b)
    opened = []

    class Watch(LocalFiles):
        def open(self, path):
            opened.append(path)
            return super().open(path)

    quiet(db, Watch()).fingerprint([str(b)], every_file=True)
    assert Analyzer(db, [counter.stage()], Watch()).run([str(b)])["tag"] == {
        "ran": 1, "reused": 1, "failed": 0, "busy": 0, "blocked": 0, "unavailable": 0}
    assert counter.calls == ["tag"] * 3  # The third call is for the decoy, not for the copy.
    assert all(p.startswith(str(b)) for p in opened)

    group = only(db, [str(b)])
    assert set(by_name(group)) == {"original.mp4", "renamed.mp4"}
    assert (group["status"], group["excess_bytes"]) == ("historical", 0)
    quiet(db).verify([str(b)])
    group = only(db)
    assert (group["status"], group["excess_bytes"]) == ("confirmed", 3000)
    assert db.execute("SELECT count(DISTINCT location_id) FROM locations WHERE content_id=?",
                      (group["content_id"],)).fetchone()[0] == 2
    assert snapshot(a) == before
    db.close()


def test_match_to_a_disconnected_original_stays_provisional(tmp_path, db):
    a, b = tmp_path.resolve() / "A", tmp_path.resolve() / "B"
    copies(a, "original.mp4")
    scan(db, a)
    quiet(db).fingerprint(every_file=True)
    os.rename(a, tmp_path / "gone")
    copies(b, "copy.mp4")
    scan(db, b)
    quiet(db).fingerprint([str(b)])
    assert quiet(db).verify([str(b)])["compared"] == 0
    group = only(db)
    assert (group["status"], group["excess_bytes"]) == ("single-available-copy", 0)


def test_move_is_not_a_copy_and_unread_originals_are_reported(tmp_path, db):
    root = tmp_path.resolve() / "r"
    copies(root, "a/x.mp4")
    scan(db, root)
    copies(tmp_path.resolve() / "later", "y.mp4")
    later = str(tmp_path.resolve() / "later")
    scan(db, later)
    quiet(db).fingerprint([later])
    assert list(duplicates.groups(db)) == []
    assert duplicates.unresolved(db, [later])["unread_elsewhere"] == 1
    quiet(db).fingerprint()
    os.rename(root / "a/x.mp4", root / "a/moved.mp4")
    scan(db, root)
    quiet(db).fingerprint()
    found = by_name(only(db))
    assert found["x.mp4"]["availability"] == "missing" and found["moved.mp4"]["availability"] == "available"


def test_only_affected_stages_rerun(media, db):
    root, _ = media
    scan(db, root)
    quiet(db).fingerprint(every_file=True)
    counter = CountingStage()
    words, tags = counter.stage("words", model="a"), counter.stage("tags", model="a")
    search = counter.stage("search", needs=("tags",))
    Analyzer(db, [search, tags, words]).run()
    first = len(counter.calls)
    counter.calls.clear()
    Analyzer(db, [search, tags, words]).run()
    assert counter.calls == []
    tags_b = counter.stage("tags", model="b")
    Analyzer(db, [search, tags_b, words]).run()
    assert set(counter.calls) == {"tags", "search"} and len(counter.calls) == first * 2 // 3
    counter.calls.clear()
    Analyzer(db, [search, tags, words]).run()  # Earlier results were kept.
    assert counter.calls == []


def test_context_dependent_stage_is_not_shared_between_copies(tmp_path, db):
    root = tmp_path.resolve() / "r"
    copies(root, "2025/x.mp4", "2026/x.mp4", "2026/y.mp4")
    scan(db, root)
    quiet(db).fingerprint()
    calls = []
    stage = Stage("year", "1", lambda job: calls.append(job.context) or {"year": job.context}, frozenset({"video"}),
                  context=lambda _, row: Path(paths.text(row["path"])).parent.name)
    assert Analyzer(db, [stage]).run()["year"]["ran"] == 2
    assert sorted(calls) == ["2025", "2026"]


def test_concurrent_workers_run_each_job_once(media, state, db):
    root, _ = media
    scan(db, root)
    quiet(db).fingerprint(every_file=True)
    counter, barrier, errors = CountingStage(), threading.Barrier(4), []

    def work():
        own = open_catalogue(state)
        try:
            barrier.wait()
            Analyzer(own, [counter.stage()]).run()
        except Exception as error:  # Reported in the main thread below.
            errors.append(error)
        finally:
            own.close()

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    contents = db.execute(
        "SELECT count(DISTINCT content_id) FROM locations WHERE kind IN ('video','photo')").fetchone()[0]
    assert len(counter.calls) == contents
    assert db.execute("SELECT count(*) FROM stage_results WHERE state='done'").fetchone()[0] == contents


def test_failures_are_bounded_and_a_lost_lease_cannot_publish(tmp_path, state, db):
    root = tmp_path.resolve() / "r"
    copies(root, "x.mp4")
    scan(db, root)
    quiet(db).fingerprint(every_file=True)
    calls = []

    def broken(job):
        calls.append(1)
        raise ValueError("bad data")

    stage = Stage("bad", "1", broken, frozenset({"video"}))
    for _ in range(5):
        assert Analyzer(db, [stage]).run()["bad"]["failed"] == 1
    assert len(calls) == 3
    Analyzer(db, [stage]).run(retry_failed=True)
    assert len(calls) == 4

    other = open_catalogue(state)

    def overtaken(job):
        if not calls[4:]:
            calls.append(1)
            other.execute("UPDATE stage_results SET lease_until=0 WHERE stage='slow'")
            assert Analyzer(other, [slow]).run()["slow"]["ran"] == 1
            return {"by": "first"}
        return {"by": "second"}

    slow = Stage("slow", "1", overtaken, frozenset({"video"}))
    assert Analyzer(db, [slow]).run()["slow"]["busy"] == 1
    assert json.loads(db.execute("SELECT output FROM stage_results WHERE stage='slow'").fetchone()[0]) == {"by": "second"}
    other.close()


# Command line and upgrades

def test_a_drive_that_stops_answering_is_not_a_damaged_file(media, db):
    scan(db, media[0])
    ContentReader(db).identify_unread()

    class Drive(LocalFiles):
        away = False

        def lstat(self, path):
            if self.away:
                raise OSError(53, "The network path was not found")
            return super().lstat(path)

    drive = Drive()

    def read(job):
        drive.away = True
        raise StageError("Input/output error")
    counts = Analyzer(db, [Stage("look", "1", read, frozenset({"video"}))], files=drive).run()["look"]
    assert counts["failed"] == 0 and counts["unavailable"] > 0
    assert db.execute("SELECT count(*) FROM stage_results").fetchone()[0] == 0  # It is simply tried again next time.


def test_command_line_report(media, state, capsys):
    root, _ = media
    before = snapshot(root)
    run = lambda *a: main(["--state", str(state), *a])  # noqa: E731
    assert run("scan", str(root)) == 0
    assert run("verify") == 0
    assert run("analyze") == 3  # The generated files are not real media.
    capsys.readouterr()
    assert run("analyze", "--json") == 3
    assert json.loads(capsys.readouterr().out)["container"]["ran"] == 0
    assert run("duplicates", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["groups_total"], data["excess_bytes"], data["unresolved"]["count"]) == (1, 100_000, 0)
    assert run("duplicates") == 0
    assert "suggested keeper" in capsys.readouterr().out
    assert run("folders", "--json") == 0
    assert json.loads(capsys.readouterr().out)["children"][0]["analysis"]["container"]["outstanding"] == 0
    assert run("duplicates", str(root.parent / "elsewhere")) == 1
    assert snapshot(root) == before


def test_catalogue_from_the_previous_schema_is_upgraded(media, state, monkeypatch):
    root, manifest = media
    monkeypatch.setattr(store, "MIGRATIONS", store.MIGRATIONS[:2])
    old = open_catalogue(state, create=True)
    old.execute("INSERT INTO directories(path, state) VALUES(?, 'complete')", (paths.key(str(root / "imports/old")),))
    info = (root / "imports/old/notes.bin").stat()
    old.execute(
        "INSERT INTO locations(dir_id,path,kind,ext,size,mtime_ns,ctime_ns,dev,ino,nlink,first_seen_at,last_seen_at,"
        "last_enum) VALUES(1,?,'unknown','bin',77,?,?,'1','1',1,5,5,0)",
        (paths.key(str(root / "imports/old/notes.bin")), info.st_mtime_ns, info.st_ctime_ns))
    old.close()
    monkeypatch.undo()
    db = open_catalogue(state)
    scan(db, root)
    row = db.execute("SELECT * FROM locations WHERE first_seen_at=5").fetchone()
    assert row["group_key"] == "notes"
    assert db.execute("SELECT count(*) FROM locations").fetchone()[0] == manifest["files"]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO comparisons VALUES(2,1,0)")
    db.close()


# Main folders

def listed(db):
    rows = list(csv.reader(io.StringIO(duplicates.extra_copies(db))))
    assert rows[0] == ["Extra copy", "Identical copy to keep", "Bytes"]
    return {tuple(Path(p).relative_to(paths.text(db.execute("SELECT path FROM roots").fetchone()[0])).as_posix() for p in r[:2])
            for r in rows[1:]}


def folder_id(db, path):
    return db.execute("SELECT dir_id FROM directories WHERE path=?", (paths.key(str(path)),)).fetchone()[0]


def test_one_choice_settles_all_groups_of_a_folder(tmp_path, db):
    root = tmp_path.resolve() / "r"
    for number in range(3):
        copies(root, f"iPhone/{number}.MOV", f"Rides/Rain/r{number}.MOV", seed=f"m{number}")
    copies(root, "iPhone/9.MOV", "Dump/a/9.MOV", "Rides/9.MOV", seed="three")
    copies(root, "Dump/a/x.MOV", "Dump/b/x.MOV", seed="inside")
    copies(root, "Dump/a/y.MOV", "Dump/a/y copy.MOV", seed="beside")
    confirm(db, root)
    data = duplicates.summary(db)
    pairs = {tuple(f["name"] for f in p["folders"]): p["files"] for p in data["shared_folders"]}
    dump = [os.path.join("Dump", n) for n in "ab"]
    assert pairs == {("Rides", "iPhone"): 4, ("Dump", "iPhone"): 1, ("Dump", "Rides"): 1, tuple(dump): 1}
    assert data["decided_copies"] == 0 and listed(db) == set()
    excess = data["excess_bytes"]

    duplicates.add_main(db, folder_id(db, root / "Rides"))
    data = duplicates.summary(db)
    rides = {(f"iPhone/{n}.MOV", f"Rides/Rain/r{n}.MOV") for n in range(3)} | {
        ("iPhone/9.MOV", "Rides/9.MOV"), ("Dump/a/9.MOV", "Rides/9.MOV")}
    assert listed(db) == rides
    assert (data["excess_bytes"], data["decided_copies"], data["decided_bytes"]) == (excess, 5, 5000)
    assert {g["suggested_keeper"]["reason"] for g in data["groups"] if "Rides" in str(g["members"])} == {"in a main folder"}

    duplicates.add_main(db, folder_id(db, root / "iPhone"))  # The first main folder still wins.
    duplicates.add_main(db, folder_id(db, root / "Dump/b"))
    assert listed(db) == rides | {("Dump/a/x.MOV", "Dump/b/x.MOV")}
    [first, *_] = duplicates.main_folders(db)
    duplicates.remove_main(db, first["id"])
    assert ("Rides/9.MOV", "iPhone/9.MOV") in listed(db)
    with pytest.raises(LookupError):
        duplicates.remove_main(db, first["id"])
    with pytest.raises(LookupError):
        duplicates.add_main(db, 10**9)


def test_the_list_never_holds_the_last_copy_or_a_copy_with_companions(tmp_path, db, state):
    root = tmp_path.resolve() / "r"
    names = [f"{folder}/{n}.MOV" for folder in ("a", "b", "c") for n in range(4)]
    for name in names:
        copies(root, name, seed=name[2:])
    copies(root, "b/1.xmp", seed="edits", size=5)
    confirm(db, root)
    duplicates.add_main(db, folder_id(db, root / "b"))
    for group in list(duplicates.groups(db)):
        if "2.MOV" in group["members"][0]["path"]:  # Kept by hand, against the main folder.
            duplicates.decide(db, group["content_id"], "keep", group["members"][0]["location_id"])
        if "3.MOV" in group["members"][0]["path"]:
            duplicates.decide(db, group["content_id"], "dismiss")
    rows = listed(db)
    assert {r for r in rows if "0" in r[0]} == {("a/0.MOV", "b/0.MOV"), ("c/0.MOV", "b/0.MOV")}
    assert {r for r in rows if "1" in r[0]} == {("a/1.MOV", "b/1.MOV")}  # The kept copy has companions, so one more stays.
    assert {r for r in rows if "2" in r[0]} == {("b/2.MOV", "a/2.MOV"), ("c/2.MOV", "a/2.MOV")}
    assert not any("3" in r[0] for r in rows)
    assert not {r[0] for r in rows} & {r[1] for r in rows}
    for group in duplicates.groups(db):
        assert len(group["extras"]) == group["excess_copies"]
    main(["--state", str(state), "protect", str(root / "c")])
    assert not any(r[0].startswith("c/") for r in listed(db))


def test_folders_from_two_places_are_named_in_full(tmp_path, db):
    one, two = tmp_path.resolve() / "one", tmp_path.resolve() / "two"
    copies(one, "a/x.mp4")
    copies(two, "b/x.mp4")
    confirm(db, one, two)
    [pair] = duplicates.summary(db)["shared_folders"]
    assert [f["name"] for f in pair["folders"]] == [str(one), str(two)]
