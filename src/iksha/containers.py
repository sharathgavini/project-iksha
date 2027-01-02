"""Read what phones and cameras hide inside HEIC, CR3, raw and MP4 files, without extra programs.

Everything here is untrusted. Sizes and counts are limited, and a value outside the file is an error.
Written from public descriptions of the formats and tested with generated files.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

Read = Callable[[int, int], bytes]
MAX_BOXES, MAX_META, MAX_PICTURE = 256, 2_000_000, 40_000_000
HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"MiHB", b"MiHE", b"MiPr"}
CANON_INFO = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")
CANON_PREVIEW = bytes.fromhex("eaf42b5e1c984b88b9fbb7dc406e4d16")
INSTA360_END = b"8db42d694ccc418790edff439fe026bf"
CLOCKWISE = {3: 180, 6: 90, 8: 270}  # EXIF orientation to the turn that puts the picture upright.


class Broken(ValueError):
    pass


def boxes(read: Read, at: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """Yield (type, start of content, end) for each box."""
    for _ in range(MAX_BOXES):
        if at + 8 > end:
            return
        size, kind = struct.unpack(">I4s", read(at, 8))
        start = at + 8
        if size == 1:
            size, start = struct.unpack(">Q", read(start, 8))[0], start + 8
        elif size == 0:
            size = end - at
        if at + size < start or at + size > end:
            raise Broken("a box does not fit")
        yield kind, start, at + size
        at += size


def exact(data: bytes) -> Read:
    def read(at: int, length: int) -> bytes:
        part = data[at:at + length] if at >= 0 else b""
        if len(part) != length:
            raise Broken("value lies outside the file")
        return part
    return read


def brand(read: Read) -> bytes | None:
    try:
        head = read(0, 12)
    except ValueError:
        return None
    return head[8:] if head[4:8] == b"ftyp" else None


class _Fields:
    """Sequential big-endian numbers from a small block."""

    def __init__(self, data: bytes):
        self.read, self.at, self.size = exact(data), 0, len(data)

    def number(self, length: int) -> int:
        self.at += length
        return int.from_bytes(self.read(self.at - length, length), "big")


@dataclass
class Heif:
    primary: int | None = None
    kinds: dict[int, bytes] = field(default_factory=dict)
    places: dict[int, tuple[int, list[tuple[int, int]]]] = field(default_factory=dict)
    thumbnails: dict[int, list[int]] = field(default_factory=dict)
    properties: list[tuple[bytes, bytes]] = field(default_factory=list)
    uses: dict[int, list[int]] = field(default_factory=dict)
    inline: bytes = b""

    def of(self, item: int, kind: bytes) -> bytes | None:
        for index in self.uses.get(item, ()):
            if 0 < index <= len(self.properties) and self.properties[index - 1][0] == kind:
                return self.properties[index - 1][1]
        return None

    def size(self, item: int | None) -> tuple[int, int] | None:
        value = self.of(item, b"ispe") if item is not None else None
        return struct.unpack(">II", value[4:12]) if value and len(value) >= 12 else None

    def turn(self, item: int) -> int:
        value = self.of(item, b"irot")
        return (4 - (value[0] & 3)) % 4 * 90 if value else 0

    @property
    def tiled(self) -> bool:
        return self.kinds.get(self.primary) == b"grid"

    def data(self, read: Read, item: int) -> bytes:
        method, extents = self.places.get(item, (None, []))
        if method not in (0, 1) or not extents or sum(length for _, length in extents) > MAX_PICTURE:
            raise Broken("unsupported item")
        source = read if method == 0 else exact(self.inline)
        return b"".join(source(at, length) for at, length in extents)


def heif(read: Read, size: int) -> Heif:
    meta = next(((a, b) for kind, a, b in boxes(read, 0, size) if kind == b"meta"), None)
    if meta is None or meta[1] - meta[0] > MAX_META:
        raise Broken("no usable meta box")
    block = read(meta[0], meta[1] - meta[0])
    inner, out = exact(block), Heif()
    for kind, a, b in boxes(inner, 4, len(block)):
        content = block[a:b]
        f = _Fields(content)
        if kind == b"idat":
            out.inline = content
        elif kind == b"iprp":
            _properties(content, out)
        elif kind in (b"pitm", b"iinf", b"iloc", b"iref"):
            version = f.number(1)
            f.number(3)
            if kind == b"pitm":
                out.primary = f.number(4 if version else 2)
            elif kind == b"iinf":
                f.number(4 if version else 2)
                for name, c, d in _all(content, f.at):
                    if name == b"infe" and content[c] >= 2:
                        wide = 4 if content[c] >= 3 else 2
                        item = int.from_bytes(content[c + 4:c + 4 + wide], "big")
                        out.kinds[item] = content[c + 6 + wide:c + 10 + wide]
            elif kind == b"iloc":
                _places(f, version, out)
            else:
                wide = 4 if version else 2
                for name, c, d in _all(content, 4):
                    if name == b"thmb":
                        g = _Fields(content[c:d])
                        small, number = g.number(wide), g.number(2)
                        for _ in range(min(number, 64)):
                            out.thumbnails.setdefault(g.number(wide), []).append(small)
    return out


def _all(data: bytes, start: int) -> Iterator[tuple[bytes, int, int]]:
    """Boxes in a block. A tiled photo lists hundreds of items, and the block itself is already limited."""
    at = start
    while at + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        if size < 8 or at + size > len(data):
            raise Broken("a box does not fit")
        yield kind, at + 8, at + size
        at += size


def _places(f: _Fields, version: int, out: Heif) -> None:
    sizes = f.number(2)
    offset, length, base, index = sizes >> 12, sizes >> 8 & 15, sizes >> 4 & 15, sizes & 15
    if not {offset, length, base} <= {0, 4, 8} or version > 2 or version and index not in (0, 4, 8):
        raise Broken("unsupported iloc")
    for _ in range(min(f.number(4 if version == 2 else 2), 10_000)):
        item = f.number(4 if version == 2 else 2)
        method = f.number(2) & 15 if version else 0
        f.number(2)
        start, extents = f.number(base), []
        for _ in range(f.number(2)):
            if version and index:
                f.number(index)
            at = start + f.number(offset)
            extents.append((at, f.number(length)))
        out.places[item] = (method, extents)


def _properties(content: bytes, out: Heif) -> None:
    for kind, a, b in _all(content, 0):
        if kind == b"ipco":
            block = content[a:b]
            out.properties = [(name, block[c:d]) for name, c, d in _all(block, 0)]
        elif kind == b"ipma":
            f = _Fields(content[a:b])
            version, flags = f.number(1), f.number(3)
            for _ in range(min(f.number(4), 10_000)):
                item, wide = f.number(4 if version else 2), 2 if flags & 1 else 1
                out.uses[item] = [f.number(wide) & (0x7FFF if wide == 2 else 0x7F) for _ in range(f.number(1))]


def _hevc(info: Heif, read: Read, item: int) -> bytes:
    """One HEVC picture as a plain stream that a decoder can read."""
    setup = info.of(item, b"hvcC")
    if info.kinds.get(item) != b"hvc1" or not setup or len(setup) < 23:
        raise Broken("not an HEVC picture")
    out, f = [], _Fields(setup[22:])
    for _ in range(f.number(1)):
        f.number(1)
        for _ in range(f.number(2)):
            length = f.number(2)
            f.at += length
            out.append(f.read(f.at - length, length))
    wide, g = (setup[21] & 3) + 1, _Fields(info.data(read, item))
    while g.at < g.size:
        length = g.number(wide)
        g.at += length
        out.append(g.read(g.at - length, length))
    return b"".join(b"\0\0\0\1" + unit for unit in out)


def canon_blocks(read: Read, size: int) -> dict[bytes, tuple[int, int]]:
    """Where a CR3 file keeps its TIFF blocks (CMT1, CMT2) and its preview."""
    found = {}
    for kind, a, b in boxes(read, 0, size):
        if kind == b"moov":
            for inner, c, d in boxes(read, a, b):
                if inner == b"uuid" and read(c, 16) == CANON_INFO:
                    found.update({name: (e, f) for name, e, f in boxes(read, c + 16, d) if name[:3] == b"CMT"})
        elif kind == b"uuid" and b - a > 24 and read(a, 16) == CANON_PREVIEW:
            # Eight bytes of unknown meaning come before the box.
            found.update({name: (e, f) for name, e, f in boxes(read, a + 24, b) if name == b"PRVW"})
    return found


def sony_record(read: Read, size: int) -> dict | None:
    """Camera and local time from the XML that Sony cameras store in MP4 files."""
    def metas() -> Iterator[tuple[int, int]]:
        for kind, a, b in boxes(read, 0, size):
            if kind == b"meta":
                yield a, b
            elif kind == b"moov":
                yield from ((c, d) for inner, c, d in boxes(read, a, b) if inner == b"meta")

    for a, b in metas():
        if b - a > MAX_META:
            continue
        block = read(a, b - a)
        text = next((block[c + 4:d] for kind, c, d in _all(block, 4) if kind == b"xml "), b"") \
            if block[4:8] != b"hdlr" else b""
        if b"NonRealTimeMeta" not in text:
            continue
        # Only three attributes are wanted, so no XML parser has to handle untrusted input.
        def value(element: bytes, attribute: bytes) -> str | None:
            found = re.search(rb"<(?:\w+:)?" + element + rb"\s[^<>]*?\b" + attribute + rb'="([^"<>]{1,100})"', text)
            return found[1].decode("utf-8", "replace") if found else None
        return {"make": value(b"Device", b"manufacturer"), "model": value(b"Device", b"modelName"),
                "created": value(b"CreationDate", b"value")}
    return None


def _fields(data: bytes) -> Iterator[tuple[int, bytes]]:
    """Yield (number, content) for the text and nested fields of a protobuf message, and skip its numbers."""
    at = 0

    def number() -> int:
        nonlocal at
        value = 0
        for shift in range(0, 70, 7):
            if at >= len(data):
                raise Broken("a field does not fit")
            byte, at = data[at], at + 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise Broken("a number is too long")

    while at < len(data):
        key = number()
        if key & 7 == 0:
            number()
            continue
        length = {1: 8, 5: 4}.get(key & 7) or (number() if key & 7 == 2 else None)
        if length is None or at + length > len(data):
            raise Broken("a field does not fit")
        if key & 7 == 2:
            yield key >> 3, data[at:at + length]
        at += length


def _label(value: bytes | None) -> str | None:
    text = (value or b"").decode("ascii", "replace").strip("\0 ")
    return text if 0 < len(text) <= 60 and text.isprintable() and "\ufffd" not in text else None


def insta360_model(read: Read, size: int) -> str | None:
    """The camera name in the block that Insta360 adds after the video. Its records are read from the end."""
    if size < 78 or (tail := read(size - 78, 78))[-32:] != INSTA360_END:
        return None
    first = size - struct.unpack_from("<I", tail, 38)[0]
    footer = size - 78  # Each record is followed by its type and length.
    known, length = struct.unpack("<HI", tail[:6])
    places = [(known, footer - length, length)]
    if known == 0:  # A table of all records.
        if length > MAX_META or footer - length < max(first, 0):
            raise Broken("a record does not fit")
        table = read(footer - length, length)
        places = [(kind, first + at, count) for kind, count, at in struct.iter_unpack("<HII", table[:length // 10 * 10])]
    else:
        for _ in range(MAX_BOXES):
            footer = places[-1][1] - 6
            if footer < max(first, 0):
                break
            kind, length = struct.unpack("<HI", read(footer, 6))
            places.append((kind, footer - length, length))
    for kind, at, length in places:
        if kind == 0x101 and max(first, 0) <= at and at + length <= size and length <= MAX_META:
            return _label(next((value for number, value in _fields(read(at, length)) if number == 2), None))
    return None


def dji_model(read: Read, size: int) -> str | None:
    """The camera name in the first entry of the data track that DJI cameras write next to the video."""
    def inside(kind: bytes, a: int, b: int) -> Iterator[tuple[int, int]]:
        return ((c, d) for name, c, d in boxes(read, a, b) if name == kind)

    for moov in inside(b"moov", 0, size):
        for track in inside(b"trak", *moov):
            tables = {name: (c, d) for media in inside(b"mdia", *track) for info in inside(b"minf", *media)
                      for table in inside(b"stbl", *info) for name, c, d in boxes(read, *table)}
            if not {b"stsd", b"stsz"} <= tables.keys() or read(tables[b"stsd"][0] + 12, 4) != b"djmd":
                continue
            same, count, first = struct.unpack(">III", read(tables[b"stsz"][0] + 4, 12))
            place = tables.get(b"stco") or tables.get(b"co64")
            if place is None or not count or not 0 < (length := same or first) <= MAX_META:
                return None
            at = struct.unpack(">I", read(place[0] + 8, 4))[0] if b"stco" in tables else \
                struct.unpack(">Q", read(place[0] + 8, 8))[0]
            message = read(at, length)
            for wanted in (1, 1):
                message = next((value for number, value in _fields(message) if number == wanted), b"")
            details = dict(_fields(message))
            if name := _label(details.get(10)):
                return name
            layout = re.fullmatch(r"dvtm_(.+)\.proto", _label(details.get(1)) or "")
            return layout[1] if layout else None
    return None


def tiff_order(read: Read, at: int = 0) -> str | None:
    head = read(at, 4)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    # TIFF, and the variants of Panasonic and Olympus raw files.
    return order if order and struct.unpack(order + "H", head[2:])[0] in (42, 0x55, 0x4F52, 0x5352) else None


def _numbers(read: Read, order: str, at: int) -> tuple[dict[int, tuple[int, ...]], int]:
    """Short lists of whole numbers from one TIFF directory, and the position of the next one."""
    count = struct.unpack(order + "H", read(at, 2))[0]
    if count > 512:
        raise Broken("too many entries")
    out = {}
    for tag, kind, number, value in struct.iter_unpack(order + "HHI4s", read(at + 2, count * 12)):
        letter = {3: "H", 4: "I", 13: "I"}.get(kind)
        if letter and 0 < number <= 16:
            length = struct.calcsize(order + letter * number)
            data = value[:length] if length <= 4 else read(struct.unpack(order + "I", value)[0], length)
            out[tag] = struct.unpack(order + letter * number, data)
    return out, struct.unpack(order + "I", read(at + 2 + count * 12, 4))[0]


def _raw_preview(read: Read) -> tuple[str, bytes, int] | None:
    """The largest JPEG picture that a TIFF-based raw file carries."""
    order = tiff_order(read)
    if order is None:
        return None
    waiting, seen, best, turn = [struct.unpack(order + "I", read(4, 4))[0]], set(), (0, 0), 0
    while waiting and len(seen) < 16:
        at = waiting.pop(0)
        if at in seen or at == 0:
            continue
        try:
            tags, following = _numbers(read, order, at)
        except (ValueError, struct.error):
            continue
        if not seen:
            turn = CLOCKWISE.get(tags.get(0x0112, (1,))[0], 0)
        seen.add(at)
        waiting += [following, *tags.get(0x014A, ())]
        pairs = [(tags.get(0x0201), tags.get(0x0202))]
        # The sensor data itself can also be stored as a kind of JPEG. Its colours are marked differently.
        if tags.get(0x0103) in ((6,), (7,)) and tags.get(0x0106) in ((2,), (6,)):
            pairs.append((tags.get(0x0111), tags.get(0x0117)))
        for place, length in pairs:
            if place and length and len(place) == len(length) == 1 and best[1] < length[0] <= MAX_PICTURE:
                try:
                    if read(place[0], 3) == b"\xff\xd8\xff":
                        best = place[0], length[0]
                except ValueError:
                    pass
    return ("jpeg_pipe", read(*best), turn) if best[1] else None


def embedded_picture(read: Read, size: int) -> tuple[str, bytes, int] | None:
    """A smaller picture stored in the file: (decoder, data, clockwise turn). None if there is none."""
    kind = brand(read)
    try:
        if kind is None:
            return _raw_preview(read)
        if kind == b"crx ":
            found = canon_blocks(read, size)
            if b"PRVW" not in found:
                return None
            a, b = found[b"PRVW"]
            start = read(a, min(64, b - a)).find(b"\xff\xd8\xff")
            if start < 0 or b - a > MAX_PICTURE:
                return None
            turn = 0
            if b"CMT1" in found:
                c, d = found[b"CMT1"]
                block = exact(read(c, min(d - c, MAX_META)))
                if order := tiff_order(block):
                    tags, _ = _numbers(block, order, struct.unpack(order + "I", block(4, 4))[0])
                    turn = CLOCKWISE.get(tags.get(0x0112, (1,))[0], 0)
            return "jpeg_pipe", read(a + start, b - a - start), turn
        if kind in HEIF_BRANDS:
            info = heif(read, size)
            small = next(iter(info.thumbnails.get(info.primary, ())), None)
            return None if small is None else ("hevc", _hevc(info, read, small), info.turn(info.primary))
    except (ValueError, struct.error):
        pass
    return None
