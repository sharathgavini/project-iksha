import json
import os
import sqlite3
import subprocess
import sys

import pytest

from conftest import scan, snapshot
from iksha import db as store
from iksha import fixture, paths, report
from iksha.cli import main
from iksha.enumerate import LocalFiles

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX file types")


def issues(db):
    return {
        (os.path.basename(paths.text(r["path"])), r["code"]) for r in db.execute("SELECT * FROM scan_issues")
    }


def test_manifest_matches_an_independent_walk(media):
    root, manifest = media
    sizes = {
        os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/"): os.path.getsize(os.path.join(d, f))
        for d, _, names in os.walk(root) for f in names
    }
    assert sizes == manifest["sizes"]
    assert (len(sizes), sum(sizes.values())) == (manifest["files"], manifest["bytes"])
    for group in manifest["duplicates"]:
        assert len({(root / name).read_bytes() for name in group}) == 1
    assert manifest["duplicates"] and manifest["sidecars"]


def test_scan_persists_after_reopen_and_source_is_unchanged(media, state, capsys):
    root, manifest = media
    before = snapshot(root)
    assert main(["--state", str(state), "scan", str(root), "--json"]) == 0
    first = json.loads(capsys.readouterr().out)
    # A new process proves that nothing depends on memory.
    again = subprocess.run(
        [sys.executable, "-m", "iksha", "--state", str(state), "summary", "--json"],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(again.stdout) == first
    assert first["inventory"]["files"] == manifest["files"]
    assert first["inventory"]["logical_bytes"] == manifest["bytes"]
    assert {k: v["files"] for k, v in first["inventory"]["kinds"].items()} == manifest["kinds"]
    assert snapshot(root) == before


@posix
def test_links_and_special_files_are_recorded_and_never_followed(media, tmp_path, db):
    root, manifest = media
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.jpg").write_bytes(b"x")
    os.symlink(outside, root / "escape")
    os.symlink(root, root / "loop")
    os.symlink(outside / "secret.jpg", root / "link.jpg")
    os.mkfifo(root / "pipe.mp4")
    assert scan(db, root)[1] == "complete"
    assert report.inventory(db)["files"] == manifest["files"]
    assert {("escape", "link"), ("loop", "link"), ("link.jpg", "link"), ("pipe.mp4", "special-file")} <= issues(db)


@posix
def test_folder_swapped_for_a_link_does_not_escape(media, tmp_path, db):
    root, _ = media
    outside = tmp_path / "outside"
    fixture.write(outside / "old" / "secret.jpg", "s", 5)

    class Swap(LocalFiles):
        def entries(self, path):
            if path.endswith("old"):  # Replace the parent after it was queued.
                os.rename(root / "imports", root / "moved")
                os.symlink(outside, root / "imports")
            return super().entries(path)

    assert scan(db, root, files=Swap())[1] == "partial"
    assert ("old", "changed-to-link") in issues(db)
    assert not db.execute("SELECT 1 FROM locations WHERE CAST(path AS TEXT) LIKE '%secret%'").fetchone()


class Denied(LocalFiles):
    def entries(self, path):
        if path.endswith("insta"):
            raise PermissionError(13, "Permission denied", path)
        return super().entries(path)


def test_unreadable_folder_is_reported_and_the_rest_is_kept(media, db):
    root, manifest = media
    scan_id, status = scan(db, root, files=Denied())
    assert status == "partial"
    assert ("insta", "permission-denied") in issues(db)
    assert report.inventory(db)["files"] == manifest["files"] - 2


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_real_permission_error(media, db):
    root, manifest = media
    (root / "card-01/insta").chmod(0)
    try:
        assert scan(db, root)[1] == "partial"
    finally:
        (root / "card-01/insta").chmod(0o755)
    assert report.inventory(db)["files"] == manifest["files"] - 2


def test_exclusions_hidden_files_and_no_recursion(media, db):
    root, manifest = media
    fixture.write(root / "@eaDir/thumb.jpg", "t", 9)
    scan(db, root, excludes=("*.insv", "imports/old"))
    assert report.inventory(db)["files"] == manifest["files"] - 2 - 4
    assert {("@eaDir", "excluded"), ("old", "excluded")} <= issues(db)
    assert db.execute("SELECT count(*) FROM locations WHERE kind='audio'").fetchone()[0] == 1


@posix
def test_undecodable_name_is_kept(tmp_path, db, capsys):
    root = tmp_path.resolve() / "odd"
    root.mkdir()
    raw = os.fsencode(root) + b"/bad\xff\n.j\xfe"
    try:
        with open(raw, "wb") as out:
            out.write(b"1")
    except OSError:
        pytest.skip("file system requires Unicode names")
    scan(db, root)
    stored = db.execute("SELECT path FROM locations").fetchone()[0]
    assert stored == raw
    assert paths.show(stored).isprintable()


@pytest.mark.parametrize("where", ["media/state", "media", "."])
def test_state_overlapping_source_is_refused_before_writing(media, tmp_path, where, capsys):
    root, _ = media
    before = snapshot(tmp_path)
    assert main(["--state", str(tmp_path / where), "scan", str(root)]) == 1
    assert "overlaps" in capsys.readouterr().err
    assert snapshot(tmp_path) == before


@posix
def test_state_reached_through_a_link_is_refused(media, tmp_path):
    root, _ = media
    os.symlink(root / "imports", tmp_path / "alias")
    before = snapshot(root)
    assert main(["--state", str(tmp_path / "alias" / "state"), "scan", str(root)]) == 1
    assert snapshot(root) == before


def test_missing_folder_and_missing_catalogue_fail_cleanly(tmp_path, state):
    assert main(["--state", str(state), "scan", str(tmp_path / "nope")]) == 1
    assert main(["--state", str(state), "summary"]) == 1
    assert not state.exists()


def test_failed_migration_rolls_back_and_newer_schema_is_refused(state, monkeypatch):
    store.open_catalogue(state, create=True).close()
    current = len(store.MIGRATIONS)
    monkeypatch.setattr(store, "MIGRATIONS", [*store.MIGRATIONS, ("CREATE TABLE extra(x)", "BROKEN")])
    with pytest.raises(store.CatalogueError):
        store.open_catalogue(state)
    raw = sqlite3.connect(state / store.FILE_NAME)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == current
    assert not raw.execute("SELECT 1 FROM sqlite_master WHERE name='extra'").fetchone()
    raw.execute("PRAGMA user_version = 999")
    raw.close()
    with pytest.raises(store.CatalogueError, match="newer"):
        store.open_catalogue(state)


def test_demo(capsys):
    assert main(["demo"]) == 0
    assert "matches the generated manifest" in capsys.readouterr().out
