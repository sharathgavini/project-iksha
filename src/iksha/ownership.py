"""Tokens that identify the process holding a scan or an analysis job."""

from __future__ import annotations

import os
import socket
import uuid


def new_owner() -> str:
    return f"{socket.gethostname()}|{os.getpid()}|{uuid.uuid4().hex}"


def process_gone(owner: str) -> bool:
    """True only when the owner ran on this machine and has certainly exited."""
    host, pid, _ = owner.rsplit("|", 2)
    if os.name != "posix" or host != socket.gethostname():
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass
    return False
