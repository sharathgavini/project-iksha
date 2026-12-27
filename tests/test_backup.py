import sqlite3
import threading

import pytest

from conftest import scan, snapshot
from iksha import backup as module
from iksha import db as database
from iksha import report
from iksha.cli import main
from iksha.db import FILE_NAME, CatalogueError, open_catalogue


def test_backup_restores_everything(media, state, db, tmp_path):
    root, manifest = media
    before = snapshot(root)
    scan(db, root)
    content = [tuple(r) for r in db.execute("SELECT * FROM locations ORDER BY location_id")]
    copy = tmp_path / "copy"
    assert main(["--state", str(state), "backup", str(copy)]) == 0
    assert [p.name for p in copy.iterdir()] == [FILE_NAME]
    scan(db, root)  # The original moves on; the copy does not.
    restored = open_catalogue(copy)
    assert [tuple(r) for r in restored.execute("SELECT * FROM locations ORDER BY location_id")] == content
    assert report.inventory(restored)["files"] == manifest["files"]
    assert scan(restored, root)[1] == "complete"  # The copy can be used for new work.
    restored.close()
    assert snapshot(root) == before


def test_backup_comes_before_an_upgrade(media, state, db, tmp_path, monkeypatch):
    scan(db, media[0])
    old = len(database.MIGRATIONS)
    monkeypatch.setattr(database, "MIGRATIONS", [*database.MIGRATIONS, ("CREATE TABLE newer(a INTEGER)",)])
    copy = tmp_path / "copy"
    assert main(["--state", str(state), "backup", str(copy)]) == 0
    for folder in (state, copy):
        plain = sqlite3.connect(folder / FILE_NAME)
        assert plain.execute("PRAGMA user_version").fetchone()[0] == old
        plain.close()
    restored = open_catalogue(copy)  # The copy is upgraded when it is used.
    assert restored.execute("PRAGMA user_version").fetchone()[0] == old + 1
    restored.close()


def test_backup_never_overwrites_or_enters_a_source(media, state, db, tmp_path):
    root, _ = media
    before = snapshot(root)
    scan(db, root)
    (tmp_path / "used").mkdir()
    (tmp_path / "used/keep.txt").write_text("mine")
    for target in (tmp_path / "used", root / "copy", tmp_path / "no/parent", state):
        assert main(["--state", str(state), "backup", str(target)]) == 1
    assert (tmp_path / "used/keep.txt").read_text() == "mine"
    assert snapshot(root) == before


def test_failed_backup_leaves_nothing(media, db, tmp_path, monkeypatch):
    scan(db, media[0])
    monkeypatch.setattr(module.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(CatalogueError, match="disk full"):
        module.backup(db, str(tmp_path / "copy"))
    assert not (tmp_path / "copy").exists()


def test_backup_during_writes_is_consistent(state, db, tmp_path):
    db.execute("CREATE TABLE pairs(a INTEGER, b INTEGER)")
    db.execute("INSERT INTO pairs VALUES(0,0)")
    stop, started = threading.Event(), threading.Event()

    def write():
        other = sqlite3.connect(state / FILE_NAME, timeout=30, isolation_level=None)
        n = 0
        while not stop.is_set():
            n += 1
            other.execute("BEGIN IMMEDIATE")
            other.execute("UPDATE pairs SET a=?", (n,))
            other.execute("UPDATE pairs SET b=?", (n,))
            other.execute("COMMIT")
            started.set()
        other.close()

    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert started.wait(10)
        for i in range(5):
            module.backup(db, str(tmp_path / f"copy{i}"))
    finally:
        stop.set()
        writer.join()
    for i in range(5):
        copy = sqlite3.connect(tmp_path / f"copy{i}" / FILE_NAME)
        a, b = copy.execute("SELECT a, b FROM pairs").fetchone()
        copy.close()
        assert a == b
