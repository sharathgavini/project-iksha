"""Generate a deterministic synthetic camera dump. Contents are not decodable media."""

from __future__ import annotations

import hashlib
import os
import struct
from pathlib import Path

FIXED_TIME_NS = 1_700_000_000_123_456_700
_FILES: dict[str, tuple[str, int]] = {
    # path: (content seed, size)
    "card-01/DCIM/100CANON/IMG_0001.JPG": ("img1-jpg", 4096),
    "card-01/DCIM/100CANON/IMG_0001.CR3": ("img1-raw", 16384),
    "card-01/DCIM/100CANON/IMG_0001.XMP": ("img1-xmp", 300),
    "card-01/DCIM/100CANON/IMG_0002.JPG": ("img2-jpg", 4096),
    "card-01/PRIVATE/M4ROOT/CLIP/C0001.MP4": ("clip1", 65536),
    "card-01/PRIVATE/M4ROOT/CLIP/C0001M01.XML": ("clip1-xml", 900),
    "card-01/insta/VID_20260101_080000_00_001.insv": ("insta-a", 20000),
    "card-01/insta/VID_20260101_080000_10_001.insv": ("insta-b", 20000),
    "imports/Été 東京 🚴/ride.mp4": ("ride", 50000),
    "imports/Été 東京 🚴/ride copy.mp4": ("ride", 50000),
    "imports/old/renamed-ride.mp4": ("ride", 50000),
    "imports/old/same-size-different.mp4": ("not-the-ride", 50000),
    "imports/old/notes.bin": ("notes", 77),
    "imports/old/empty.mov": ("empty", 0),
    "imports/.hidden/voice.wav": ("voice", 2222),
}
_KIND_COUNTS = {"photo": 2, "raw": 1, "sidecar": 2, "video": 8, "audio": 1, "unknown": 1}


def content(seed: str, size: int) -> bytes:
    return hashlib.shake_256(seed.encode()).digest(size)


def write(path: Path, seed: str, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content(seed, size))
    os.utime(path, ns=(FIXED_TIME_NS, FIXED_TIME_NS))


def build(target: Path) -> dict:
    """Create the tree in a new or empty folder and return its manifest."""
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise FileExistsError(f"fixture folder is not empty: {target}")
    for name, (seed, size) in _FILES.items():
        write(target / name, seed, size)
    groups: dict[tuple[str, int], list[str]] = {}
    for name, item in _FILES.items():
        groups.setdefault(item, []).append(name)
    return {
        "files": len(_FILES),
        "bytes": sum(size for _, size in _FILES.values()),
        "kinds": dict(_KIND_COUNTS),
        "duplicates": [sorted(names) for names in groups.values() if len(names) > 1],
        "sidecars": sorted(n for n in _FILES if n.lower().endswith((".xmp", ".xml"))),
        "sizes": {name: size for name, (_, size) in _FILES.items()},
    }


def build_video(target: Path) -> dict:
    """Add a twelve second test pattern with a tone, a second copy and a damaged file."""
    from .media import run_tool

    folder = target / "camera"
    folder.mkdir(parents=True, exist_ok=True)
    clip = folder / "ride.webm"
    run_tool("ffmpeg", [
        "-nostdin", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=12",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=12", "-c:v", "libvpx", "-b:v", "300k", "-deadline", "realtime",
        "-cpu-used", "8", "-threads", "1",
        "-c:a", "libvorbis", "-metadata", "creation_time=2026-01-01T08:00:00Z", str(clip)])
    data = clip.read_bytes()
    (target / "imports" / "renamed ride.webm").write_bytes(data)
    (folder / "damaged.webm").write_bytes(data[:200])
    _event_photos(target / "trip", clip.with_name("still.jpg"))
    return {"duration": 12, "width": 320, "height": 180, "damaged": "camera/damaged.webm"}


def exif_block(make: str, model: str, taken: str | None, zone: str | None = None) -> bytes:
    """A little-endian TIFF block with the given values."""
    def table(start: int, entries: list[tuple[int, int, object]]) -> bytes:
        rows, extra = b"", b""
        free = start + 2 + len(entries) * 12 + 4
        for tag, kind, value in entries:
            if kind == 2:
                data = str(value).encode() + b"\0"
                if len(data) <= 4:  # Short values are stored in place of their position.
                    rows += struct.pack("<HHI", tag, 2, len(data)) + data.ljust(4, b"\0")
                    continue
                rows += struct.pack("<HHII", tag, 2, len(data), free + len(extra))
                extra += data
            else:
                rows += struct.pack("<HHII", tag, kind, 1, value)
        return struct.pack("<H", len(entries)) + rows + b"\0" * 4 + extra

    detail = [(0x9003, 2, taken)] if taken else []
    detail += [(0x9011, 2, zone)] if zone else []
    main = [(0x010F, 2, make), (0x0110, 2, model), (0x8769, 4, 0)]
    main[2] = (0x8769, 4, 8 + len(table(8, main)))
    first = table(8, main)
    return b"II*\0" + struct.pack("<I", 8) + first + table(8 + len(first), detail)


def with_exif(jpeg: bytes, block: bytes) -> bytes:
    return jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(block) + 8) + b"Exif\0\0" + block + jpeg[2:]


def _event_photos(folder: Path, still: Path) -> None:
    """One ride seen by two cameras that use the same file names, and a photo from another day."""
    from .media import run_tool

    run_tool("ffmpeg", ["-nostdin", "-f", "lavfi", "-i", "testsrc2=size=320x240:duration=0.04", "-frames:v", "1", str(still)])
    jpeg = still.read_bytes()
    still.unlink()
    for name, make, model, taken, zone in (
        ("canon/IMG_0001.JPG", "Canon", "Canon EOS R6", "2026:01:01 08:05:00", "+05:30"),
        ("canon-2/IMG_0001.JPG", "Canon", "Canon EOS R6", "2026:01:01 09:10:00", "+05:30"),
        ("phone/IMG_0001.JPG", "Google", "Pixel 9", "2026:01:01 08:30:00", None),
        ("phone/IMG_0002.JPG", "Google", "Pixel 9", "2026:02:10 18:00:00", None),
    ):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(with_exif(jpeg, exif_block(make, model, taken, zone)))
