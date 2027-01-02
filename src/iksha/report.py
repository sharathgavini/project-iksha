"""Read-only summaries of the catalogue with stable field names."""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from itertools import groupby

from . import paths
from .media import DATE_STAGES, STAGES
from .stages import outstanding, waiting

SCHEMA = 1


def when(stamp: float | None) -> str | None:
    return None if stamp is None else datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")


def inventory(db: sqlite3.Connection) -> dict:
    kinds = {
        row["kind"]: {"files": row["files"], "bytes": row["bytes"]}
        for row in db.execute(
            "SELECT kind, count(*) files, sum(size) bytes FROM locations "
            "WHERE state='present' GROUP BY kind ORDER BY kind"
        )
    }
    return {
        "files": sum(k["files"] for k in kinds.values()),
        "logical_bytes": sum(k["bytes"] for k in kinds.values()),
        "kinds": kinds,
        "missing_files": db.execute("SELECT count(*) FROM locations WHERE state='missing'").fetchone()[0],
    }


def scan(db: sqlite3.Connection, scan_id: int, limit: int = 100) -> dict:
    row = db.execute("SELECT * FROM scans WHERE scan_id=?", (scan_id,)).fetchone()
    if row is None:
        raise LookupError(f"no scan {scan_id}")
    issues = [
        {"path": paths.show(i["path"]), "code": i["code"], "severity": i["severity"], "detail": i["detail"]}
        for i in db.execute(
            "SELECT * FROM scan_issues WHERE scan_id=? ORDER BY severity, path LIMIT ?", (scan_id, limit)
        )
    ]
    counts = {
        i["severity"]: i["n"]
        for i in db.execute(
            "SELECT severity, count(*) n FROM scan_issues WHERE scan_id=? GROUP BY severity", (scan_id,)
        )
    }
    return {
        "scan_id": scan_id,
        "status": row["status"],
        "scopes": [
            {"path": paths.show(s["path"]), "role": s["role"], "recursive": bool(s["recursive"]),
             "status": s["status"], "files": s["files"], "logical_bytes": s["bytes"]}
            for s in _scopes(db, scan_id)
        ],
        "errors": counts.get("error", 0),
        "skipped": counts.get("skip", 0),
        "issues": issues,
    }


def summary(db: sqlite3.Connection) -> dict:
    last = db.execute("SELECT max(scan_id) FROM scans").fetchone()[0]
    return {
        "schema": SCHEMA,
        "inventory": inventory(db),
        "last_scan": scan(db, last) if last else None,
        "changes": changes(db, last) if last else None,
    }


def _scopes(db: sqlite3.Connection, scan_id: int):
    """Selections with their own current totals, even where they overlap."""
    for row in db.execute("SELECT * FROM scan_scopes WHERE scan_id=? ORDER BY role, path", (scan_id,)).fetchall():
        if row["recursive"]:
            where, values = "path>=? AND path<?", paths.prefix_range(paths.text(row["path"]))
        else:
            where, values = "dir_id=(SELECT dir_id FROM directories WHERE path=?)", (row["path"],)
        total = db.execute(
            f"SELECT count(*), coalesce(sum(size),0) FROM locations WHERE state='present' AND {where}", values
        ).fetchone()
        yield {**dict(row), "files": total[0], "bytes": total[1]}


def scans(db: sqlite3.Connection, limit: int = 50) -> dict:
    rows = db.execute("SELECT * FROM scans ORDER BY scan_id DESC LIMIT ?", (limit,)).fetchall()
    return {
        "schema": SCHEMA,
        "scans": [
            {
                "scan_id": row["scan_id"], "status": row["status"],
                "started_at": when(row["created_at"]), "finished_at": when(row["finished_at"]),
                "folders_done": db.execute(
                    "SELECT count(*) FROM scan_dirs WHERE scan_id=? AND state='done'", (row["scan_id"],)
                ).fetchone()[0],
                "folders_waiting": db.execute(
                    "SELECT count(*) FROM scan_dirs WHERE scan_id=? AND state<>'done'", (row["scan_id"],)
                ).fetchone()[0],
                "scopes": [paths.show(s[0]) for s in db.execute(
                    "SELECT DISTINCT path FROM scan_scopes WHERE scan_id=? ORDER BY path", (row["scan_id"],))],
            }
            for row in rows
        ],
    }


def _net_change(steps: list[sqlite3.Row]) -> str | None:
    """Collapse one path's changes over several scans into a single before-and-after result."""
    kinds = [step["change"] for step in steps]
    existed, exists = kinds[0] not in ("added", "reappeared"), kinds[-1] != "missing"
    if existed and exists:
        same_size = steps[0]["old_size"] == steps[-1]["new_size"]
        return "metadata" if set(kinds) == {"metadata"} and same_size else "modified"
    if exists:
        return kinds[0]
    return "missing" if existed else None


def changes(db: sqlite3.Connection, scan_id: int, limit: int = 100) -> dict:
    """Differences since the last complete scan of the same folder with the same settings."""
    out = []
    for scope in db.execute(
        "SELECT p.path, p.recursive, s.excludes FROM scan_scopes p JOIN scans s USING(scan_id) "
        "WHERE scan_id=? GROUP BY p.path ORDER BY p.path", (scan_id,),
    ).fetchall():
        previous = db.execute(
            "SELECT max(scan_id) FROM scan_scopes p JOIN scans s USING(scan_id) WHERE scan_id<? AND p.path=? "
            "AND p.recursive=? AND p.status='complete' AND s.excludes=?",
            (scan_id, scope["path"], scope["recursive"], scope["excludes"]),
        ).fetchone()[0]
        counts, items = Counter(), []
        rows = db.execute(
            "SELECT * FROM scan_changes WHERE scan_id>? AND scan_id<=? AND path>=? AND path<? ORDER BY path, scan_id",
            (previous or 0, scan_id, *paths.prefix_range(paths.text(scope["path"]))),
        )
        for raw, steps in groupby(rows, key=lambda r: r["path"]):
            if not scope["recursive"] and os.path.dirname(raw) != scope["path"]:
                continue
            if change := _net_change(list(steps)):
                counts[change] += 1
                if len(items) < limit:
                    items.append({"path": paths.show(raw), "change": change})
        out.append({"path": paths.show(scope["path"]), "compared_with_scan": previous,
                    "counts": dict(sorted(counts.items())), "items": items})
    return {"scan_id": scan_id, "scopes": out}


def _folder(db: sqlite3.Connection, raw: bytes, stages: bool = True) -> dict:
    below = paths.prefix_range(paths.text(raw))
    files = db.execute(
        "SELECT count(*) FILTER(WHERE state='present') files, "
        "coalesce(sum(size) FILTER(WHERE state='present'),0) bytes, "
        "count(*) FILTER(WHERE state='missing') missing FROM locations WHERE path>=? AND path<?", below,
    ).fetchone()
    own = db.execute("SELECT * FROM directories WHERE path=?", (raw,)).fetchone()
    tree = db.execute(
        "SELECT count(*) total, count(*) FILTER(WHERE state='complete') complete, max(last_attempt_at) attempt, "
        "min(last_complete_at) oldest FROM directories "
        "WHERE state<>'missing' AND (path=? OR (path>=? AND path<?))", (raw, *below),
    ).fetchone()
    active = db.execute(
        "SELECT s.status FROM scans s WHERE s.status IN ('pending','running','paused') AND EXISTS("
        "SELECT 1 FROM scan_dirs d WHERE d.scan_id=s.scan_id AND d.state='pending' "
        "AND (d.path=? OR (d.path>=? AND d.path<?))) ORDER BY s.scan_id DESC LIMIT 1", (raw, *below),
    ).fetchone()
    if own["state"] == "missing":
        state = "missing"
    elif not online(db, raw):
        state = "offline"
    elif active:
        state = active[0]
    elif tree["attempt"] is None:
        state = "unscanned"
    else:
        state = "complete" if tree["complete"] == tree["total"] else "partial"
    return {
        "dir_id": own["dir_id"], "path": paths.show(raw), "state": state, "files": files["files"], "logical_bytes": files["bytes"],
        "missing_files": files["missing"], "folders": tree["total"], "folders_complete": tree["complete"],
        **({"analysis": outstanding(db, paths.text(raw), STAGES)} if stages else {}),
        "without_dates_read": waiting(db, paths.text(raw), DATE_STAGES),
        "last_attempt_at": when(tree["attempt"]),
        # The whole tree was last known complete at the time of its least recently listed folder.
        "complete_as_of": when(tree["oldest"]) if tree["total"] and tree["complete"] == tree["total"] else None,
    }


def online(db: sqlite3.Connection, raw: bytes) -> bool:
    """Result of the most recent attempt to reach the selected folder that contains this path."""
    rows = db.execute("SELECT path, online, last_attempt_at FROM roots").fetchall()
    holding = [r for r in rows if paths.contains(paths.text(r["path"]), paths.text(raw))]
    return bool(max(holding, key=lambda r: r["last_attempt_at"])["online"]) if holding else True


def folders(db: sqlite3.Connection, path: str | None = None, stages: bool = True) -> dict:
    """The selected folders, or the direct children of one catalogued folder. Without stages it is faster."""
    if path is None:
        rows = db.execute("SELECT path FROM roots ORDER BY path").fetchall()
        return {"schema": SCHEMA, "folder": None, "children": [_folder(db, r["path"], stages) for r in rows]}
    own = db.execute("SELECT * FROM directories WHERE path=?", (paths.key(path),)).fetchone()
    if own is None:
        raise LookupError(f"folder is not in the catalogue: {paths.show(path)}")
    rows = db.execute("SELECT path FROM directories WHERE parent_id=? ORDER BY path", (own["dir_id"],)).fetchall()
    return {"schema": SCHEMA, "folder": _folder(db, own["path"], stages), "children": [_folder(db, r["path"], stages) for r in rows]}
