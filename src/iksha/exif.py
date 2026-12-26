"""Read capture date, camera and lens from photos, raw files and Sony videos.

A small bounded reader, so that photos need no extra program. It never follows more than the
three directories it knows, and reads at most a few hundred short values from an untrusted file.
"""

from __future__ import annotations

import re
import struct

from . import containers
from .containers import Read, exact, tiff_order
from .stages import Stage, StageInput

_MAX_ENTRIES, _MAX_VALUE, _MAX_SEGMENTS, _MAX_BLOCK = 512, 256, 64, 2_000_000
_BLOCK, _MAX_BLOCKS = 1 << 16, 16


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


def _first(read: Read) -> tuple[str, dict[int, object]] | None:
    order = tiff_order(read)
    return (order, _directory(read, order, struct.unpack(order + "I", read(4, 4))[0])) if order else None


def _tiff(read: Read, detail_block: Read | None = None) -> dict | None:
    """Known fields of a TIFF block. Canon CR3 files keep the photo details in a second block."""
    first = _first(read)
    if first is None:
        return None
    order, main = first
    if detail_block:
        detail = (_first(detail_block) or (order, {}))[1]
    else:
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


def _jpeg(read: Read) -> dict | None:
    at = 2
    for _ in range(_MAX_SEGMENTS):
        marker, length = struct.unpack(">HH", read(at, 4))
        if marker >> 8 != 0xFF or marker == 0xFFDA or length < 2:
            return None
        if marker == 0xFFE1 and length > 8 and read(at + 4, 6) == b"Exif\0\0":
            return _tiff(exact(read(at + 10, length - 8)))
        at += 2 + length
    return None


def _canon(read: Read, size: int) -> dict | None:
    blocks = {name: exact(read(a, b - a)) for name, (a, b) in containers.canon_blocks(read, size).items()
              if name in (b"CMT1", b"CMT2") and b - a <= _MAX_BLOCK}
    return _tiff(blocks[b"CMT1"], blocks.get(b"CMT2")) if b"CMT1" in blocks else None


def _heif(read: Read, size: int) -> dict | None:
    info = containers.heif(read, size)
    item = next((i for i, kind in info.kinds.items() if kind == b"Exif"), None)
    if item is None or sum(length for _, length in info.places.get(item, (0, []))[1]) > _MAX_BLOCK:
        return None
    data = info.data(read, item)
    return _tiff(exact(data[4 + struct.unpack(">I", data[:4])[0]:]))


def _video(read: Read, size: int) -> dict | None:
    """What the camera itself wrote into a video. DJI and Insta360 record a name, but no time that can be trusted."""
    for maker, find in (("Insta360", containers.insta360_model), ("DJI", containers.dji_model)):
        try:
            if model := find(read, size):
                return {"captured_at": None, "time_zone": None, "camera_make": maker, "camera_model": model,
                        "lens": None, "orientation": None, "has_location": False}
        except (ValueError, struct.error):
            pass  # A damaged block of one maker must not hide what another one wrote.
    found = containers.sony_record(read, size)
    if found is None:
        return None
    created = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(Z|[+-]\d\d:\d\d)?", found["created"] or "", re.ASCII)
    return {
        "captured_at": created[1] if created else None,
        "time_zone": (created[2] or "").replace("Z", "+00:00") or None if created else None,
        "camera_make": found["make"], "camera_model": found["model"],
        "lens": None, "orientation": None, "has_location": False,
    }


def read_exif(job: StageInput) -> dict:
    """Return known fields. A file without them is normal, so that is a result and not an error."""
    # Every read crosses the network on a share, and most values are a few bytes close together.
    blocks: dict[int, bytes] = {}

    def whole(at: int, length: int) -> bytes:
        if at < 0 or length > containers.MAX_PICTURE:
            raise ValueError("value lies outside the file")
        first, last = at // _BLOCK, (at + max(length, 1) - 1) // _BLOCK
        if last - first > 1:
            job.file.seek(at)
            data = job.file.read(length)
        else:
            for number in range(first, last + 1):
                if number not in blocks:
                    if len(blocks) >= _MAX_BLOCKS:
                        blocks.pop(next(iter(blocks)))
                    job.file.seek(number * _BLOCK)
                    blocks[number] = job.file.read(_BLOCK)
            data = b"".join(blocks[n] for n in range(first, last + 1))[at - first * _BLOCK:][:length]
        if len(data) != length:
            raise ValueError("value lies outside the file")
        return data

    source = "EXIF"
    try:
        kind = containers.brand(whole)
        if kind == b"crx ":
            found = _canon(whole, job.size)
        elif kind in containers.HEIF_BRANDS:
            found = _heif(whole, job.size)
        elif kind is not None:
            found, source = _video(whole, job.size), "camera record"
        elif whole(0, 2) == b"\xff\xd8":
            found = _jpeg(whole)
        else:
            found = _tiff(whole)
    except (ValueError, struct.error):
        found = None
    return {"exif": found, "source": source if found else None, "note": None if found else "no readable EXIF"}


EXIF = Stage("exif", "3", read_exif, frozenset({"photo", "raw", "video"}))
