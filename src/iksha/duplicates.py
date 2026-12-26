"""Build duplicate groups, estimate excess bytes and store review decisions. Never touches the sources."""

from __future__ import annotations

import csv
import hashlib
import heapq
import io
import os
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator

from . import paths, report
from .companions import MULTIPART
from .content import components, may_match, scope_filter, unread
from .db import transaction
from .enumerate import LocalFiles, signature


def _availability(files: LocalFiles, row: sqlite3.Row, allowed: bool) -> tuple[str, str]:
    """Whether a copy is reachable now, without reading its content, and otherwise the reason."""
    if not allowed:
        return "not-checked", ""
    if row["state"] == "missing":
        return "missing", "missing"
    try:
        info = files.lstat(paths.text(row["path"]))
    except OSError as error:
        # Windows also reports an unknown server as a file that was not found.
        gone = isinstance(error, FileNotFoundError) and getattr(error, "winerror", None) in (None, 2, 3)
        return "unavailable", "gone" if gone else "unreachable"
    if signature(info) == (row["size"], row["mtime_ns"], row["ctime_ns"]):
        return "available", ""
    if (info.st_size, info.st_mtime_ns) != (row["size"], row["mtime_ns"]):
        return "changed", "changed"
    # Windows gives no change time if the file could not be opened for a moment.
    return ("changed", "touched") if info.st_ctime_ns else ("unavailable", "unreachable")


# Why an identical copy is not part of the potential excess. The order is the order of the list.
NOT_COUNTED = {
    "set": "belongs to a photo or recording whose files were all copied together",
    "companions": "has companion files, such as RAW or a sidecar, that were not all copied with it",
    "multipart": "part of a recording in several files, which may be incomplete",
    "nearby": "may belong to a RAW or JPEG file in a nearby folder",
    "sidecar": "sidecar file",
    "protected": "one of the copies is in a folder that you protected",
    "linked": "the same file under several names",
    "kept": "chosen by you to keep",
    "unknown": "its folder was not listed completely",
    "missing": "a copy was no longer there at the last scan",
    "gone": "a copy is not at its place now: moved, deleted, or the drive is disconnected",
    "unreachable": "a copy cannot be reached now",
    "changed": "a copy has a new size or date since the last scan",
    "touched": "a copy has the same size and date, but the drive reports a change, such as new permissions",
    "not compared": "same fingerprint, but not compared yet",
}
_REASON = {"has companion files": "companions", "multipart recording: completeness unknown": "multipart",
           "may belong to a RAW or JPEG file in a nearby folder": "nearby", "sidecar": "sidecar"}


def _category(reason: str) -> str:
    return ("protected" if reason.startswith("protected") else "linked" if reason.startswith(("linked", "alias"))
            else _REASON.get(reason, "unknown"))


def _whole_set(db: sqlite3.Connection, row: sqlite3.Row, known: dict) -> frozenset | None:
    """Everything that belongs to one photo or recording, as contents that are confirmed to be equal.

    Two folders with the same value hold the same complete set. None if one of the files was never compared.
    """
    place = (row["dir_id"], row["group_key"])
    if place not in known:
        parts = []
        for other in db.execute("SELECT * FROM locations WHERE dir_id=? AND group_key=? AND state<>'missing'", place):
            linked = components(db, other["content_id"]) if other["content_id"] is not None else {}
            if list(linked.values()).count(linked.get(other["location_id"])) < 2:
                parts = None
                break
            parts.append((other["content_id"], linked[other["location_id"]]))
        known[place] = frozenset(parts) if parts else None
    return known[place]


def _left_out(confirmed: list[list[dict]], members: list[dict], removable: int, status: str, sets: dict) -> Counter:
    """How many copies are not part of the excess, by the first reason that applies.

    Copies that are not reachable as they were are listed as well, although they do not count as identical now.
    """
    out = Counter()
    rest = sum(len(copies) - 1 for copies in confirmed) - removable
    for copies in confirmed:
        blocked = [m for m in copies if m["excluded_because"]]
        # Two copies next to each other belong to the same set, so places are counted and not files.
        same = Counter(whole for whole, _ in {(m["_set"], m["_place"]) for m in blocked if m["_set"]})
        whole = min(rest, sum(n - 1 for n in same.values()))
        out["set"] += whole
        rest -= whole
        others = sorted((_category(m["excluded_because"]) for m in blocked), key=list(NOT_COUNTED).index)[whole:]
        for category in others[:min(rest, len(copies) - 1 - whole)]:
            out[category] += 1
            rest -= 1
    out["kept"] += rest
    out.update(m["_why"] for m in members if m["_why"])
    if status == "same-digest":
        out["not compared"] += len(sets) - 1
    return +out


def _exclusion(db: sqlite3.Connection, row: sqlite3.Row, protected: list[sqlite3.Row]) -> str | None:
    """Why this copy must not count as removable on its own."""
    for rule in protected:
        if paths.contains(paths.text(rule["path"]), paths.text(row["path"])):
            return f"protected: {rule['reason']}"
    if row["nlink"] > 1:
        return "linked: the same file has several names"
    if row["group_key"] is None:
        return "companions unknown until the next scan"
    if row["group_key"].startswith(MULTIPART):
        return "multipart recording: completeness unknown"
    if row["kind"] == "sidecar":
        return "sidecar"
    companions = db.execute(
        "SELECT count(*) FROM locations WHERE dir_id=? AND group_key=?", (row["dir_id"], row["group_key"])
    ).fetchone()[0]
    if companions > 1:
        return "has companion files"
    folder = db.execute("SELECT * FROM directories WHERE dir_id=?", (row["dir_id"],)).fetchone()
    if folder["state"] != "complete":
        return "folder listing is incomplete"
    other = {"raw": "photo", "photo": "raw"}.get(row["kind"])
    # Many people keep RAW and JPEG files in folders next to or inside each other.
    if other and db.execute(
        "SELECT EXISTS(SELECT 1 FROM directories d JOIN locations l ON l.dir_id=d.dir_id AND l.group_key=? AND l.kind=? "
        "WHERE d.parent_id=? OR d.dir_id=? OR d.parent_id=?)",
        (row["group_key"], other, folder["parent_id"], folder["parent_id"], folder["dir_id"])).fetchone()[0]:
        return "may belong to a RAW or JPEG file in a nearby folder"
    return None


def _group(db: sqlite3.Connection, content: sqlite3.Row, folders, files: LocalFiles, protected, places: dict, mains: list[str]) -> dict:
    rows = db.execute("SELECT * FROM locations WHERE content_id=? ORDER BY path", (content["content_id"],)).fetchall()
    linked = components(db, content["content_id"])
    decided = {r["location_id"]: r for r in db.execute(
        "SELECT * FROM decisions WHERE content_id=?", (content["content_id"],))}
    members, first_name = [], {}
    for row in rows:
        path = paths.text(row["path"])
        allowed = not folders or any(paths.contains(folder, path) for folder in folders)
        available, why = _availability(files, row, allowed)
        identity = (row["dev"], row["ino"])
        alias = None
        if available == "available" and row["ino"] != "0":
            alias = first_name.setdefault(identity, row["path"])
            alias = None if alias == row["path"] else paths.show(alias)
        compared = db.execute(
            "SELECT max(compared_at) FROM comparisons WHERE first_id=? OR second_id=?", (row["location_id"],) * 2
        ).fetchone()[0]
        excluded = _exclusion(db, row, protected)
        members.append({
            "_main": next((i for i, main in enumerate(mains) if paths.contains(main, path)), len(mains)),
            "_text": path, "_why": why, "_place": (row["dir_id"], row["group_key"]),
            "_set": _whole_set(db, row, places) if excluded == "has companion files" else None,
            "location_id": row["location_id"], "path": paths.show(row["path"]), "kind": row["kind"],
            "availability": available, "alias_of": alias, "excluded_because": excluded,
            "digest_read_at": report.when(row["content_read_at"]), "compared_at": report.when(compared),
            "last_seen_at": report.when(row["last_seen_at"]), "kept": row["location_id"] in decided, "_verified": linked[row["location_id"]],
            "_first_seen": row["first_seen_at"], "_mtime": row["mtime_ns"],
        })

    # Independent copies that are reachable now, collected by byte-verified set.
    sets: dict[int, list[dict]] = {}
    aliased = {m["alias_of"] for m in members if m["alias_of"]}
    for member in members:
        if member["path"] in aliased or member["alias_of"]:
            member["excluded_because"] = member["excluded_because"] or "alias of the same file"
        if member["availability"] == "available" and not member["alias_of"]:
            sets.setdefault(member["_verified"], []).append(member)
    confirmed = [copies for copies in sets.values() if len(copies) > 1]
    decision = decided.get(0)
    # New copies since the decision may change the owner's mind, so the group is counted again.
    outdated = decision is not None and decision["known_copies"] != len(rows)
    keepers = [_keeper(copies) for copies in confirmed]
    extras, shared = [], []
    removable, dismissed = 0, decision is not None and decision["decision"] == "dismiss" and not outdated
    if not dismissed:
        for copies, (keeper, _) in zip(confirmed, keepers, strict=True):
            countable = [m for m in copies if not m["excluded_because"]]
            number = max(0, min(len(countable) - 1, sum(not m["kept"] for m in countable)))
            removable += number
            if number:
                shared.append([m["_text"] for m in countable])
            # The copy to keep is never among the extra ones. Those from the least important folder come first.
            rest = sorted((m for m in countable if not m["kept"] and m is not keeper), key=lambda m: -m["_main"])
            extras += [{"path": m["path"], "keep": keeper["path"], "size": content["size"],
                        "decided": keeper["kept"] or keeper["_main"] < m["_main"]} for m in rest[:number]]

    independent = sum(map(len, sets.values()))
    if confirmed:
        status = "confirmed"
    elif independent > 1:
        status = "same-digest"
    elif any(m["availability"] == "not-checked" for m in members):
        status = "historical"
    elif any(m["alias_of"] for m in members):
        status = "aliases-only"
    else:
        status = "single-available-copy"
    keeper = None
    if confirmed:
        best, why = keepers[confirmed.index(max(confirmed, key=len))]
        keeper = {"path": best["path"], "reason": why}
    left_out = Counter() if dismissed else _left_out(confirmed, members, removable, status, sets)
    for member in members:
        member["confirmed"] = any(member in copies for copies in confirmed)
        for private in ("_verified", "_first_seen", "_mtime", "_set", "_place", "_why", "_main", "_text"):
            del member[private]
    return {
        "content_id": content["content_id"], "digest": content["digest"].hex(), "algorithm": content["algorithm"],
        "size": content["size"], "status": status, "method": "byte comparison" if confirmed else "full digest",
        "excess_copies": removable, "excess_bytes": removable * content["size"],
        "identical_copies": 0 if dismissed else sum(len(copies) - 1 for copies in confirmed),
        "extras": extras, "_shared": shared, "not_counted": dict(left_out), "suggested_keeper": keeper, "members": members,
        "decision": decision and {"value": decision["decision"], "outdated": outdated,
                                  "decided_at": report.when(decision["decided_at"])},
    }


def _keeper(copies: list[dict]) -> tuple[dict, str]:
    """The copy to keep, and why. There is exactly one for each set of equal copies."""
    def rank(member: dict):
        reason = member["excluded_because"] or ""
        return (not reason.startswith("protected"), member["_main"], not reason, member["_mtime"], member["_first_seen"], member["path"])

    best = min(copies, key=rank)
    if kept := [m for m in copies if m["kept"]]:
        return kept[0], "chosen by you"
    reason = best["excluded_because"] or ""
    if not reason.startswith("protected") and best["_main"] < max(m["_main"] for m in copies):
        why = "in a main folder"
    elif reason:
        why = reason
    elif len({m["_mtime"] for m in copies}) > 1:
        why = "oldest modification time"
    else:
        why = "seen first, then by path"
    return best, why


def _sides(a: str, b: str, roots: list[str]) -> tuple[str, str] | None:
    """The two folders in which the places of two copies first differ. None if they are in the same folder."""
    root = next((r for r in roots if paths.contains(r, a) and paths.contains(r, b)), None)
    if root is None:
        first, second = (next((r for r in roots if paths.contains(r, p)), os.path.dirname(p)) for p in (a, b))
        return first, second
    one, two = (p[len(root):].strip(os.sep).split(os.sep)[:-1] for p in (a, b))
    if one == two:
        return None
    same = 0
    while same < min(len(one), len(two)) and one[same] == two[same]:
        same += 1
    return os.path.join(root, *one[:same + 1]), os.path.join(root, *two[:same + 1])


class _Pairs:
    """Which folders hold copies of the same files, so that one choice can settle many groups."""

    def __init__(self, db: sqlite3.Connection, mains: list[str]):
        self.db, self.mains = db, mains
        self.roots = sorted((paths.text(r[0]) for r in db.execute("SELECT path FROM roots")), key=len)
        self.files, self.bytes = Counter(), Counter()

    def add(self, group: dict) -> None:
        found = set()
        for places in group["_shared"]:
            for i, a in enumerate(places[:20]):  # A file with even more copies says little about folders.
                found.update(tuple(sorted(s)) for b in places[i + 1:20] if (s := _sides(a, b, self.roots)))
        self.files.update(found)
        for pair in found:
            self.bytes[pair] += group["size"]

    def _folder(self, path: str) -> dict:
        row = self.db.execute("SELECT dir_id FROM directories WHERE path=?", (paths.key(path),)).fetchone()
        inside = [r for r in self.roots if paths.contains(r, path) and r != path]
        name = path[len(inside[0]):].strip(os.sep) if len(self.roots) == 1 and inside else path
        return {"dir_id": row and row[0], "path": paths.show(path), "name": paths.show(name), "main": self.rank(path)}

    def rank(self, path: str) -> int | None:
        return next((i + 1 for i, main in enumerate(self.mains) if paths.contains(main, path)), None)

    def show(self, limit: int = 30) -> list[dict]:
        top = sorted(self.files, key=lambda pair: (-self.bytes[pair], pair))[:limit]
        return [{"folders": [self._folder(p) for p in pair], "files": self.files[pair], "bytes": self.bytes[pair]} for pair in top]


def groups(db: sqlite3.Connection, folders: list[str] | None = None, files: LocalFiles | None = None) -> Iterator[dict]:
    """Each content that has more than one known location, as one group."""
    files = files or LocalFiles()
    protected = db.execute("SELECT * FROM protections ORDER BY path").fetchall()
    where, values = scope_filter(folders)
    wanted = db.execute(
        f"SELECT * FROM contents WHERE size>0 AND content_id IN (SELECT content_id FROM locations WHERE {where}) "
        "AND (SELECT count(*) FROM locations l WHERE l.content_id=contents.content_id)>1", values).fetchall()
    places: dict = {}
    mains = _mains(db)
    for content in wanted:
        yield _group(db, content, folders, files, protected, places, mains)


def unresolved(db: sqlite3.Connection, folders: list[str] | None = None, limit: int = 100) -> dict:
    """Files that share a size with another file but have no usable digest."""
    where, values = scope_filter(folders, "a.path")
    condition = (
        "FROM locations a WHERE a.state='present' AND a.size>0 AND "
        f"{unread('a')} AND {may_match('a')} AND {where}")
    # A file here may match one elsewhere that was never read.
    other = db.execute(
        "SELECT count(*) FROM locations b WHERE b.state='present' AND b.size>0 "
        f"AND {scope_filter(None, 'b.path')[0]} AND {unread('b')} AND {may_match('b')} AND NOT {scope_filter(folders, 'b.path')[0]} "
        f"AND EXISTS(SELECT 1 FROM locations a WHERE a.size=b.size AND {where})", (*values, *values),
    ).fetchone()[0] if folders else 0
    return {
        "count": db.execute(f"SELECT count(*) {condition}", values).fetchone()[0],
        "unread_elsewhere": other,
        "items": [{"path": paths.show(r["path"]), "size": r["size"], "reason": r["read_error"] or "not read yet"}
                  for r in db.execute(f"SELECT a.* {condition} ORDER BY a.path LIMIT ?", (*values, limit))],
    }


def _mains(db: sqlite3.Connection) -> list[str]:
    return [paths.text(r[0]) for r in db.execute("SELECT path FROM main_folders ORDER BY position")]


def main_folders(db: sqlite3.Connection) -> list[dict]:
    return [{"id": _path_id(paths.key(p)), "path": paths.show(p)} for p in _mains(db)]


def add_main(db: sqlite3.Connection, dir_id: int) -> None:
    """Prefer copies in this folder. Folders that were added before it come first."""
    with transaction(db):
        row = db.execute("SELECT path FROM directories WHERE dir_id=?", (dir_id,)).fetchone()
        if row is None:
            raise LookupError("no such folder")
        db.execute("INSERT OR IGNORE INTO main_folders SELECT ?, coalesce(max(position),0)+1 FROM main_folders", (row["path"],))


def remove_main(db: sqlite3.Connection, folder: object) -> None:
    for row in db.execute("SELECT path FROM main_folders").fetchall():
        if _path_id(row["path"]) == folder:
            db.execute("DELETE FROM main_folders WHERE path=?", (row["path"],))
            return
    raise LookupError("this folder is no longer a main folder")


def extra_copies(db: sqlite3.Connection, files: LocalFiles | None = None) -> str:
    """A table for a spreadsheet: extra copies for which the owner has decided what to keep."""
    out = io.StringIO()
    table = csv.writer(out)
    table.writerow(["Extra copy", "Identical copy to keep", "Bytes"])
    rows = [(e["path"], e["keep"], e["size"]) for g in groups(db, files=files) for e in g["extras"] if e["decided"]]
    table.writerows(sorted(rows))
    return out.getvalue()


def _path_id(path: bytes) -> str:
    return hashlib.sha256(path).hexdigest()[:16]


def protections(db: sqlite3.Connection) -> list[dict]:
    """Protected folders. The page names them by ID, so that no request has to contain a path."""
    return [{"id": _path_id(r["path"]), "path": paths.show(r["path"]), "reason": r["reason"]}
            for r in db.execute("SELECT * FROM protections ORDER BY path")]


def unprotect(db: sqlite3.Connection, protection: object) -> None:
    for row in db.execute("SELECT path FROM protections").fetchall():
        if _path_id(row["path"]) == protection:
            db.execute("DELETE FROM protections WHERE path=?", (row["path"],))
            return
    raise LookupError("this folder is no longer protected")


def decide(db: sqlite3.Connection, content_id: int, decision: str | None, location_id: int = 0, now=time.time) -> None:
    """Store or clear a decision about a group, or about keeping one copy."""
    with transaction(db):
        copies = [r[0] for r in db.execute("SELECT location_id FROM locations WHERE content_id=?", (content_id,))]
        if not copies or (location_id and location_id not in copies):
            raise LookupError("this duplicate group has changed; reload the list")
        if decision is None:
            db.execute("DELETE FROM decisions WHERE content_id=? AND location_id=?", (content_id, location_id))
        else:
            db.execute("INSERT OR REPLACE INTO decisions VALUES(?,?,?,?,?)",
                       (content_id, location_id, decision, len(copies), now()))


VIEWS = {
    "all": lambda g: True,
    "open": lambda g: g["decision"] is None or g["decision"]["outdated"],
    "revisit": lambda g: g["decision"] is not None and g["decision"]["value"] == "revisit",
    "dismissed": lambda g: g["decision"] is not None and g["decision"]["value"] == "dismiss",
}


def summary(db: sqlite3.Connection, folders: list[str] | None = None, files: LocalFiles | None = None,
            limit: int = 100, view: str = "all") -> dict:
    """Groups ranked by excess bytes, with totals over all groups."""
    totals, statuses = Counter(excess_bytes=0, excess_copies=0, groups_total=0, identical_copies=0, identical_bytes=0,
                               decided_copies=0, decided_bytes=0), Counter()
    pairs = _Pairs(db, _mains(db))
    copies, size = Counter(), Counter()

    def counted():
        for number, group in enumerate(groups(db, folders, files)):
            totals["groups_total"] += 1
            totals["excess_bytes"] += group["excess_bytes"]
            totals["excess_copies"] += group["excess_copies"]
            totals["identical_copies"] += group["identical_copies"]
            totals["identical_bytes"] += group["identical_copies"] * group["size"]
            decided = sum(e["decided"] for e in group["extras"])
            totals["decided_copies"] += decided
            totals["decided_bytes"] += decided * group["size"]
            pairs.add(group)
            del group["_shared"]
            for reason, number_of in group["not_counted"].items():
                copies[reason] += number_of
                size[reason] += number_of * group["size"]
            statuses[group["status"]] += 1
            if VIEWS[view](group):
                yield (group["excess_bytes"], group["size"], -number), group

    top = [group for _, group in heapq.nlargest(max(limit, 1), counted(), key=lambda item: item[0])]
    return {
        "schema": report.SCHEMA,
        "folders": [paths.show(os.fspath(f)) for f in folders or []],
        **totals, "statuses": dict(sorted(statuses.items())),
        "not_counted": [{"reason": r, "text": text, "copies": copies[r], "bytes": size[r]}
                        for r, text in NOT_COUNTED.items() if copies[r]],
        "protections": protections(db), "main_folders": main_folders(db), "shared_folders": pairs.show(),
        "away": sum(copies[r] for r in ("missing", "gone", "unreachable", "changed", "touched")),
        "note": "Logical estimate. Snapshots, shared blocks and compression can change what is physically recovered.",
        "groups": top[:limit], "unresolved": unresolved(db, folders),
    }
