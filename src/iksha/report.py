"""Read-only summaries of the catalogue with stable field names."""

from __future__ import annotations

import sqlite3

from . import paths

SCHEMA = 1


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
             "status": s["status"]}
            for s in db.execute("SELECT * FROM scan_scopes WHERE scan_id=? ORDER BY role, path", (scan_id,))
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
    }
