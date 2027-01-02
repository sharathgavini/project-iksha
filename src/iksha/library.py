"""A virtual Year / Event / Camera view. It is only a way of looking: no file is moved or renamed."""

from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import lru_cache

from . import paths, report
from .db import transaction

EVENT_GAP = timedelta(hours=6)
UNKNOWN_CAMERA = "Unknown camera"
UNDATED = "Unclassified"
MAX_CORRECTION = timedelta(days=366 * 50)
# Files of editing programs that store the paths of the media they use.
EDITOR_FILES = {"prproj": "Premiere Pro", "fcpxml": "Final Cut Pro", "drp": "DaVinci Resolve", "drt": "DaVinci Resolve",
                "aep": "After Effects", "lrcat": "Lightroom Classic", "kdenlive": "Kdenlive", "veg": "Vegas",
                "edl": "edit list", "otio": "OpenTimelineIO", "cocatalog": "Capture One"}


# Codes that DJI writes in place of a product name, from product listings and the ExifTool documentation.
_DJI = {"ow001": "Osmo Nano", "pp-101": "Osmo Pocket 3", "oq101": "Osmo 360", "ac203": "Osmo Action 4",
        "ac204": "Osmo Action 5 Pro", "ac206": "Osmo Action 6", "ac006": "Osmo Action 6",
        "pp-041": "Osmo Pocket 4P", "osmopocket4p": "Osmo Pocket 4P", "air3s": "Air 3S", "mini5pro": "Mini 5 Pro",
        "fc3582": "Mini 3 Pro"}
# Names that DJI, Insta360 and Android cameras give their files, with the local time.
_NAME_TIME = re.compile(rb"(?:dji|vid|lrv|img|pro_vid|pro_img)_(\d{8})_?(\d{6})(?!\d)", re.IGNORECASE)

# Dashcams name a recording by its start and end in milliseconds since 1970, and Pixel phones use UTC.
_NAME_SPAN = re.compile(rb"\.?[a-z]{1,20}\d{0,6}[-_](\d{13})_(\d{13})(?!\d)", re.IGNORECASE)
_NAME_UTC = re.compile(rb"pxl_(\d{8})_(\d{6})\d{3}(?!\d)", re.IGNORECASE)
ESTIMATED = "file name, time zone estimated"
NEARBY = timedelta(days=3)


def _zone(value: object) -> str | None:
    """The offset in a time such as 2026-01-01T08:00:00+0530. Z is not trusted: cameras also use it for local time."""
    found = re.search(r"\d([+-]\d\d):?(\d\d)$", str(value), re.ASCII)
    return f"{found[1]}:{found[2]}" if found and "T" in str(value) else None


def _named_time(name: bytes) -> datetime | None:
    found = _NAME_TIME.match(name)
    return _when(f"{found[1].decode()}T{found[2].decode()}") if found else None


def _named_utc(name: bytes) -> datetime | None:
    """The UTC time in a name whose format is known to use it."""
    if found := _NAME_UTC.match(name):
        return _when(f"{found[1].decode()}T{found[2].decode()}")
    if found := _NAME_SPAN.match(name):
        start, end = int(found[1]), int(found[2])
        if 1_262_304_000_000 <= start <= end <= min(start + 86_400_000, 4_102_444_800_000):  # From 2010 to 2100.
            return datetime(1970, 1, 1) + timedelta(seconds=start // 1000)
    return None


def _offset(zone: str) -> timedelta | None:
    found = re.fullmatch(r"([+-])(\d\d):(\d\d)", zone, re.ASCII)
    if not found or int(found[2]) > 14 or int(found[3]) > 59:
        return None
    size = timedelta(hours=int(found[2]), minutes=int(found[3]))
    return -size if found[1] == "-" else size


def _localise(items: list[dict]) -> None:
    """Turn UTC names into local time, with the zone of the file closest in time, or else the most common one."""
    waiting = [i for i in items if i["utc"] and i["source"] != "file name"]
    if not waiting:
        return
    known = sorted((i["taken"] - offset, offset) for i in items
                   if i["taken"] and i["zone"] and (offset := _offset(i["zone"])) is not None
                   and i["taken"].year < 9999)
    if not known:
        return  # Without any zone, a time that may be hours off would look as sure as the others.
    usual = Counter(offset for _, offset in known).most_common(1)[0][0]
    for item in waiting:
        at = bisect_left(known, (item["utc"], timedelta.min))
        near = min(known[max(at - 1, 0):at + 1], key=lambda k: abs(k[0] - item["utc"]))
        item["taken"] = item["utc"] + (near[1] if abs(near[0] - item["utc"]) <= NEARBY else usual)
        item["source"] = ESTIMATED


def _when(value: object) -> datetime | None:
    """Clock time as written by the camera. Time zones are too unreliable to convert."""
    try:
        moment = datetime.fromisoformat(str(value)).replace(tzinfo=None, microsecond=0)
    except ValueError:
        return None
    return moment if moment.year >= 1990 else None  # Cameras without a set clock write 1904, 1970 or 1980.


def _tidy(name: str | None) -> str | None:
    """One spelling per camera. Some makers write their name differently in photos and videos."""
    if not name or not any(c.isalnum() for c in name):
        return None
    first, space, rest = re.sub(r"^Arashi Vision (?=Insta360)", "", name).partition(" ")
    return f"{first.capitalize() if first.islower() else first}{space}{rest}"


@lru_cache(4096)
def _camera(make: str | None, model: str | None) -> str | None:
    return _tidy(_full_name(make, model))


def _full_name(make: str | None, model: str | None) -> str | None:
    make, model = " ".join((make or "").split()), " ".join((model or "").split())
    if (make or model).casefold().startswith("dji"):
        code = re.sub(r"^dji[ _]", "", model, flags=re.IGNORECASE)
        return f"DJI {_DJI.get(code.casefold(), code)}".strip() if code.casefold() != "dji" else "DJI"
    if make.isupper() and len(make) > 3:  # Photos say SONY and videos say Sony.
        make = make.title()
    if model and make and not model.casefold().startswith(make.split()[0].casefold()):
        return f"{make} {model}"
    return model or make or None


def _items(db: sqlite3.Connection) -> list[dict]:
    facts: dict[int, dict] = defaultdict(dict)
    for row in db.execute("SELECT content_id, stage, output FROM stage_results WHERE state IN ('done','failed') "
                          "AND stage IN ('metadata','exif') ORDER BY state='done', finished_at"):
        facts[row["content_id"]][row["stage"]] = json.loads(row["output"]) if row["output"] else None
    items, groups = {}, defaultdict(list)
    for row in db.execute(
        "SELECT l.*, e.name event_name FROM locations l LEFT JOIN content_events e USING(content_id) "
        "WHERE l.state='present' AND l.content_id IS NOT NULL AND l.kind IN ('photo','raw','video','audio') "
        "ORDER BY l.path"):
        item = items.get(row["content_id"])
        if item is None:
            known = facts.get(row["content_id"], {})
            exif, media = (known.get("exif") or {}).get("exif") or {}, known.get("metadata") or {}
            taken, zone = _when(exif.get("captured_at")), exif.get("time_zone")
            source = (known.get("exif") or {}).get("source") or "EXIF"
            if taken is None:
                taken, source, zone = _when(media.get("captured_at")), "container tag", _zone(media.get("captured_at"))
            item = items[row["content_id"]] = {
                "content_id": row["content_id"], "name": row["path"].replace(b"\\", b"/").rsplit(b"/", 1)[-1],
                "kind": row["kind"], "ext": row["ext"], "analysed": bool(known),
                "size": row["size"], "copies": 0, "names": [], "utc": None, "taken": taken,
                "source": source if taken else None, "zone": zone, "named": row["event_name"],
                "camera": _camera(exif.get("camera_make") or media.get("camera_make"),
                                  exif.get("camera_model") or media.get("camera_model")),
            }
        item["copies"] += 1
        item["names"].append((row["path"].replace(b"\\", b"/").rsplit(b"/", 1)[-1], row["ext"]))
        # Many cameras write UTC into videos without saying so, but use local time in the name.
        if item["source"] in (None, "container tag") and item["zone"] is None:
            item["utc"] = item["utc"] or _named_utc(paths.key(paths.text(row["path"])).replace(b"\\", b"/").rsplit(b"/", 1)[-1])
            if named := _named_time(paths.key(paths.text(row["path"])).replace(b"\\", b"/").rsplit(b"/", 1)[-1]):
                item["taken"], item["source"] = named, "file name"
        groups[(row["dir_id"], row["group_key"])].append(item)
    # A raw file, a Live Photo clip or a second lens often lacks what its companion records.
    for members in groups.values():
        donor = next((m for m in members if m["camera"]), None)
        for member in members:
            member["camera"] = member["camera"] or donor and donor["camera"]
    for item in items.values():
        item["camera"] = item["camera"] or UNKNOWN_CAMERA
    _localise(list(items.values()))
    _correct(db, items.values())  # Before times are shared, so that a companion gets the corrected time once.
    for members in groups.values():
        donor = next((m for m in members if m["taken"]), None)
        for member in members:
            if donor and member["taken"] is None:
                member["taken"], member["zone"] = donor["taken"], donor["zone"]
                member["source"] = f"companion file {paths.show(donor['name'])}"
    return list(items.values())


def _correct(db: sqlite3.Connection, items) -> None:
    """Apply clock corrections. One for a period wins over one for the whole camera."""
    known: dict[str, list] = defaultdict(list)
    for row in db.execute("SELECT * FROM clock_corrections ORDER BY first IS NULL, correction_id DESC"):
        known[_tidy(row["camera"])].append(row)  # It may have been saved under an earlier spelling.
    for item in items:
        item["written"], item["correction"] = item["taken"], 0
        if item["taken"] is None:
            continue
        stamp = item["taken"].isoformat()
        for row in known.get(item["camera"], ()):
            if row["first"] is None or row["first"] <= stamp <= row["last"]:
                try:
                    item["taken"] += timedelta(seconds=row["seconds"])
                    item["correction"] = row["seconds"]
                except OverflowError:
                    pass  # An impossible date in an untrusted file. Leave it as written.
                break


def _place(items: list[dict]) -> None:
    """Give each item a year and an event. A new event starts after a long pause, across all cameras."""
    dated = sorted((i for i in items if i["taken"]), key=lambda i: (i["taken"], i["content_id"]))
    previous, start = None, None
    for item in dated:
        if previous is None or item["taken"] - previous > EVENT_GAP:
            start = item["taken"]
        previous = item["taken"]
        item["year"], item["event"] = str(start.year), item["named"] or f"{start:%Y-%m-%d %H.%M}"
    for item in items:
        if not item["taken"]:
            item["year"], item["event"] = UNDATED, item["named"] or "No capture date"


def _safe(name: str) -> str:
    """How the name would compare on file systems that ignore letter case and accent encoding."""
    return name.lower() if name.isascii() else unicodedata.normalize("NFC", name).casefold()


def build(db: sqlite3.Connection) -> list[dict]:
    """All analysed files. Others would look as if their date or camera were missing."""
    items = [i for i in _items(db) if i["analysed"]]
    _place(items)
    return sorted(items, key=lambda i: (i["year"], i["event"], i["camera"], i["taken"] or datetime.min, i["name"]))


def _spread(numbers: list[int], most: int = 3) -> list[int]:
    """A few from the whole list, so that the pictures of an event are not all from its first minute."""
    return numbers if len(numbers) <= most else [numbers[len(numbers) * (2 * i + 1) // (2 * most)] for i in range(most)]


def overview(db: sqlite3.Connection, limit: int = 100, items: list[dict] | None = None) -> dict:
    """The tree, plus what would go wrong if the same layout were applied to real files."""
    items = build(db) if items is None else items
    events: dict[tuple[str, str], dict] = {}
    targets: dict[tuple, list[dict]] = defaultdict(list)
    for item in items:
        event = events.get((item["year"], item["event"]))
        if event is None:
            event = events[(item["year"], item["event"])] = {
                "year": item["year"], "event": item["event"], "named": bool(item["named"]), "files": 0, "bytes": 0,
                "from": item["taken"], "to": item["taken"], "cameras": Counter(), "samples": []}
        event["files"] += 1
        event["bytes"] += item["size"]
        event["cameras"][item["camera"]] += 1
        if item["kind"] != "audio":
            event["samples"].append(item["content_id"])
        if item["taken"]:
            event["from"], event["to"] = min(event["from"], item["taken"]), max(event["to"], item["taken"])
        targets[tuple(_safe(part) for part in (
            item["year"], item["event"], item["camera"], paths.show(item["name"])))].append(item)
    collisions = [same for same in targets.values() if len(same) > 1]
    marks = ",".join("?" * len(EDITOR_FILES))
    editors = [{"path": paths.show(r["path"]), "program": EDITOR_FILES[r["ext"]]} for r in db.execute(
        f"SELECT path, ext FROM locations WHERE state='present' AND ext IN ({marks}) ORDER BY path", tuple(EDITOR_FILES))]
    unread = db.execute("SELECT count(*) FROM locations WHERE state='present' AND size>0 "
                        "AND kind IN ('photo','raw','video','audio')").fetchone()[0] - sum(i["copies"] for i in items)
    return {
        "schema": report.SCHEMA,
        "events": [{**e, "from": e["from"] and e["from"].isoformat(), "to": e["to"] and e["to"].isoformat(),
                    "cameras": dict(sorted(e["cameras"].items())), "samples": _spread(e["samples"])} for e in events.values()],
        "if_moved": {
            "name_collisions": len(collisions),
            "collisions": [{"target": "/".join((s[0]["year"], s[0]["event"], s[0]["camera"], paths.show(s[0]["name"]))),
                            "files": len(s)} for s in collisions[:limit]],
            "without_date": sum(i["taken"] is None for i in items),
            "without_camera": sum(i["camera"] == UNKNOWN_CAMERA for i in items),
            "time_zone_unknown": sum(i["taken"] is not None and i["zone"] is None for i in items),
            "editor_projects": editors[:limit], "editor_project_count": len(editors),
        },
        "not_analysed": unread,
        "corrections": [dict(r) for r in db.execute(
            "SELECT correction_id, camera, first, last, seconds FROM clock_corrections ORDER BY camera, first")],
    }


_KNOWN_WORDS = {"whatsapp", "image", "video", "screenshot", "img", "vid", "dji", "dsc", "dscf", "dscn", "pxl", "signal", "wa",
                "at", "am", "pm", "photo", "mvimg", "gopr", "gx", "gh", "mov", "pano", "lrv", "snapchat", "screen", "recording",
                "copy", "edited", "burst", "hdr", "portrait", "collage", "download", "original", "scan", "mp", "c", "p"}


# Only these texts are shown, because an error from another program could contain a name.
_REASONS = ("moov atom not found", "Invalid data found when processing input", "Permission denied", "took longer than",
            "the picture has no size", "no picture or sound found", "unexpected data", "cannot read the file",
            "changed", "End of file")


def _top(shapes: Counter) -> list[dict]:
    """Common shapes only, because a rare one says little."""
    return [{"shape": shape, "files": count} for shape, count in shapes.most_common(12) if count > 1]


def _shape(name: bytes) -> str:
    """How a name is built, such as IMG-99999999-WA9999. Unknown words become x, so nothing private is left."""
    stem = paths.show(name).rsplit(".", 1)[0]
    words = re.sub(r"[^\W\d_]+", lambda w: w[0] if w[0].casefold() in _KNOWN_WORDS else "x", stem)
    return re.sub(r"[^\w .()\-+@]", "?", re.sub(r"\d", "9", words))[:60]


def coverage(db: sqlite3.Connection) -> dict:
    """How well each file type is understood. It holds no file names, folders, dates or places."""
    types: dict[str, dict] = {}
    for row in db.execute("SELECT ext, count(*) n FROM locations WHERE state='present' AND size>0 "
                          "AND kind IN ('photo','raw','video','audio') GROUP BY ext"):
        types[row["ext"]] = {"type": row["ext"], "files": row["n"], "analysed": 0, "with_date": 0, "with_camera": 0,
                             "with_time_zone": 0, "date_from": Counter()}
    cameras: dict[str, Counter] = defaultdict(Counter)
    undated, nameless = Counter(), Counter()
    for item in build(db):
        for name, ext in item["names"]:  # Copies can have different names and types.
            row, source = types[ext], item["source"] or "none"
            if source == "none" and _NAME_TIME.match(name):
                source = "clock was not set"
            row["analysed"] += 1
            row["with_date"] += item["taken"] is not None
            row["with_camera"] += item["camera"] != UNKNOWN_CAMERA
            row["with_time_zone"] += item["zone"] is not None
            row["date_from"]["companion file" if source.startswith("companion file") else source] += 1
            cameras[item["camera"]][ext] += 1
            shape = f"{_shape(name)}.{ext}"
            undated[shape] += item["taken"] is None
            nameless[shape] += item["camera"] == UNKNOWN_CAMERA
    problems = Counter()
    for row in db.execute("SELECT l.ext, r.stage, r.error FROM stage_results r JOIN locations l USING(content_id) "
                          "WHERE r.state='failed' AND l.state='present' AND l.kind IN ('photo','raw','video','audio') "
                          "AND NOT EXISTS(SELECT 1 FROM stage_results n WHERE n.content_id=r.content_id AND n.stage=r.stage "
                          "AND n.result_id>r.result_id)"):
        reason = next((r for r in _REASONS if r.casefold() in (row["error"] or "").casefold()), "another error")
        problems[(row["ext"], row["stage"], reason)] += 1
    return {"schema": report.SCHEMA,
            "problems": [{"type": ext, "stage": stage, "reason": reason, "files": count}
                         for (ext, stage, reason), count in problems.most_common()],
            "types": [{**r, "date_from": dict(r["date_from"].most_common())}
                      for r in sorted(types.values(), key=lambda r: -r["files"])],
            "undated_names": _top(undated), "names_without_camera": _top(nameless),
            "cameras": [{"camera": name, "files": sum(kinds.values()), "types": dict(kinds.most_common())}
                        for name, kinds in sorted(cameras.items(), key=lambda c: -sum(c[1].values()))]}


def event(db: sqlite3.Connection, year: str, name: str, camera: str | None = None, limit: int = 500,
          items: list[dict] | None = None) -> dict:
    """The files of one event, or only those of one camera."""
    found = [i for i in (build(db) if items is None else items) if (i["year"], i["event"]) == (year, name) and camera in (None, i["camera"])]
    if not found:
        raise LookupError("this event has changed; reload the library")
    return {"year": year, "event": name, "files": len(found), "items": [{
        "content_id": i["content_id"], "name": paths.show(i["name"]), "kind": i["kind"], "camera": i["camera"],
        "copies": i["copies"], "taken": i["taken"] and i["taken"].isoformat(), "date_source": i["source"],
        "written": i["written"] and i["written"].isoformat(), "correction": i["correction"],
        "time_zone": i["zone"]} for i in found[:limit]]}


def correct_clock(db: sqlite3.Connection, year: str, name: str, content_id: object, actual: object,
                  whole_camera: bool, now=time.time) -> dict:
    """Learn a camera's clock error from one file whose real time is known. Files stay unchanged."""
    try:
        real = datetime.fromisoformat(actual) if isinstance(actual, str) else None
    except ValueError:
        real = None
    if real is None or real.tzinfo is not None:
        raise ValueError("enter the real date and time")
    with transaction(db):
        members = [i for i in build(db) if (i["year"], i["event"]) == (year, name)]
        chosen = next((i for i in members if i["content_id"] == content_id), None)
        if chosen is None:
            raise LookupError("this event has changed; reload the library")
        if chosen["written"] is None:
            raise ValueError("this file has no time of its own; choose another one")
        camera, difference = chosen["camera"], real.replace(microsecond=0) - chosen["written"]
        if abs(difference) > MAX_CORRECTION:
            raise ValueError("the difference is more than 50 years; check the date")
        if whole_camera and camera == UNKNOWN_CAMERA:
            raise ValueError("files without a camera name may come from different cameras; correct one event at a time")
        first = last = None
        if whole_camera:
            db.execute("DELETE FROM clock_corrections WHERE camera=? AND first IS NULL", (camera,))
        else:
            # Files that were corrected before may come from another day, so they are left alone.
            written = [i["written"].isoformat() for i in members
                       if i["camera"] == camera and i["written"] and i["correction"] == chosen["correction"]]
            first, last = min(written), max(written)
            db.execute("DELETE FROM clock_corrections WHERE camera=? AND first>=? AND last<=?", (camera, first, last))
        db.execute("INSERT INTO clock_corrections(camera,first,last,seconds,made_at) VALUES(?,?,?,?,?)",
                   (camera, first, last, int(difference.total_seconds()), now()))
        moved = next(i for i in build(db) if i["content_id"] == content_id)
    return {"camera": camera, "seconds": int(difference.total_seconds()), "year": moved["year"], "event": moved["event"]}


def remove_correction(db: sqlite3.Connection, correction_id: object) -> None:
    if type(correction_id) is not int or not db.execute(
            "DELETE FROM clock_corrections WHERE correction_id=?", (correction_id,)).rowcount:
        raise LookupError("this correction no longer exists")


def rename(db: sqlite3.Connection, year: str, name: str, new: object, now=time.time) -> None:
    """Name an event. The name belongs to its files, so later imports cannot move it elsewhere."""
    if not isinstance(new, str) or len(new) > 100 or not all(c.isprintable() for c in new) or "/" in new or "\\" in new:
        raise ValueError("use a name of up to 100 letters without slashes")
    new = " ".join(new.split())
    with transaction(db):
        members = [i["content_id"] for i in build(db) if (i["year"], i["event"]) == (year, name)]
        if not members:
            raise LookupError("this event has changed; reload the library")
        if new:
            db.executemany("INSERT OR REPLACE INTO content_events VALUES(?,?,?)", [(m, new, now()) for m in members])
        else:
            db.executemany("DELETE FROM content_events WHERE content_id=?", [(m,) for m in members])
