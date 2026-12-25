"""Build duplicate groups, estimate excess bytes and store review decisions. Never touches the sources."""

from __future__ import annotations

import heapq
import os
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator

from . import paths, report
from .companions import MULTIPART
from .content import components, scope_filter
from .db import transaction
from .enumerate import LocalFiles, signature


def _availability(files: LocalFiles, row: sqlite3.Row, allowed: bool) -> str:
    """Check whether a copy is reachable now, without reading its content."""
    if not allowed:
        return "not-checked"
    if row["state"] == "missing":
        return "missing"
    try:
        info = files.lstat(paths.text(row["path"]))
    except FileNotFoundError:
        return "unavailable"
    except OSError:
        return "unavailable"
    return "available" if signature(info) == (row["size"], row["mtime_ns"], row["ctime_ns"]) else "changed"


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


def _group(db: sqlite3.Connection, content: sqlite3.Row, folders, files: LocalFiles, protected) -> dict:
    rows = db.execute("SELECT * FROM locations WHERE content_id=? ORDER BY path", (content["content_id"],)).fetchall()
    linked = components(db, content["content_id"])
    decided = {r["location_id"]: r for r in db.execute(
        "SELECT * FROM decisions WHERE content_id=?", (content["content_id"],))}
    members, first_name = [], {}
    for row in rows:
        path = paths.text(row["path"])
        allowed = not folders or any(paths.contains(folder, path) for folder in folders)
        available = _availability(files, row, allowed)
        identity = (row["dev"], row["ino"])
        alias = None
        if available == "available" and row["ino"] != "0":
            alias = first_name.setdefault(identity, row["path"])
            alias = None if alias == row["path"] else paths.show(alias)
        compared = db.execute(
            "SELECT max(compared_at) FROM comparisons WHERE first_id=? OR second_id=?", (row["location_id"],) * 2
        ).fetchone()[0]
        members.append({
            "location_id": row["location_id"], "path": paths.show(row["path"]), "kind": row["kind"],
            "availability": available, "alias_of": alias, "excluded_because": _exclusion(db, row, protected),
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
    removable = 0
    if decision is None or decision["decision"] != "dismiss" or outdated:
        for copies in confirmed:
            countable = [m for m in copies if not m["excluded_because"]]
            removable += max(0, min(len(countable) - 1, sum(not m["kept"] for m in countable)))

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
    keeper = _keeper(max(confirmed, key=len)) if confirmed else None
    for member in members:
        member["confirmed"] = any(member in copies for copies in confirmed)
        for private in ("_verified", "_first_seen", "_mtime"):
            del member[private]
    return {
        "content_id": content["content_id"], "digest": content["digest"].hex(), "algorithm": content["algorithm"],
        "size": content["size"], "status": status, "method": "byte comparison" if confirmed else "full digest",
        "excess_copies": removable, "excess_bytes": removable * content["size"],
        "suggested_keeper": keeper, "members": members,
        "decision": decision and {"value": decision["decision"], "outdated": outdated,
                                  "decided_at": report.when(decision["decided_at"])},
    }


def _keeper(copies: list[dict]) -> dict:
    def rank(member: dict):
        reason = member["excluded_because"] or ""
        return (not reason.startswith("protected"), not reason, member["_mtime"], member["_first_seen"], member["path"])

    best = min(copies, key=rank)
    if kept := [m for m in copies if m["kept"]]:
        return {"path": kept[0]["path"], "reason": "chosen by you"}
    if best["excluded_because"]:
        why = best["excluded_because"]
    elif len({m["_mtime"] for m in copies}) > 1:
        why = "oldest modification time"
    else:
        why = "seen first, then by path"
    return {"path": best["path"], "reason": why}


def groups(db: sqlite3.Connection, folders: list[str] | None = None, files: LocalFiles | None = None) -> Iterator[dict]:
    """Each content that has more than one known location, as one group."""
    files = files or LocalFiles()
    protected = db.execute("SELECT * FROM protections ORDER BY path").fetchall()
    where, values = scope_filter(folders)
    wanted = db.execute(
        f"SELECT * FROM contents WHERE size>0 AND content_id IN (SELECT content_id FROM locations WHERE {where}) "
        "AND (SELECT count(*) FROM locations l WHERE l.content_id=contents.content_id)>1", values).fetchall()
    for content in wanted:
        yield _group(db, content, folders, files, protected)


def unresolved(db: sqlite3.Connection, folders: list[str] | None = None, limit: int = 100) -> dict:
    """Files that share a size with another file but have no usable digest."""
    where, values = scope_filter(folders, "a.path")
    condition = (
        "FROM locations a WHERE a.state='present' AND a.size>0 AND a.content_id IS NULL AND "
        f"(SELECT count(*) FROM (SELECT 1 FROM locations o WHERE o.size=a.size LIMIT 2))=2 AND {where}")
    # A file here may match one elsewhere that was never read.
    other = db.execute(
        "SELECT count(*) FROM locations b WHERE b.state='present' AND b.size>0 AND b.content_id IS NULL "
        f"AND NOT {scope_filter(folders, 'b.path')[0]} "
        f"AND EXISTS(SELECT 1 FROM locations a WHERE a.size=b.size AND {where})", (*values, *values),
    ).fetchone()[0] if folders else 0
    return {
        "count": db.execute(f"SELECT count(*) {condition}", values).fetchone()[0],
        "unread_elsewhere": other,
        "items": [{"path": paths.show(r["path"]), "size": r["size"], "reason": r["read_error"] or "not read yet"}
                  for r in db.execute(f"SELECT a.* {condition} ORDER BY a.path LIMIT ?", (*values, limit))],
    }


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
    totals, statuses = Counter(excess_bytes=0, excess_copies=0, groups_total=0), Counter()

    def counted():
        for number, group in enumerate(groups(db, folders, files)):
            totals["groups_total"] += 1
            totals["excess_bytes"] += group["excess_bytes"]
            totals["excess_copies"] += group["excess_copies"]
            statuses[group["status"]] += 1
            if VIEWS[view](group):
                yield (group["excess_bytes"], group["size"], -number), group

    top = [group for _, group in heapq.nlargest(limit, counted(), key=lambda item: item[0])]
    return {
        "schema": report.SCHEMA,
        "folders": [paths.show(os.fspath(f)) for f in folders or []],
        **totals, "statuses": dict(sorted(statuses.items())),
        "note": "Logical estimate. Snapshots, shared blocks and compression can change what is physically recovered.",
        "groups": top, "unresolved": unresolved(db, folders),
    }
