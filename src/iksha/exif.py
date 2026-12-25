"""Read capture date, camera and lens from JPEG and TIFF-based raw photos.

A small bounded reader, so that photos need no extra program. It never follows more than the
three directories it knows, and reads at most a few hundred short values from an untrusted file.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable

from .stages import Stage, StageInput

_MAX_ENTRIES, _MAX_VALUE, _MAX_SEGMENTS = 512, 256, 64
_MAGIC = {42, 0x55, 0x4F52, 0x5352}  # TIFF, and the variants of Panasonic and Olympus raw files.
Read = Callable[[int, int], bytes]


def _directory(read: Read, order: str, at: int) -> dict[int, object]:
    count = struct.unpack(order + "H", read(at, 2))[0]
    if count > _MAX_ENTRIES:
        raise ValueError("too many entries")
    raw, out = read(at + 2, count * 12), {}
    for tag, kind, number, value in struct.iter_unpack(order + "HHI4s", raw):
        if kind == 2 and 0 < number <= _MAX_VALUE:
            data = value[:number] if number <= 4 else read(struct.unpack(order + "I", value)[0], number)
            out[tag] = data.split(b"\0")[0].decode("utf-8", "replace").strip()
        elif kind == 3 and number == 1:
            out[tag] = struct.unpack(order + "H", value[:2])[0]
        elif kind in (4, 13) and number == 1:
            out[tag] = struct.unpack(order + "I", value)[0]
    return out


def _tiff(read: Read) -> dict | None:
    head = read(0, 8)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    if order is None or struct.unpack(order + "H", head[2:4])[0] not in _MAGIC:
        return None
    main = _directory(read, order, struct.unpack(order + "I", head[4:])[0])
    detail = _directory(read, order, main[0x8769]) if isinstance(main.get(0x8769), int) else {}

    def text(value: object) -> str | None:
        return value or None if isinstance(value, str) else None

    taken = re.fullmatch(r"(\d{4}):(\d\d):(\d\d) (\d\d:\d\d:\d\d)", str(detail.get(0x9003)), re.ASCII)
    offset = re.fullmatch(r"[+-]\d\d:\d\d", str(detail.get(0x9011)), re.ASCII)
    return {
        "captured_at": f"{taken[1]}-{taken[2]}-{taken[3]}T{taken[4]}" if taken else None,
        "time_zone": offset[0] if offset and taken else None,
        "camera_make": text(main.get(0x010F)), "camera_model": text(main.get(0x0110)),
        "lens": text(detail.get(0xA434)), "orientation": main.get(0x0112) if isinstance(main.get(0x0112), int) else None,
        "has_location": 0x8825 in main,
    }


def _exact(data: bytes, wanted: int) -> bytes:
    if len(data) != wanted:
        raise ValueError("value lies outside the file")
    return data


def read_exif(job: StageInput) -> dict:
    """Return known fields. A photo without EXIF is normal, so that is a result and not an error."""
    def whole(at: int, length: int) -> bytes:
        job.file.seek(at)
        return _exact(job.file.read(length), length)

    try:
        if whole(0, 2) != b"\xff\xd8":
            found = _tiff(whole)
        else:
            found, at = None, 2
            for _ in range(_MAX_SEGMENTS):
                marker, length = struct.unpack(">HH", whole(at, 4))
                if marker >> 8 != 0xFF or marker == 0xFFDA or length < 2:
                    break
                if marker == 0xFFE1 and length > 8 and whole(at + 4, 6) == b"Exif\0\0":
                    block = whole(at + 10, length - 8)
                    found = _tiff(lambda start, size: _exact(block[start:start + size], size))
                    break
                at += 2 + length
    except (ValueError, struct.error):
        return {"exif": None, "note": "no readable EXIF"}
    return {"exif": found, "note": None if found else "no readable EXIF"}


EXIF = Stage("exif", "1", read_exif, frozenset({"photo", "raw"}))
