"""Find files and clips by words: folders, names, events, cameras, dates and the owner's own labels."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import defaultdict

from . import clips, paths

# Words that say nothing about the content, so that whole sentences can be typed.
SKIP = {"a", "an", "the", "of", "in", "on", "at", "with", "and", "or", "from", "to", "my", "for", "by", "me", "show", "find"}
KINDS = {"video": "video", "photo": "photo picture image", "raw": "raw photo picture image", "audio": "audio sound"}


# Accents, signs that Hebrew and Arabic texts often leave out, and invisible signs that only change how letters are drawn.
OPTIONAL = re.compile("[\u0300-\u036f\u1ab0-\u1aff\u1dc0-\u1dff\u20d0-\u20ff\ufe20-\ufe2f\u0591-\u05bd\u05bf\u05c1\u05c2\u05c4\u05c5\u05c7"
                      "\u0610-\u061a\u064b-\u065f\u0670\u00ad\u200c\u200d]+")


def plain(text: str) -> str:
    """Lower case, without accents, and with spaces between words: RainRide_01 becomes rain ride 01."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    if text.isascii():
        return " ".join(re.sub(r"[\W_]+", " ", text.lower()).split())
    text = OPTIONAL.sub("", unicodedata.normalize("NFKD", text)).casefold()
    # Other marks are vowels in scripts such as Hindi. They belong to their word, but \w does not include them.
    return " ".join("".join(c if c.isalnum() or unicodedata.category(c) in ("Mn", "Mc") else " " for c in text).split())


def words(text: str) -> list[str]:
    """The words that matter. A plural finds the singular too."""
    out = [w for w in plain(text).split() if w not in SKIP]
    return list(dict.fromkeys(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in out))


def build(db: sqlite3.Connection, items: list[dict]) -> dict:
    """What can be found, and the text it is found by. Made once for all searches until the catalogue changes."""
    roots = sorted((paths.text(r[0]) for r in db.execute("SELECT path FROM roots")), key=len)
    folders = {}
    for row in db.execute("SELECT dir_id, path FROM directories"):
        path = paths.text(row["path"])
        inside = next((r for r in roots if paths.contains(r, path)), "")
        # Above the added folder, every file has the same names. They would match every search.
        folders[row["dir_id"]] = plain(paths.show(path)[len(paths.show(inside)):])
    places: dict[int, dict] = {}
    for row in db.execute("SELECT content_id, dir_id, path FROM locations WHERE state='present' AND content_id IS NOT NULL "
                          "AND kind IN ('photo','raw','video','audio') ORDER BY path"):
        known = places.setdefault(row["content_id"], {"path": row["path"], "folders": set(), "names": set()})
        known["folders"].add(folders.get(row["dir_id"], ""))
        known["names"].add(plain(paths.show(row["path"].replace(b"\\", b"/").rsplit(b"/", 1)[-1])))
    entries = {}
    for item in items:
        place = places.get(item["content_id"])
        if place is None:
            continue
        taken = item["taken"]
        folder = " / ".join(sorted(place["folders"]))
        about = [*sorted(place["names"]), plain(item["event"]), plain(item["camera"]), KINDS[item["kind"]],
                 f"{taken:%Y} {plain(f'{taken:%B %b %d}')}" if taken else ""]
        entries[item["content_id"]] = {
            "content_id": item["content_id"], "path": paths.show(place["path"]), "kind": item["kind"], "size": item["size"],
            "camera": item["camera"], "taken": taken and taken.isoformat(), "year": taken and str(taken.year),
            "event": item["event"], "copies": item["copies"], "_folder": f" {folder} ", "_text": f" {folder} / {' / '.join(about)} "}
    marked: dict[int, list[str]] = defaultdict(list)
    for row in db.execute("SELECT clip_id, label FROM clip_labels ORDER BY label"):
        marked[row["clip_id"]].append(row["label"])
    found = [{"clip_id": r["clip_id"], "content_id": r["content_id"], "start": r["start_us"] / clips.MICRO,
              "end": r["end_us"] / clips.MICRO, "labels": marked[r["clip_id"]], "note": r["note"],
              "_text": f" {plain(' / '.join([*marked[r['clip_id']], r['note']]))} "}
             for r in db.execute("SELECT * FROM clips ORDER BY content_id, start_us")]
    return {"entries": entries, "clips": found}


def _match(text: str, wanted: list[str]) -> frozenset[str]:
    return frozenset(w for w in wanted if f" {w}" in text)


def allowed(index: dict, kind: str = "", camera: str = "", year: str = "", folder: str = "") -> set[int] | None:
    """The files that pass the filters. None if there is no filter."""
    parts = words(folder)
    if not (kind or camera or year or parts):
        return None
    return {i for i, e in index["entries"].items() if (not kind or e["kind"] == kind or kind == "photo" and e["kind"] == "raw")
            and (not camera or e["camera"] == camera) and (not year or e["year"] == year)
            and len(_match(e["_folder"], parts)) == len(parts)}


def show(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def search(index: dict, text: str, only: set[int] | None = None, limit: int = 60) -> dict:
    """Files and clips with all of the words. If there are none, those with most of them."""
    wanted, entries = words(text), index["entries"]
    if not wanted and only is None:
        return {"words": [], "missing": [], "clips": [], "files": [], "total": 0}
    pool = entries.values() if only is None else (entries[i] for i in only)
    hits = [(found, e) for e in pool if (found := _match(e["_text"], wanted)) or not wanted]
    marks = [(found, c) for c in index["clips"] if c["content_id"] in entries and (only is None or c["content_id"] in only)
             # The clip itself must match. Otherwise a folder name would bring up every clip in it.
             and (_match(c["_text"], wanted) or not wanted)
             and ((found := _match(c["_text"] + entries[c["content_id"]]["_text"], wanted)) or not wanted)]
    most = max((len(found) for found, _ in (*hits, *marks)), default=0)
    hits, marks = [h for h in hits if len(h[0]) == most], [m for m in marks if len(m[0]) == most]
    seen = frozenset().union(*(found for found, _ in (*hits, *marks)))
    hits.sort(key=lambda h: h[1]["path"])
    hits.sort(key=lambda h: h[1]["taken"] or "", reverse=True)
    return {"words": wanted, "missing": [w for w in wanted if w not in seen],
            "partial": bool(wanted) and most < len(wanted),
            "clips": [{**show(c), "file": show(entries[c["content_id"]])} for _, c in marks[:limit]],
            "files": [show(e) for _, e in hits[:limit]], "total": len(hits)}


def options(index: dict) -> dict:
    entries = index["entries"].values()
    return {"cameras": sorted({e["camera"] for e in entries}), "years": sorted({e["year"] for e in entries if e["year"]}, reverse=True)}
