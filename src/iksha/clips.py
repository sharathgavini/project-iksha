"""Virtual clips: labelled time ranges that point at one version of a recording."""

from __future__ import annotations

import json
import math
import sqlite3
import time

from . import paths
from .db import transaction

MICRO = 1_000_000


class ClipError(ValueError):
    pass


def _range(db: sqlite3.Connection, content_id: int, start: object, end: object) -> tuple[int, int]:
    """Check a range in seconds. The start is included and the end is not."""
    if not all(type(v) in (int, float) and math.isfinite(v) for v in (start, end)):
        raise ClipError("start and end must be numbers of seconds")
    first, last = round(start * MICRO), round(end * MICRO)
    if first < 0 or last <= first:
        raise ClipError("the end must come after the start")
    length = duration(db, content_id)
    if length is None:
        raise ClipError("the length of this recording is not known; run iksha analyze first")
    if last > round(length * MICRO):
        raise ClipError("the range ends after the recording")
    return first, last


def _labels(labels: object) -> list[str]:
    if not isinstance(labels, list) or not all(isinstance(item, str) for item in labels):
        raise ClipError("labels must be a list of words")
    clean = {" ".join(item.split()).casefold() for item in labels} - {""}
    if len(clean) > 50 or any(len(item) > 60 for item in clean):
        raise ClipError("too many labels, or a label is too long")
    return sorted(clean)


def metadata(db: sqlite3.Connection, content_id: int) -> dict | None:
    row = db.execute("SELECT output FROM stage_results WHERE content_id=? AND stage='metadata' AND state='done' "
                     "ORDER BY finished_at DESC LIMIT 1", (content_id,)).fetchone()
    return json.loads(row[0]) if row else None


def duration(db: sqlite3.Connection, content_id: int) -> float | None:
    data = metadata(db, content_id)
    return data["duration"] if data else None


def save(db: sqlite3.Connection, content_id: int, start: object, end: object, labels: object, note: object = "",
         clip_id: int | None = None, now=time.time) -> int:
    """Create a clip, or change its range, labels and note."""
    if not isinstance(note, str) or len(note) > 2000:
        raise ClipError("the note is too long")
    with transaction(db):
        first, last = _range(db, content_id, start, end)
        words = _labels(labels)
        if clip_id is None:
            clip_id = db.execute(
                "INSERT INTO clips(content_id, start_us, end_us, note, created_at, updated_at) VALUES(?,?,?,?,?,?)",
                (content_id, first, last, note, now(), now())).lastrowid
        elif not db.execute(
            "UPDATE clips SET start_us=?, end_us=?, note=?, updated_at=? WHERE clip_id=? AND content_id=?",
            (first, last, note, now(), clip_id, content_id)).rowcount:
            raise LookupError("no such clip for this version of the recording")
        db.execute("DELETE FROM clip_labels WHERE clip_id=?", (clip_id,))
        db.executemany("INSERT INTO clip_labels VALUES(?,?)", [(clip_id, word) for word in words])
    return clip_id


def remove(db: sqlite3.Connection, clip_id: int) -> None:
    with transaction(db):
        db.execute("DELETE FROM clip_labels WHERE clip_id=?", (clip_id,))
        if not db.execute("DELETE FROM clips WHERE clip_id=?", (clip_id,)).rowcount:
            raise LookupError("no such clip")


def replacement(db: sqlite3.Connection, content_id: int) -> sqlite3.Row | None:
    """A file that used to hold this content and now holds something else."""
    return db.execute(
        "SELECT l.* FROM content_history h JOIN locations l USING(location_id) WHERE h.content_id=? "
        "AND l.state='present' AND l.content_id IS NOT h.content_id ORDER BY h.last_read_at DESC LIMIT 1",
        (content_id,)).fetchone()


def relink(db: sqlite3.Connection, clip_id: int) -> None:
    """Accept, after review, that a clip now belongs to the file that replaced its source."""
    with transaction(db):
        clip = db.execute("SELECT * FROM clips WHERE clip_id=?", (clip_id,)).fetchone()
        if clip is None:
            raise LookupError("no such clip")
        if _source(db, clip["content_id"])["state"] != "replaced":
            raise ClipError("the source of this clip was not replaced")
        new = replacement(db, clip["content_id"])["content_id"]
        _range(db, new, clip["start_us"] / MICRO, clip["end_us"] / MICRO)
        db.execute("UPDATE clips SET content_id=? WHERE clip_id=?", (new, clip_id))


def _source(db: sqlite3.Connection, content_id: int) -> dict:
    row = db.execute("SELECT * FROM locations WHERE content_id=? AND state='present' ORDER BY path LIMIT 1",
                     (content_id,)).fetchone()
    if row:
        return {"state": "ready", "location_id": row["location_id"], "path": paths.show(row["path"])}
    if other := replacement(db, content_id):
        # Not identified yet, so it may turn out to be the same bytes under a new time stamp.
        state = "unidentified" if other["content_id"] is None else "replaced"
        return {"state": state, "location_id": None, "path": paths.show(other["path"])}
    last = db.execute("SELECT l.path FROM content_history h JOIN locations l USING(location_id) "
                      "WHERE h.content_id=? ORDER BY h.last_read_at DESC LIMIT 1", (content_id,)).fetchone()
    return {"state": "missing", "location_id": None, "path": paths.show(last[0]) if last else ""}


def listing(db: sqlite3.Connection, *, content_id: int | None = None, label: str | None = None, limit: int = 200) -> list[dict]:
    where, values = "1", []
    if content_id is not None:
        where, values = where + " AND content_id=?", [*values, content_id]
    if label:
        where += " AND clip_id IN (SELECT clip_id FROM clip_labels WHERE label=?)"
        values.append(" ".join(label.split()).casefold())
    return [
        {
            "clip_id": row["clip_id"], "content_id": row["content_id"], "start": row["start_us"] / MICRO,
            "end": row["end_us"] / MICRO, "note": row["note"], "source": _source(db, row["content_id"]),
            "labels": [r[0] for r in db.execute(
                "SELECT label FROM clip_labels WHERE clip_id=? ORDER BY label", (row["clip_id"],))],
        }
        for row in db.execute(
            f"SELECT * FROM clips WHERE {where} ORDER BY content_id, start_us, clip_id LIMIT ?", (*values, limit))
    ]


def labels(db: sqlite3.Connection) -> list[dict]:
    return [dict(row) for row in db.execute(
        "SELECT label, count(*) clips FROM clip_labels GROUP BY label ORDER BY label")]


def recordings(db: sqlite3.Connection, after: int = 0, limit: int = 50) -> dict:
    """Identified photos, videos and sounds, one entry per content however many copies exist."""
    rows = db.execute(
        "SELECT c.*, min(l.location_id) location_id, count(*) copies FROM contents c JOIN locations l USING(content_id) "
        "WHERE l.state='present' AND l.kind IN ('video','audio','photo') AND c.content_id>? "
        "GROUP BY c.content_id ORDER BY c.content_id LIMIT ?", (after, limit + 1)).fetchall()
    return {"items": [recording(db, row["content_id"]) for row in rows[:limit]],
            "next": rows[limit - 1]["content_id"] if len(rows) > limit else None}


def recording(db: sqlite3.Connection, content_id: int) -> dict:
    copies = db.execute("SELECT * FROM locations WHERE content_id=? AND state='present' ORDER BY path",
                        (content_id,)).fetchall()
    if not copies:
        raise LookupError("this recording is no longer available; scan its folder again")
    problem = db.execute("SELECT error FROM stage_results WHERE content_id=? AND stage='metadata' AND state='failed'",
                         (content_id,)).fetchone()
    data = metadata(db, content_id)
    return {
        "content_id": content_id, "location_id": copies[0]["location_id"], "kind": copies[0]["kind"],
        "size": copies[0]["size"], "paths": [paths.show(r["path"]) for r in copies], "metadata": data,
        "problem": problem["error"] if problem and not data else None,
        "clips": db.execute("SELECT count(*) FROM clips WHERE content_id=?", (content_id,)).fetchone()[0],
    }
