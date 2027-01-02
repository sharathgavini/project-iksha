import hashlib
import os
from pathlib import Path

import pytest

from iksha import fixture
from iksha.db import open_catalogue
from iksha.scanner import Scanner, Scope


def snapshot(root):
    """Every path with its type, size, times, mode and bytes."""
    out = {}
    for folder, dirs, files in os.walk(root):
        for name in [".", *dirs, *files]:
            path = os.path.join(folder, name)
            info = os.lstat(path)
            digest = None
            if os.path.isfile(path) and not os.path.islink(path):
                digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            out[path] = (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest)
    return out


@pytest.fixture
def media(tmp_path):
    root = tmp_path.resolve() / "media"
    return root, fixture.build(root)


@pytest.fixture
def state(tmp_path):
    return tmp_path / "state"


@pytest.fixture
def db(state):
    connection = open_catalogue(state, create=True)
    yield connection
    connection.close()


def scan(db, *folders, files=None, **options):
    """Scan folders and return (scan_id, status)."""
    scanner = Scanner(db, files)
    scopes = [f if isinstance(f, Scope) else Scope(str(f)) for f in folders]
    scan_id = scanner.start(scopes, **options)
    return scan_id, scanner.run(scan_id)
