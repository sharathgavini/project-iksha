"""Command line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from . import fixture, paths, report
from .db import CatalogueError, open_catalogue
from .scanner import ScanBusy, Scanner, Scope

EXIT = {"complete": 0, "partial": 3, "paused": 4, "cancelled": 4}


def human(count: int) -> str:
    size = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1000:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} TB"


def print_summary(data: dict) -> None:
    items = data["inventory"]
    print(f"Catalogue: {items['files']} files, {human(items['logical_bytes'])} ({items['logical_bytes']} bytes)")
    for kind, value in items["kinds"].items():
        print(f"  {kind:<8} {value['files']:>8}  {human(value['bytes']):>10}")
    if last := data["last_scan"]:
        print(f"Scan {last['scan_id']}: {last['status']}, {last['errors']} errors, {last['skipped']} skipped")
        for scope in last["scopes"]:
            print(f"  {scope['role']:<6} {scope['path']} ({scope['status']}, {scope['files']} files)")
        for issue in last["issues"]:
            print(f"  {issue['severity']}: {issue['path']} [{issue['code']}] {issue['detail']}")
    if data["changes"]:
        print_changes(data["changes"], details=False)


def print_changes(data: dict, details: bool = True) -> None:
    for scope in data["scopes"]:
        since = f"scan {scope['compared_with_scan']}" if scope["compared_with_scan"] else "the first scan"
        counts = ", ".join(f"{n} {name}" for name, n in scope["counts"].items()) or "none"
        print(f"Changes in {scope['path']} since {since}: {counts}")
        for item in scope["items"] if details else []:
            print(f"  {item['change']:<10} {item['path']}")


def print_scans(data: dict) -> None:
    for item in data["scans"]:
        print(f"{item['scan_id']:>5}  {item['status']:<9} {item['started_at']}  "
              f"{item['folders_done']} folders done, {item['folders_waiting']} waiting  {', '.join(item['scopes'])}")


def print_folders(data: dict) -> None:
    for item in [data["folder"], *data["children"]]:
        if item:
            print(f"{item['state']:<9} {item['files']:>8} files {human(item['logical_bytes']):>10}  "
                  f"{item['folders_complete']}/{item['folders']} folders  "
                  f"complete as of {item['complete_as_of'] or 'never'}  {item['path']}")


def emit(data: dict, as_json: bool, printer) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=True))
    else:
        printer(data)


def select_folder(state: str, raw: str, role: str) -> str:
    """Resolve a folder. One that is unreachable is accepted if it is a target or already catalogued."""
    try:
        return paths.resolve_root(raw)
    except paths.PathError:
        path = os.path.realpath(os.path.expanduser(raw))
        if os.path.lexists(path):
            raise
        if role == "target":
            return path
        try:
            db = open_catalogue(state)
        except CatalogueError:
            db = None
        if db:
            try:
                if db.execute("SELECT 1 FROM roots WHERE path=?", (paths.key(path),)).fetchone():
                    return path
            finally:
                db.close()
        raise


def run_scan(args, db, scanner: Scanner, scan_id: int) -> int:
    try:
        status = scanner.run(scan_id)
    except KeyboardInterrupt:
        print(f"\nPaused. Continue with: iksha resume {scan_id}", file=sys.stderr)
        return EXIT["paused"]
    emit(report.summary(db), args.json, print_summary)
    return EXIT[status]


def do_scan(args) -> int:
    chosen = [(folder, "source") for folder in args.folders] + [(folder, "target") for folder in args.target]
    scopes = [Scope(select_folder(args.state, f, role), role, not args.no_recursive) for f, role in chosen]
    paths.check_state_outside(args.state, [scope.path for scope in scopes])
    if not args.json:
        for scope in scopes:
            print(f"Reading {scope.role} {paths.show(scope.path)}")
    db = open_catalogue(args.state, create=True)
    try:
        scanner = Scanner(db)
        scan_id = scanner.start(scopes, tuple(args.exclude), accept_empty=args.accept_empty)
        return run_scan(args, db, scanner, scan_id)
    finally:
        db.close()


def do_resume(args) -> int:
    db = open_catalogue(args.state)
    try:
        scan_id = args.scan_id or db.execute(
            "SELECT max(scan_id) FROM scans WHERE status NOT IN ('complete','cancelled')"
        ).fetchone()[0]
        if scan_id is None:
            raise LookupError("nothing to resume")
        rows = db.execute("SELECT path FROM scan_scopes WHERE scan_id=?", (scan_id,)).fetchall()
        paths.check_state_outside(args.state, [paths.text(r["path"]) for r in rows])
        return run_scan(args, db, Scanner(db), scan_id)
    finally:
        db.close()


def do_request(args) -> int:
    db = open_catalogue(args.state)
    try:
        Scanner(db).request(args.scan_id, args.action)
    finally:
        db.close()
    print(f"Requested {args.action} of scan {args.scan_id}")
    return 0


def viewer(build, printer):
    """A command that only reads the catalogue."""
    def run(args) -> int:
        db = open_catalogue(args.state)
        try:
            emit(build(db, args), args.json, printer)
        finally:
            db.close()
        return 0
    return run


def latest(db, args) -> int:
    scan_id = args.scan_id or db.execute("SELECT max(scan_id) FROM scans").fetchone()[0]
    if scan_id is None:
        raise LookupError("no scans yet")
    return scan_id


def do_fixture(args) -> int:
    print(json.dumps(fixture.build(Path(args.folder)), indent=2, ensure_ascii=True))
    return 0


def do_demo(args) -> int:
    """Generate a tree, scan it, reopen the catalogue and compare."""
    with tempfile.TemporaryDirectory(prefix="iksha-demo-") as temp:
        source, state = Path(temp, "media"), str(Path(temp, "state"))
        manifest = fixture.build(source)
        code = main(["--state", state, "scan", str(source)])
        db = open_catalogue(state)
        try:
            items = report.inventory(db)
        finally:
            db.close()
        matches = (items["files"], items["logical_bytes"]) == (manifest["files"], manifest["bytes"])
        print(f"Reopened catalogue {'matches' if matches else 'DOES NOT MATCH'} the generated manifest")
        return code if matches else 1


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="iksha", description="Local-first media catalogue. Sources are read-only.")
    top.add_argument("--state", default=str(paths.default_state_dir()),
                     help="folder for the catalogue, outside every scanned folder (default: %(default)s)")
    commands = top.add_subparsers(required=True, metavar="COMMAND")

    def command(name: str, run, text: str, as_json: bool = True):
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(run=run)
        if as_json:
            sub.add_argument("--json", action="store_true", help="machine-readable output")
        return sub

    scan = command("scan", do_scan, "read folders and update the catalogue")
    scan.add_argument("folders", nargs="+", metavar="FOLDER")
    scan.add_argument("--no-recursive", action="store_true")
    scan.add_argument("--exclude", action="append", default=[], metavar="PATTERN")
    scan.add_argument("--target", action="append", default=[], metavar="FOLDER",
                      help="comparison folder, refreshed on every run")
    scan.add_argument("--accept-empty", action="store_true",
                      help="trust an empty folder that had files before, instead of treating it as disconnected")
    command("resume", do_resume, "continue an interrupted, paused or partial scan").add_argument(
        "scan_id", nargs="?", type=int)
    for action in ("pause", "cancel"):
        stop = command(action, do_request, f"{action} a scan, keeping its results", as_json=False)
        stop.add_argument("scan_id", type=int)
        stop.set_defaults(action=action)
    command("summary", viewer(lambda db, _: report.summary(db), print_summary),
            "show the saved catalogue without reading any source")
    command("scans", viewer(lambda db, _: report.scans(db), print_scans), "list past scans")
    command("changes", viewer(lambda db, args: report.changes(db, latest(db, args)), print_changes),
            "show changes since the previous comparable scan").add_argument("scan_id", nargs="?", type=int)
    command("folders", viewer(
        lambda db, args: report.folders(db, os.path.realpath(args.folder) if args.folder else None), print_folders),
        "show scan coverage by folder").add_argument("folder", nargs="?")
    command("fixture", do_fixture, "generate a synthetic media tree", as_json=False).add_argument("folder")
    command("demo", do_demo, "run a scan of generated files in a temporary folder", as_json=False)
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.run(args)
    except (paths.PathError, CatalogueError, ScanBusy, LookupError, FileExistsError) as error:
        print(f"iksha: {error}", file=sys.stderr)
        return 1
