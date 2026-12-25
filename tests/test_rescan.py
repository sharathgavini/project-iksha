import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import scan, snapshot
from iksha import fixture, paths, report
from iksha.cli import main
from iksha.db import open_catalogue
from iksha.enumerate import LocalFiles
from iksha.scanner import ScanBusy, Scanner, Scope


def durable(db):
    """Catalogue content without row numbers and clock times."""
    queries = (
        "SELECT path, kind, size, mtime_ns, ctime_ns, ino, state FROM locations ORDER BY path",
        "SELECT path, state FROM directories ORDER BY path",
        "SELECT path, change, old_size, new_size FROM scan_changes ORDER BY scan_id, path",
        "SELECT path, code, severity FROM scan_issues ORDER BY scan_id, path",
        "SELECT path, state FROM scan_dirs ORDER BY scan_id, path",
        "SELECT path, role, status FROM scan_scopes ORDER BY scan_id, path",
        "SELECT status FROM scans",
        "SELECT path, online FROM roots ORDER BY path",
    )
    return [[tuple(row) for row in db.execute(query)] for query in queries]


def states(db):
    return {Path(paths.text(r["path"])).name: r["state"] for r in db.execute("SELECT path, state FROM locations")}


def changed(db, scan_id):
    return {Path(paths.text(r["path"])).name: r["change"]
            for r in db.execute("SELECT * FROM scan_changes WHERE scan_id=?", (scan_id,))}


def rows_below(db, folder):
    span = paths.prefix_range(str(folder))
    return [tuple(r) for table in ("locations", "directories")
            for r in db.execute(f"SELECT * FROM {table} WHERE path>=? AND path<? ORDER BY path", span)]


@pytest.mark.skipif(os.name != "posix", reason="SIGKILL")
@pytest.mark.parametrize("entries", [0, 1, 4, 9, 14, 20, 25])
def test_killed_scan_resumes_to_the_clean_result(media, tmp_path, entries):
    root, _ = media
    before = snapshot(root)
    helper = Path(__file__).with_name("killed_scan.py")
    done = subprocess.run([sys.executable, str(helper), str(tmp_path / "killed"), str(root), str(entries)])
    assert done.returncode == -signal.SIGKILL
    killed = open_catalogue(tmp_path / "killed")
    assert killed.execute("SELECT status FROM scans").fetchone()[0] == "running"
    # No waiting for the lease: the dead process is recognised.
    assert Scanner(killed).run(1) == "complete"
    clean = open_catalogue(tmp_path / "clean", create=True)
    scan(clean, root)
    assert durable(killed) == durable(clean)
    assert snapshot(root) == before


def test_file_deleted_between_crash_and_resume_is_not_kept(media, db, monkeypatch):
    root, manifest = media
    monkeypatch.setattr("iksha.scanner.BATCH", 1)

    class Crash(LocalFiles):
        def entries(self, path):
            for number, entry in enumerate(super().entries(path)):
                if path.endswith("old") and number == 2:
                    raise RuntimeError("power cut")
                yield entry

    scanner = Scanner(db, Crash())
    scan_id = scanner.start([Scope(str(root))])
    with pytest.raises(RuntimeError):
        scanner.run(scan_id)
    seen = {name for name in states(db) if (root / "imports/old" / name).exists()}
    assert seen
    victim = seen.pop()
    (root / "imports/old" / victim).unlink()
    db.execute("UPDATE scans SET heartbeat=0")
    assert Scanner(db).run(scan_id) == "complete"
    assert report.inventory(db)["files"] == manifest["files"] - 1
    assert victim not in changed(db, scan_id)


def test_changes_are_reconciled(media, db):
    root, _ = media
    scan(db, root)
    old = root / "imports/old"
    os.rename(old / "renamed-ride.mp4", old / "again.mp4")
    fixture.write(old / "notes.bin", "longer", 99)
    (old / "empty.mov").unlink()
    fixture.write(root / "card-02/new.jpg", "new", 10)
    shutil.rmtree(root / "card-01/insta")
    scan_id, status = scan(db, root)
    assert status == "complete"
    assert changed(db, scan_id) == {
        "renamed-ride.mp4": "missing", "again.mp4": "added", "notes.bin": "modified", "empty.mov": "missing",
        "new.jpg": "added", "VID_20260101_080000_00_001.insv": "missing",
        "VID_20260101_080000_10_001.insv": "missing",
    }
    assert changed(db, scan(db, root)[0]) == {}
    fixture.write(old / "empty.mov", "empty", 0)
    assert changed(db, scan(db, root)[0]) == {"empty.mov": "reappeared"}


@pytest.mark.skipif(os.name != "posix", reason="POSIX change time")
def test_same_size_and_restored_mtime_is_noticed(media, db):
    root, _ = media
    scan(db, root)
    fixture.write(root / "imports/old/notes.bin", "other", 77)
    assert changed(db, scan(db, root)[0]) == {"notes.bin": "metadata"}


class Unplugged(LocalFiles):
    """Storage that fails for every path once a chosen folder is reached."""

    def __init__(self, root, at, error=OSError(5, "Input/output error")):
        self.root, self.at, self.error, self.down = str(root), at, error, False

    def check(self, path):
        if self.down and paths.contains(self.root, path):
            raise self.error

    def lstat(self, path):
        self.check(path)
        return super().lstat(path)

    def entries(self, path):
        for number, entry in enumerate(super().entries(path)):
            if path.endswith(self.at) and number == 1:
                self.down = True
            self.check(path)
            yield entry


@pytest.mark.parametrize("error", [OSError(5, "I/O error"), FileNotFoundError(2, "No such file")])
def test_disconnect_loses_nothing_and_resumes(media, db, error):
    root, manifest = media
    scan(db, root)
    fixture.write(root / "imports/old/later.mp4", "later", 5)
    scan_id, status = scan(db, root, files=Unplugged(root, "imports", error))
    assert status == "partial"
    assert set(states(db).values()) == {"present"}
    assert report.inventory(db)["files"] == manifest["files"]
    assert report.folders(db)["children"][0]["state"] == "offline"
    assert Scanner(db).run(scan_id) == "complete"
    assert report.inventory(db)["files"] == manifest["files"] + 1
    assert report.folders(db)["children"][0]["state"] == "complete"


def test_disconnect_of_one_folder_does_not_stop_the_other(media, tmp_path, db):
    root, manifest = media
    other = tmp_path.resolve() / "zz"
    fixture.write(other / "one.jpg", "one", 1)
    scan_id, status = scan(db, root, other, files=Unplugged(root, "card-01"))
    assert status == "partial"
    assert [s["status"] for s in report.scan(db, scan_id)["scopes"]] == ["offline", "complete"]
    assert states(db)["one.jpg"] == "present"


def test_real_folder_disappearing_and_empty_mount_point(media, db):
    root, manifest = media
    scan(db, root)
    away = root.with_name("away")
    os.rename(root, away)
    scan_id, status = scan(db, root)
    assert status == "partial" and set(states(db).values()) == {"present"}
    root.mkdir()  # What an unmounted share looks like.
    assert scan(db, root)[1] == "partial"
    assert set(states(db).values()) == {"present"}
    assert scan(db, root, accept_empty=True)[1] == "complete"
    assert set(states(db).values()) == {"missing"}
    root.rmdir()
    os.rename(away, root)
    assert scan(db, root)[1] == "complete"
    assert report.inventory(db)["files"] == manifest["files"]


def test_partial_listing_never_marks_siblings_missing(media, db):
    root, _ = media
    scan(db, root)

    class Truncated(LocalFiles):
        def entries(self, path):
            listing = super().entries(path)
            if not path.endswith("old"):
                yield from listing
                return
            yield next(listing)
            raise OSError(5, "Input/output error")

    naps = []
    scanner = Scanner(db, Truncated(), sleep=naps.append)
    assert scanner.run(scanner.start([Scope(str(root))])) == "partial"
    assert len(naps) == 2  # Bounded retries with growing pauses.
    assert naps[1] > naps[0]
    assert set(states(db).values()) == {"present"}

    class Short(LocalFiles):  # A listing that ends early without reporting an error.
        def entries(self, path):
            yield from list(super().entries(path))[:1]

    assert scan(db, root, files=Short())[1] == "complete"
    assert set(states(db).values()) == {"present"}


def test_excluded_and_unreadable_items_keep_their_last_state(media, db):
    root, _ = media
    scan(db, root)
    (root / "imports/old/notes.bin").unlink()
    shutil.rmtree(root / "card-01/insta")
    scan(db, root, excludes=("*.bin", "insta"))
    assert set(states(db).values()) == {"present"}


def test_target_only_change_leaves_unrelated_inventory_alone(media, tmp_path, db):
    root, _ = media
    target, unrelated = tmp_path.resolve() / "target", tmp_path.resolve() / "unrelated"
    fixture.write(target / "a.jpg", "a", 10)
    fixture.write(unrelated / "keep.jpg", "k", 10)
    first, _ = scan(db, root, Scope(str(target), "target"), unrelated)
    before = rows_below(db, unrelated)
    fixture.write(target / "sub/added.jpg", "b", 20)
    (unrelated / "keep.jpg").unlink()  # Not selected below, so this must go unnoticed.
    scan_id, status = scan(db, root, Scope(str(target), "target"))
    assert status == "complete"
    assert changed(db, scan_id) == {"added.jpg": "added"}
    assert rows_below(db, unrelated) == before
    shown = {Path(s["path"]).name: s for s in report.changes(db, scan_id)["scopes"]}
    assert shown["target"]["counts"] == {"added": 1} and shown["target"]["compared_with_scan"] == first
    assert shown["media"]["counts"] == {}
    totals = {Path(s["path"]).name: s["files"] for s in report.scan(db, scan_id)["scopes"]}
    assert totals["target"] == 2


def test_changes_are_net_since_the_previous_comparable_scan(media, db):
    root, _ = media
    first, _ = scan(db, root)
    fixture.write(root / "imports/old/late.jpg", "x", 5)
    fixture.write(root / "imports/old/brief.jpg", "x", 5)
    scan(db, root / "imports")
    (root / "imports/old/brief.jpg").unlink()
    last, _ = scan(db, root)
    result = report.changes(db, last)["scopes"][0]
    assert result["compared_with_scan"] == first
    assert result["counts"] == {"added": 1}


class Counting(LocalFiles):
    def __init__(self):
        self.listed = []

    def entries(self, path):
        self.listed.append(path)
        return super().entries(path)


@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_roots_are_read_once_with_separate_totals(media, db, reverse):
    root, manifest = media
    files = Counting()
    chosen = [Scope(str(root)), Scope(str(root / "imports"), "target"), Scope(str(root), "target"),
              Scope(str(root / "imports/old"), recursive=False)]
    scan_id, status = scan(db, *(chosen[::-1] if reverse else chosen), files=files)
    assert status == "complete"
    assert len(files.listed) == len(set(files.listed)) == len(list(os.walk(root)))
    totals = {(s["role"], Path(s["path"]).name): s["files"] for s in report.scan(db, scan_id)["scopes"]}
    assert totals == {("source", "media"): 15, ("target", "media"): 15, ("target", "imports"): 7,
                      ("source", "old"): 4}
    assert report.inventory(db)["files"] == manifest["files"]


def test_selected_folder_inside_an_excluded_one_is_still_read(media, db):
    root, manifest = media
    fixture.write(root / ".snapshot/daily/kept.jpg", "k", 3)
    scan(db, root)
    assert "kept.jpg" not in states(db)
    scan(db, root, root / ".snapshot/daily")
    assert states(db)["kept.jpg"] == "present"
    shutil.rmtree(root / ".snapshot")
    scan(db, root)
    assert states(db)["kept.jpg"] == "present"  # Still excluded from this scope, so not judged.


def test_unreachable_target_is_reported_as_incomplete(media, state, tmp_path, capsys):
    root, _ = media
    code = main(["--state", str(state), "scan", str(root), "--target", str(tmp_path / "nas")])
    out = capsys.readouterr().out
    assert code == 3
    assert "(offline, 0 files)" in out and "(complete, 15 files)" in out


def test_folder_map_after_restart(media, state, capsys):
    root, _ = media
    db = open_catalogue(state, create=True)
    scan(db, root)

    class Bad(LocalFiles):
        def entries(self, path):
            if path.endswith("CLIP"):
                raise PermissionError(13, "Permission denied")
            return super().entries(path)

    before = rows_below(db, root / "imports")
    scan(db, root / "card-01", files=Bad())
    assert rows_below(db, root / "imports") == before
    db.close()
    db = open_catalogue(state)
    view = report.folders(db, str(root))
    found = {Path(c["path"]).name: c for c in view["children"]}
    assert found["card-01"]["state"] == "partial" and found["card-01"]["complete_as_of"] is None
    assert found["card-01"]["files"] == 8
    assert found["imports"]["state"] == "complete" and found["imports"]["complete_as_of"]
    scan(db, Scope(str(root), recursive=False))
    fixture.write(root / "card-03/x.jpg", "x", 1)
    scan(db, Scope(str(root), recursive=False))
    children = {Path(c["path"]).name: c["state"] for c in report.folders(db, str(root))["children"]}
    assert children["card-03"] == "unscanned"
    db.close()
    assert main(["--state", str(state), "folders"]) == 0
    assert main(["--state", str(state), "scans"]) == 0
    assert main(["--state", str(state), "changes"]) == 0


def test_pause_resume_cancel_and_live_ownership(media, state, db):
    root, _ = media
    control = open_catalogue(state)

    class Hook(LocalFiles):
        action = "pause"

        def entries(self, path):
            if path.endswith("imports"):
                with pytest.raises(ScanBusy):
                    Scanner(control).run(scan_id)
                Scanner(control).request(scan_id, self.action)
            return super().entries(path)

    scanner = Scanner(db, Hook())
    scan_id = scanner.start([Scope(str(root))])
    assert scanner.run(scan_id) == "paused"
    assert report.folders(db)["children"][0]["state"] == "paused"
    assert Scanner(db).run(scan_id) == "complete"
    Hook.action = "cancel"
    scan_id = scanner.start([Scope(str(root))])
    assert scanner.run(scan_id) == "cancelled"
    with pytest.raises(ScanBusy):
        Scanner(db).run(scan_id)
    assert set(states(db).values()) == {"present"}
    control.close()


def test_worker_that_lost_its_lease_stops_writing(media, state, db):
    root, _ = media
    other = open_catalogue(state)

    class Stalled(LocalFiles):
        def entries(self, path):
            if path.endswith("imports"):
                other.execute("UPDATE scans SET heartbeat=0")
                assert Scanner(other).run(scan_id) == "complete"
            return super().entries(path)

    scanner = Scanner(db, Stalled())
    scan_id = scanner.start([Scope(str(root))])
    with pytest.raises(ScanBusy, match="taken over"):
        scanner.run(scan_id)
    assert db.execute("SELECT status FROM scans").fetchone()[0] == "complete"
    other.close()


def test_concurrent_scans_of_the_same_folder(media, state, db, monkeypatch):
    root, manifest = media
    monkeypatch.setattr("iksha.scanner.BATCH", 1)
    other = open_catalogue(state)

    class Interleaved(LocalFiles):
        def entries(self, path):
            for number, entry in enumerate(super().entries(path)):
                yield entry
                if path.endswith("old") and number == 1:
                    fixture.write(root / "imports/old/during.jpg", "d", 4)
                    assert scan(other, root)[1] == "complete"

    assert scan(db, root, files=Interleaved())[1] == "complete"
    assert set(states(db).values()) == {"present"}
    assert report.inventory(db)["files"] == manifest["files"] + 1
    other.close()


def test_previously_selected_inner_folder_is_reconciled_by_the_outer_scan(media, db):
    root, _ = media
    scan(db, root / "imports/old")
    shutil.rmtree(root / "imports")
    scan(db, root)
    assert "present" not in {s for n, s in states(db).items() if n in ("notes.bin", "renamed-ride.mp4")}
