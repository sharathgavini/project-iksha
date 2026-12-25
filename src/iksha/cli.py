"""Command line interface."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from . import fixture, paths, report
from .db import CatalogueError, open_catalogue
from .scanner import Scanner, Scope

EXIT = {"complete": 0, "partial": 3}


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
            print(f"  {scope['role']:<6} {scope['path']} ({scope['status']})")
        for issue in last["issues"]:
            print(f"  {issue['severity']}: {issue['path']} [{issue['code']}] {issue['detail']}")


def emit(data: dict, as_json: bool, printer) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=True))
    else:
        printer(data)


def do_scan(args) -> int:
    roots = [paths.resolve_root(folder) for folder in args.folders]
    paths.check_state_outside(args.state, roots)
    if not args.json:
        for root in roots:
            print(f"Reading {paths.show(root)}")
    db = open_catalogue(args.state, create=True)
    try:
        scanner = Scanner(db)
        scan_id = scanner.start([Scope(root, recursive=not args.no_recursive) for root in roots],
                                tuple(args.exclude))
        status = scanner.run(scan_id)
        emit(report.summary(db), args.json, print_summary)
    finally:
        db.close()
    return EXIT[status]


def do_summary(args) -> int:
    db = open_catalogue(args.state)
    try:
        emit(report.summary(db), args.json, print_summary)
    finally:
        db.close()
    return 0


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
    command("summary", do_summary, "show the saved catalogue without reading any source")
    command("fixture", do_fixture, "generate a synthetic media tree", as_json=False).add_argument("folder")
    command("demo", do_demo, "run a scan of generated files in a temporary folder", as_json=False)
    return top


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.run(args)
    except (paths.PathError, CatalogueError, LookupError, FileExistsError) as error:
        print(f"iksha: {error}", file=sys.stderr)
        return 1
