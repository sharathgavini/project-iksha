"""Command line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

from . import desktop, duplicates, fixture, library, paths, providers, report, suggest, web
from .backup import backup
from .content import ContentReader
from .footage import LOOK_STAGES
from .progress import amount, console
from .db import FILE_NAME, CatalogueError, open_catalogue
from .scanner import ScanBusy, Scanner, Scope
from .jobs import JobBusy, exclusive
from .media import DATE_STAGES, METADATA, STAGES, StageError, ToolMissing, tool, use_tools
from .stages import Analyzer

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


def print_counts(data: dict) -> None:
    for title, counts in data.items():
        if isinstance(counts, dict):
            print(f"{title}: " + ", ".join(f"{value} {name.replace('_', ' ')}" for name, value in counts.items()))


def print_suggestions(data: dict) -> None:
    counts = data["counts"]
    print(f"{counts['looked']} of {counts['videos']} videos were looked at. {data['total']} have something to check. "
          "This is not advice to delete them.")
    for item in data["items"]:
        print(f"\n{item['path']}  {item['duration']:.0f} s")
        for found in item["findings"]:
            print(f"  {found['start']:.1f} to {found['end']:.1f} s: {found['text']}, sound: {found['sound']}")


def print_duplicates(data: dict) -> None:
    print(f"{data['groups_total']} groups. Potential excess: {human(data['excess_bytes'])} in "
          f"{data['excess_copies']} confirmed extra copies. {data['note']}")
    print(f"All identical copies: {human(data['identical_bytes'])} in {data['identical_copies']} files.")
    for row in data["not_counted"]:
        print(f"  Not counted: {row['copies']} copies, {human(row['bytes'])}: {row['text']}")
    for group in data["groups"]:
        print(f"\n{group['status']}  {human(group['size'])} each, excess {human(group['excess_bytes'])}  "
              f"({group['method']}, {group['digest'][:12]})")
        for member in group["members"]:
            notes = [member["availability"]]
            if member["alias_of"]:
                notes.append(f"alias of {member['alias_of']}")
            if member["compared_at"]:
                notes.append(f"compared {member['compared_at']}")
            if member["excluded_because"]:
                notes.append(f"not counted: {member['excluded_because']}")
            print(f"  {member['path']}  [{'; '.join(notes)}]")
        if group["suggested_keeper"]:
            print(f"  suggested keeper: {group['suggested_keeper']['path']} ({group['suggested_keeper']['reason']})")
        if group["status"] == "same-digest":
            print("  not confirmed yet; run: iksha verify")
        elif group["status"] == "historical":
            print("  copies outside the selection were not checked; run iksha duplicates without a folder")
    waiting = data["unresolved"]
    if waiting["count"]:
        print(f"\n{waiting['count']} files share a size with another file but have no digest; run: iksha fingerprint")
        for item in waiting["items"]:
            print(f"  {item['path']} ({item['reason']})")
    if waiting["unread_elsewhere"]:
        print(f"{waiting['unread_elsewhere']} possible matches in other folders were never read")


def print_library(data: dict) -> None:
    year = None
    for event in data["events"]:
        if event["year"] != year:
            year = event["year"]
            print(year)
        print(f"  {event['event']}  {event['files']} files, {human(event['bytes'])}")
        for camera, files in event["cameras"].items():
            print(f"    {camera}: {files}")
    plan = data["if_moved"]
    print(f"Nothing was moved. In this layout {plan['name_collisions']} names would collide, {plan['without_date']} files "
          f"have no date, {plan['time_zone_unknown']} have no time zone and {plan['editor_project_count']} editing "
          "projects could lose track of media.")
    for item in plan["collisions"]:
        print(f"  {item['files']} files: {item['target']}")
    if data["not_analysed"]:
        print(f"{data['not_analysed']} media files are not analysed yet and not shown; run: iksha analyze --dates")


def print_coverage(data: dict) -> None:
    print(f"{'Type':<8}{'Files':>9}{'Analysed':>10}{'Date':>9}{'Camera':>9}{'Zone':>9}  Date from")
    for r in data["types"]:
        sources = ", ".join(f"{name} {count}" for name, count in r["date_from"].items())
        print(f"{r['type']:<8}{r['files']:>9}{r['analysed']:>10}{r['with_date']:>9}{r['with_camera']:>9}"
              f"{r['with_time_zone']:>9}  {sources}")
    print("\nCameras")
    for r in data["cameras"]:
        print(f"  {r['camera']}: {r['files']} ({', '.join(f'{name} {count}' for name, count in r['types'].items())})")
    if data["problems"]:
        print("\nFiles that could not be read completely")
        for r in data["problems"]:
            print(f"  {r['files']:>7}  {r['type']}, {r['stage']}: {r['reason']}")
    for title, shapes in (("without a date", data["undated_names"]), ("without a camera", data["names_without_camera"])):
        if shapes:
            print(f"\nHow names of files {title} are built (9 is any digit, x is any other word)")
            for r in shapes:
                print(f"  {r['files']:>7}  {r['shape']}")


def catalogued(db, folders: list[str]) -> list[str]:
    """Canonical paths of folders that hold catalogued items."""
    out = []
    for folder in folders:
        path = os.path.realpath(os.path.expanduser(folder))
        low, high = paths.prefix_range(path)
        if not db.execute("SELECT EXISTS(SELECT 1 FROM directories WHERE path=? OR (path>=? AND path<?))",
                          (paths.key(path), low, high)).fetchone()[0]:
            raise LookupError(f"folder is not in the catalogue: {paths.show(path)}")
        out.append(path)
    return out


def print_plan(data: dict) -> None:
    plan = data["plan"]
    print(f"Samples: {plan['samples']:,} files, {amount(plan['sample_bytes'])}")
    print(f"Reading in full: at most {plan['files']:,} files, {amount(plan['bytes'])}. Samples usually rule out most of them.")
    print(f"Comparing: {plan['groups_to_compare']:,} known groups of copies, {amount(plan['compare_bytes'])}, "
          "and any copies that are found on the way.")
    print("This is only a plan. Nothing was read now.")


def ended(progress, code: int) -> int:
    if not progress.stopped:
        return code
    print("Stopped at the time limit. Finished work is kept; run the same command to continue.", file=sys.stderr)
    return EXIT["paused"]


def do_fingerprint(args) -> int:
    db, progress = open_catalogue(args.state), console(args.minutes)
    try:
        counts = ContentReader(db, progress=progress).fingerprint(catalogued(db, args.folders), every_file=args.every_file, full=args.full)
    finally:
        db.close()
    emit({"schema": report.SCHEMA, "fingerprint": counts}, args.json, print_counts)
    return ended(progress, EXIT["partial"] if counts["failed"] else 0)


def do_verify(args) -> int:
    db, progress = open_catalogue(args.state), console(args.minutes)
    try:
        reader, folders = ContentReader(db, progress=progress), catalogued(db, args.folders)
        if args.plan:
            emit({"schema": report.SCHEMA, "plan": reader.plan(folders)}, args.json, print_plan)
            return 0
        read, compared = reader.fingerprint(folders), reader.verify(folders)
    finally:
        db.close()
    emit({"schema": report.SCHEMA, "fingerprint": read, "verify": compared}, args.json, print_counts)
    return ended(progress, EXIT["partial"] if read["failed"] or compared["failed"] or compared["mismatched"] else 0)


def do_providers(args) -> int:
    settings = providers.load_settings(args.state)
    rows = {}
    for capability in providers.FIELDS:
        try:
            info = settings.select(capability).info
            rows[capability] = {"provider": info.name, "destination": info.destination, "sends": list(info.sends),
                                "state": "ready"}
        except (providers.Unavailable, providers.ConfigError) as error:
            rows[capability] = {"provider": settings.use.get(capability), "destination": None, "sends": [],
                                "state": str(error)}

    def show(data: dict) -> None:
        print(f"Profile: {data['profile']}")
        for name, row in data["capabilities"].items():
            leaves = f"; sends {', '.join(row['sends'])} to {row['destination']}" if row["sends"] else ""
            print(f"  {name}: {row['provider'] or 'none'}: {row['state']}{leaves}")

    emit({"schema": report.SCHEMA, "profile": settings.profile, "capabilities": rows}, args.json, show)
    return 0


def do_analyze(args) -> int:
    wanted = LOOK_STAGES if args.look else DATE_STAGES if args.dates else STAGES
    if args.tags:  # Checked before any file is read, so a wrong choice cannot waste a long run.
        provider = providers.load_settings(args.state).select("vision-tags")
        if not args.json:
            info = provider.info
            print(f"Tags from {info.name}, " + (
                f"which receives {', '.join(info.sends)} at {info.destination}" if info.sends else "on this computer"))
        wanted = [METADATA, providers.tag_stage(provider, args.tags)]
    db, progress = open_catalogue(args.state), console(args.minutes)
    try:
        folders, reader, read = catalogued(db, args.folders), ContentReader(db, progress=progress), {}
        if args.tags:  # A model is slow or costs money, so copies are recognised before it is asked.
            read = {"fingerprint": reader.fingerprint(folders, every_file=True)}
        else:
            reader.identify_unread(folders)
        analyzer = Analyzer(db, wanted, progress=progress)
        stages = analyzer.run(folders, retry_failed=args.retry_failed)
    finally:
        db.close()
    for name, reason in analyzer.problems.items():
        print(f"iksha: {name} is unavailable: {reason}", file=sys.stderr)
    emit({"schema": report.SCHEMA, **read, **stages}, args.json, print_counts)
    failed = any(r["failed"] for r in read.values()) or any(s["failed"] + s["unavailable"] for s in stages.values())
    return ended(progress, EXIT["partial"] if failed else 0)


def do_protect(args) -> int:
    path = os.path.realpath(os.path.expanduser(args.path))
    db = open_catalogue(args.state)
    try:
        if args.remove:
            if not db.execute("DELETE FROM protections WHERE path=?", (paths.key(path),)).rowcount:
                raise LookupError(f"not protected: {paths.show(path)}")
        else:
            db.execute("INSERT OR REPLACE INTO protections VALUES(?,?,?)", (paths.key(path), args.reason, time.time()))
    finally:
        db.close()
    print(f"{'No longer protected' if args.remove else 'Protected'}: {paths.show(path)}")
    return 0


def do_shortcut(args) -> int:
    if not args.new:
        open_catalogue(args.state).close()  # A typing mistake must not lead to an icon with an empty library.
    folder = Path(args.folder) if args.folder else desktop.desktop_folder()
    if args.new:
        desktop.check_icon(args.state, folder, same_catalogue=True)  # Before anything is created.
        found = Path(args.state, FILE_NAME).exists()
        open_catalogue(args.state, create=True).close()
        print(f"{'Kept the catalogue that is already' if found else 'Made a new, empty catalogue'} in {args.state}")
    print(f"Made {desktop.make_icon(args.state, folder)}")
    print("Double-click it to start Iksha.")
    if args.new:
        print_missing_tools()
    return 0


def print_missing_tools() -> None:
    try:
        for name in ("ffmpeg", "ffprobe"):
            tool(name)
    except ToolMissing:
        print("\nFFmpeg is not installed on this computer. Iksha works, but without it there are no preview pictures, "
              "\nno dates and lengths of videos, no clips, and no search by what videos show."
              "\n" + (f"To get FFmpeg, double-click {paths.show(file)}." if (file := desktop.picture_setup())
                      else "To get FFmpeg, run: iksha setup"))


def do_setup(args) -> int:
    from .setup import setup  # Needed once, so it does not slow down every start.

    def agree(question: str) -> str:
        print(f"{question}yes")
        return "yes"

    return setup(args.state, agree if args.yes else input)


def do_start(args) -> int:
    """Like review, but it also works before the first scan and opens the browser."""
    open_catalogue(args.state, create=True).close()
    return serve(args.state, 0, browser=os.name == "nt")  # Elsewhere other users could see the address in the process list.


def do_review(args) -> int:
    open_catalogue(args.state).close()
    return serve(args.state, args.port)


def serve(state: str, port: int, browser: bool = False) -> int:
    server = web.serve(state, port)
    print(f"Review interface, reachable from this computer only: {server.address}")
    if browser and webbrowser.open(server.address):
        print("Iksha is open in your browser. Keep this window open. Close it to stop Iksha.")
    else:
        print("Open this address in your browser. Press Ctrl-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped")
    finally:
        server.close()
    return 0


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


def viewer(build, printer, upgrade=True):
    """A command that only reads the catalogue."""
    def run(args) -> int:
        db = open_catalogue(args.state, upgrade=upgrade)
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
    manifest = fixture.build(Path(args.folder))
    if args.video:
        manifest["playable"] = fixture.build_video(Path(args.folder))
    print(json.dumps(manifest, indent=2, ensure_ascii=True))
    return 0


def do_demo(args) -> int:
    """Generate a tree, scan it, reopen the catalogue and compare."""
    with tempfile.TemporaryDirectory(prefix="iksha-demo-") as temp:
        source, state = Path(temp, "media"), str(Path(temp, "state"))
        manifest = fixture.build(source)
        code = main(["--state", state, "scan", str(source)])
        for step in (["verify"], ["analyze"], ["analyze"], ["duplicates"]):
            print(f"\n$ iksha {' '.join(step)}")
            result = main(["--state", state, *step])
            # The generated files are not real media, so analysis rightly reports them as damaged.
            code = code or (0 if step == ["analyze"] and result == EXIT["partial"] else result)
        db = open_catalogue(state)
        try:
            items = report.inventory(db)
        finally:
            db.close()
        matches = (items["files"], items["logical_bytes"]) == (manifest["files"], manifest["bytes"])
        print(f"\nReopened catalogue {'matches' if matches else 'DOES NOT MATCH'} the generated manifest")
        return code if matches else 1


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="iksha", description="Local-first media catalogue. Sources are read-only.")
    top.add_argument("--state", default=str(paths.default_state_dir()),
                     help="folder for the catalogue, outside every scanned folder (default: %(default)s)")
    commands = top.add_subparsers(required=True, metavar="COMMAND")

    def command(name: str, run, text: str, as_json: bool = True):
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(run=run, command=name)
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
    prints = command("fingerprint", do_fingerprint, "read files that may be duplicates and store their digests")
    prints.add_argument("--every-file", action="store_true", help="also read files with a unique size")
    prints.add_argument("--full", action="store_true", help="read again even if size and times are unchanged")
    verify = command("verify", do_verify, "compare possible duplicates byte by byte, including copies elsewhere")
    dups = command("duplicates", viewer(
        lambda db, args: duplicates.summary(db, catalogued(db, args.folders), limit=args.limit), print_duplicates),
        "show duplicate groups and why copies do or do not count")
    dups.add_argument("--limit", type=int, default=100)
    analyze = command("analyze", do_analyze, "run missing analysis stages, reusing results of identical content")
    analyze.add_argument("--retry-failed", action="store_true")
    analyze.add_argument("--dates", action="store_true", help="only dates, cameras and video details; fastest for a large library")
    analyze.add_argument("--look", action="store_true",
                         help="measure picture and sound of videos, for iksha suggestions; start with one folder")
    command("suggestions", viewer(lambda db, args: suggest.show(suggest.build(db), limit=args.limit), print_suggestions),
            "list videos to look at first, with reasons and times").add_argument("--limit", type=int, default=50)
    verify.add_argument("--plan", action="store_true", help="show how much would be read, without reading it")
    for sub in (prints, verify, analyze):
        sub.add_argument("--minutes", type=float, metavar="N", help="stop after about N minutes; run again to continue")
    analyze.add_argument("--tag", dest="tags", action="append", metavar="LABEL",
                         help="score this label with the selected vision-tags provider; may be repeated")
    command("providers", do_providers, "show the selected inference providers and what they would send")
    for sub in (prints, verify, dups, analyze):
        sub.add_argument("folders", nargs="*", metavar="FOLDER", help="default: everything in the catalogue")
    command("library", viewer(lambda db, _: library.overview(db), print_library),
            "show media by year, event and camera without moving anything")
    command("coverage", viewer(lambda db, _: library.coverage(db), print_coverage),
            "show which file types have dates and cameras, without any file names")
    saved = command("backup", viewer(lambda db, args: backup(db, args.folder), lambda r: print(
        f"Backup: {r['folder']} ({human(r['bytes'])})\nTo use it: iksha --state FOLDER summary. "
        "Provider settings are not included."), upgrade=False), "copy the catalogue and your decisions to a new folder")
    saved.add_argument("folder", metavar="NEW_FOLDER")
    protect = command("protect", do_protect, "never count copies below a path as excess", as_json=False)
    protect.add_argument("path")
    protect.add_argument("--reason", default="backup")
    protect.add_argument("--remove", action="store_true")
    command("review", do_review, "open the local review interface", as_json=False).add_argument(
        "--port", type=int, default=0, help="default: any free port")
    command("start", do_start, "open Iksha in the browser, also before the first scan", as_json=False)
    prepare = command("setup", do_setup, "get FFmpeg and the model for the search by picture, after asking", as_json=False)
    prepare.add_argument("--yes", action="store_true", help="answer every question with yes")
    icon = command("shortcut", do_shortcut, "make a desktop icon that starts Iksha (Windows)", as_json=False)
    icon.add_argument("--folder", help="where to put it (default: the desktop)")
    icon.add_argument("--new", action="store_true", help="also create an empty catalogue if there is none")
    made = command("fixture", do_fixture, "generate a synthetic media tree", as_json=False)
    made.add_argument("folder")
    made.add_argument("--video", action="store_true", help="add playable test clips, using ffmpeg")
    command("demo", do_demo, "run a scan of generated files in a temporary folder", as_json=False)
    return top


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # A redirected Windows console cannot print every file name.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    args = parser().parse_args(argv)
    use_tools(args.state)
    try:
        if args.command in ("fingerprint", "verify", "analyze") and not getattr(args, "plan", False):
            open_catalogue(args.state).close()  # A clear message if there is none.
            with exclusive(args.state):
                return args.run(args)
        return args.run(args)
    except (paths.PathError, CatalogueError, ScanBusy, JobBusy, desktop.DesktopError, StageError, ToolMissing, providers.Unavailable,
            providers.ConfigError, LookupError, FileExistsError) as error:
        print(f"iksha: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Finished work is kept; run the same command to continue.", file=sys.stderr)
        return EXIT["paused"]
