"""Checks that only mean something on real Windows."""

import os
import subprocess

import pytest

from conftest import scan, snapshot
from iksha import fixture, paths, report
from iksha.cli import main
from iksha.content import ContentReader

pytestmark = pytest.mark.skipif(os.name != "nt", reason="genuine Windows only")


def junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def test_junctions_are_recorded_and_not_followed(media, tmp_path, db):
    root, manifest = media
    outside = tmp_path / "outside"
    fixture.write(outside / "secret.jpg", "s", 5)
    junction(root / "escape", outside)
    junction(root / "loop", root)
    assert scan(db, root)[1] == "complete"
    assert report.inventory(db)["files"] == manifest["files"]
    links = {os.path.basename(paths.text(r[0])) for r in db.execute("SELECT path FROM scan_issues WHERE code='link'")}
    assert links == {"escape", "loop"}


def test_state_behind_a_junction_or_in_other_letter_case_is_refused(media, tmp_path):
    root, _ = media
    junction(tmp_path / "alias", root / "imports")
    before = snapshot(root)
    for state in (tmp_path / "alias" / "state", str(root).upper() + "\\state"):
        assert main(["--state", str(state), "scan", str(root)]) == 1
    assert snapshot(root) == before


def test_letter_case_does_not_create_a_second_folder(media, state, db):
    root, manifest = media
    assert main(["--state", str(state), "scan", str(root), "--target", str(root).upper()]) == 0
    assert report.inventory(db)["files"] == manifest["files"]


def test_locked_file_is_reported_and_read_later(media, db):
    import ctypes
    from ctypes import wintypes

    root, _ = media
    scan(db, root)
    create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                       wintypes.DWORD, wintypes.HANDLE]
    # Open for reading without sharing, as a program that is still writing would.
    handle = create(str(root / "imports/old/renamed-ride.mp4"), 0x80000000, 0, None, 3, 0, None)
    assert handle not in (None, wintypes.HANDLE(-1).value)
    reader = ContentReader(db, sleep=lambda _: None)
    try:
        assert reader.fingerprint()["failed"] == 1
    finally:
        close = ctypes.WinDLL("kernel32").CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close(handle)
    assert reader.fingerprint()["failed"] == 0


def test_unc_path_through_the_local_administrative_share(media, db):
    root, manifest = media
    drive, rest = os.path.splitdrive(str(root))
    share = f"\\\\localhost\\{drive[0]}$"
    if not os.path.isdir(share):
        pytest.skip("the administrative share is not available")
    unc = paths.resolve_root(share + rest)
    assert unc.startswith("\\\\")
    assert scan(db, unc)[1] == "complete"
    assert report.inventory(db)["files"] == manifest["files"]
    ContentReader(db).fingerprint()
    assert ContentReader(db).verify()["compared"] == 2
