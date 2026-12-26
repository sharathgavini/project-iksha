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


# Files shaped like those of real cameras, built from public descriptions of the formats

def box(kind: bytes, *parts: bytes) -> bytes:
    content = b"".join(parts)
    return struct.pack(">I", len(content) + 8) + kind + content


def full(kind: bytes, version: int, flags: int, *parts: bytes) -> bytes:
    return box(kind, struct.pack(">I", version << 24 | flags), *parts)


def tiff_block(entries: list[tuple[int, int, object]], start: int = 8) -> bytes:
    """A TIFF block with one directory. Kind 2 is text, 3 a short number and 4 a long one."""
    rows, extra, free = b"", b"", start + 2 + len(entries) * 12 + 4
    for tag, kind, value in sorted(entries):
        if kind == 2:
            data = str(value).encode() + b"\0"
            place = data.ljust(4, b"\0") if len(data) <= 4 else struct.pack("<I", free + len(extra))
            rows += struct.pack("<HHI", tag, 2, len(data)) + place
            extra += data if len(data) > 4 else b""
        else:
            rows += struct.pack("<HHI", tag, kind, 1) + struct.pack("<H" if kind == 3 else "<I", value).ljust(4, b"\0")
    return b"II*\0" + struct.pack("<I", 8) + struct.pack("<H", len(entries)) + rows + b"\0" * 4 + extra


def cr3(make: str, model: str, taken: str, zone: str, preview: bytes, orientation: int = 1) -> bytes:
    info = box(b"uuid", bytes.fromhex("85c0b687820f11e08111f4ce462b6a48"), box(b"CNCV", b"test"),
               box(b"CMT1", tiff_block([(0x010F, 2, make), (0x0110, 2, model), (0x0112, 3, orientation)])),
               box(b"CMT2", tiff_block([(0x9003, 2, taken), (0x9011, 2, zone)])))
    picture = box(b"uuid", bytes.fromhex("eaf42b5e1c984b88b9fbb7dc406e4d16"), b"\0" * 7 + b"\1",
                  box(b"PRVW", b"\0" * 12, struct.pack(">I", len(preview)), preview))
    return box(b"ftyp", b"crx ", b"\0\0\0\1", b"crx isom") + box(b"moov", info) + picture + box(b"mdat", b"sensor data")


def raw_with_preview(make: str, model: str, preview: bytes, orientation: int = 1) -> bytes:
    """A TIFF-based raw file, such as ARW or DNG."""
    def block(at: int) -> bytes:
        return tiff_block([(0x010F, 2, make), (0x0110, 2, model), (0x0112, 3, orientation),
                           (0x0201, 4, at), (0x0202, 4, len(preview))])
    return block(len(block(0))) + preview


def heic(exif: bytes, thumbnail: bytes, size: tuple[int, int], turn: int = 0) -> bytes:
    """A photo made of tiles with a small extra picture, as phones write it. thumbnail is a plain HEVC stream."""
    units = [u.rstrip(b"\0") for u in thumbnail.split(b"\0\0\1") if u.strip(b"\0")]
    setup = [u for u in units if u[0] >> 1 & 63 in (32, 33, 34)]
    picture = b"".join(struct.pack(">I", len(u)) + u for u in units if u not in setup)
    arrays = b"".join(bytes([u[0] >> 1 & 63]) + struct.pack(">HH", 1, len(u)) + u for u in setup)
    config = box(b"hvcC", b"\1" + b"\0" * 20 + b"\3" + bytes([len(setup)]) + arrays)
    grid = struct.pack(">BBBBHH", 0, 0, 0, 1, *size)
    exif = struct.pack(">I", 6) + b"Exif\0\0" + exif
    items = {1: b"grid", 2: b"hvc1", 3: b"hvc1", 4: b"hvc1", 5: b"Exif"}
    head = box(b"ftyp", b"heic", b"\0\0\0\0", b"mif1heic")

    def meta(data_at: int) -> bytes:
        places = b"".join(struct.pack(">HHHHII", n, method, 0, 1, at, length) for n, method, at, length in (
            (1, 1, 0, len(grid)), (2, 0, data_at, len(picture)), (3, 0, data_at, len(picture)),
            (4, 0, data_at, len(picture)), (5, 0, data_at + len(picture), len(exif))))
        shapes = box(b"ipco", full(b"ispe", 0, 0, struct.pack(">II", *size)),
                     full(b"ispe", 0, 0, struct.pack(">II", 160, 120)), config, box(b"irot", bytes([turn])))
        uses = full(b"ipma", 0, 0, struct.pack(">I", 4), b"".join(
            struct.pack(">HB", n, len(p)) + bytes(p) for n, p in ((1, (1, 4)), (2, (2, 3)), (3, (2, 3)), (4, (2, 0x83)))))
        return full(
            b"meta", 0, 0, full(b"hdlr", 0, 0, b"\0" * 4 + b"pict" + b"\0" * 13), full(b"pitm", 0, 0, struct.pack(">H", 1)),
            full(b"iinf", 0, 0, struct.pack(">H", len(items)), *(
                full(b"infe", 2, 0, struct.pack(">HH", n, 0), kind, b"\0") for n, kind in items.items())),
            full(b"iref", 0, 0, box(b"dimg", struct.pack(">HHHH", 1, 2, 2, 3)), box(b"thmb", struct.pack(">HHH", 4, 1, 1))),
            box(b"iprp", shapes, uses), box(b"idat", grid), full(b"iloc", 1, 0, b"\x44\0", struct.pack(">H", 5), places))

    return head + meta(len(head) + len(meta(0)) + 8) + box(b"mdat", picture, exif)


def _message(*fields: tuple[int, bytes]) -> bytes:
    """A protobuf message with short text fields."""
    return b"".join(bytes([number << 3 | 2, len(value)]) + value for number, value in fields)


def dji_mp4(model: str | None, layout: str = "dvtm_test.proto", wide: bool = False) -> bytes:
    entry = _message((1, _message((1, _message((1, layout.encode()), *([(10, model.encode())] if model else []))))))
    start = box(b"ftyp", b"isom", bytes(4)) + box(b"mdat", entry)
    at = len(start) - len(entry)
    place = full(b"co64", 0, 0, struct.pack(">IQ", 1, at)) if wide else full(b"stco", 0, 0, struct.pack(">II", 1, at))
    tables = [full(b"stsd", 0, 0, struct.pack(">I", 1), box(b"djmd", bytes(8))),
              full(b"stsz", 0, 0, struct.pack(">III", 0, 1, len(entry))), place]
    other = box(b"trak", box(b"mdia", box(b"minf", box(b"stbl", full(b"stsd", 0, 0, struct.pack(">I", 1), box(b"hvc1"))))))
    return start + box(b"moov", other, box(b"trak", box(b"mdia", box(b"minf", box(b"stbl", *tables)))))


def insta360_mp4(model: str, table: bool = True) -> bytes:
    records = [(0x200, b"picture"), (0x101, _message((1, b"serial"), (2, model.encode()), (3, b"v1")))]
    body, places = b"", b""
    for kind, data in records:
        places += struct.pack("<HII", kind, len(data), len(body))
        body += data + struct.pack("<HI", kind, len(data))
    if table:
        body += places + struct.pack("<HI", 0, len(places))
    total = len(body) + 72
    return box(b"ftyp", b"isom", bytes(4)) + box(b"mdat", b"video") + body + bytes(32) + \
        struct.pack("<II", total, 3) + b"8db42d694ccc418790edff439fe026bf"


def sony_mp4(created: str, inside_moov: bool = False) -> bytes:
    xml = (f'<?xml version="1.0"?><NonRealTimeMeta xmlns="urn:schemas-professionalDisc:nonRealTimeMeta:ver.2.00">'
           f'<CreationDate value="{created}"/><Device manufacturer="Sony" modelName="ILCE-TEST" serialNo="1"/>'
           "</NonRealTimeMeta>").encode()
    record = full(b"meta", 0, 0, full(b"hdlr", 0, 0, b"\0" * 4 + b"nrtm" + b"\0" * 13), full(b"xml ", 0, 0, xml))
    return (box(b"ftyp", b"XAVC", b"\0\0\0\0") + box(b"mdat", b"\0" * 64)
            + (box(b"moov", record) if inside_moov else box(b"moov", box(b"free")) + record))
