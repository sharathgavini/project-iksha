"""Review interface on the loopback address.

Requests name catalogue rows by number and never by path, so no request can point Iksha at
another file. The one exception adds a folder, which the user typed or chose. Every request
needs the session cookie that the printed address sets.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .. import clips, desktop, duplicates, export, find, highlights, library, moments, paths, providers, report, suggest
from ..db import CatalogueError, open_catalogue
from ..content import ContentReader
from ..desktop import DesktopError, FolderDialog, picture_setup
from ..enumerate import LocalFiles, signature
from ..jobs import KINDS, Job, JobBusy
from ..media import Previews, StageError, ToolMissing
from ..scanner import ScanBusy, Scanner, Scope
from ..stages import StageUnavailable, canonical

HOST = "127.0.0.1"
THEME = "iksha_theme"  # A cookie, because the port and with it the storage of the browser changes with each start.
MAX_BODY = 10_000
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/app.css": ("app.css", "text/css"),
          **{f"/{name}.js": (f"{name}.js", "text/javascript") for name in ("base", "manage", "player")}}
MOST_PER_EVENT = 24  # Suggestions.
OPENABLE = ("video", "photo", "raw", "audio")  # Another program might run the contents of other kinds.
SECURITY = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self'; media-src 'self'; form-action 'none'; base-uri 'none'; "
                               "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}


# Only types that a browser shows without running anything. Everything else is not served.
PLAYABLE = {
    "mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/mp4", "webm": "video/webm", "mkv": "video/webm",
    "mp3": "audio/mpeg", "m4a": "audio/mp4", "wav": "audio/wav", "flac": "audio/flac", "ogg": "audio/ogg",
    "opus": "audio/ogg", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp",
    "gif": "image/gif",
}


class BadRequest(ValueError):
    pass


def _present(db, location_id: int):
    """A present, catalogued file below a selected folder."""
    row = db.execute("SELECT * FROM locations WHERE location_id=? AND state='present'", (location_id,)).fetchone()
    if row is None or not any(paths.contains(paths.text(r[0]), paths.text(row["path"]))
                              for r in db.execute("SELECT path FROM roots")):
        raise LookupError("no such file")
    return row


def _unchanged(row):
    """The open file, if it is still the one that was catalogued."""
    try:
        handle = LocalFiles().open(paths.text(row["path"]))
    except OSError as error:
        raise LookupError("Iksha cannot reach this file now. Its drive may be off or not answering. Try again in a moment.") from error
    if signature(LocalFiles().fstat(handle)) != (row["size"], row["mtime_ns"], row["ctime_ns"]):
        handle.close()
        raise LookupError("the file changed; scan its folder again")
    return handle


def _number(data: dict, name: str, default: int | None = None) -> int:
    value = data.get(name, default)
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if type(value) is not int or not 0 <= value < 2**63:
        raise BadRequest(f"{name} must be a whole number")
    return value


def _folder(raw: object) -> str:
    """The full path of a folder, as someone typed or pasted it."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 4000 or "\0" in raw:
        raise BadRequest("enter a folder")
    raw = raw.strip().removeprefix('"').removesuffix('"')  # Windows adds quotes with "Copy as path".
    if not os.path.isabs(raw):
        raise BadRequest("enter the full path of the folder, such as D:\\Photos or \\\\NAS\\Photos")
    return raw


# Read routes: (server, db, query) -> data

def overview(server, db, query) -> dict:
    return {**report.summary(db), "roots": report.folders(db, stages=False)["children"], "scans": report.scans(db, 10)["scans"]}


def folder(server, db, query) -> dict:
    row = db.execute("SELECT path FROM directories WHERE dir_id=?", (_number(query, "id"),)).fetchone()
    if row is None:
        raise LookupError("no such folder")
    return report.folders(db, paths.text(row[0]), stages=False)


def groups(server, db, query) -> dict:
    view = query.get("view", "open")
    if view not in duplicates.VIEWS:
        raise BadRequest("unknown view")
    return duplicates.summary(db, files=server.files, limit=min(_number(query, "limit", 50), 500), view=view)


def recordings(server, db, query) -> dict:
    return clips.recordings(db, _number(query, "after", 0))


def recording(server, db, query) -> dict:
    content_id = _number(query, "id")
    found = clips.recording(db, content_id)
    playable = os.path.splitext(found["paths"][0])[1][1:].lower() in PLAYABLE
    return {**found, "playable": playable, "items": clips.listing(db, content_id=content_id)}


def all_clips(server, db, query) -> dict:
    return {"items": clips.listing(db, label=query.get("label"), limit=export.MOST), "labels": clips.labels(db)}


def _library(db) -> dict:
    items = library.build(db)
    return {"items": items, "overview": library.overview(db, items=items)}


def library_overview(server, db, query) -> dict:
    return server.remember("library", db, _library)["overview"]


def library_event(server, db, query) -> dict:
    return library.event(db, query.get("year", ""), query.get("event", ""), query.get("camera"),
                         items=server.remember("library", db, _library)["items"])


def suggestions(server, db, query) -> dict:
    view = query.get("view", "open")
    if view not in suggest.VIEWS:
        raise BadRequest("unknown view")
    return suggest.show(server.remember("suggestions", db, lambda db: suggest.build(db, server.judged)), view, min(_number(query, "limit", 50), 500))


def look_places(server, db, query) -> dict:
    return {"places": suggest.places(db)}


def _index(server, db) -> dict:
    items = server.remember("library", db, _library)["items"]
    return server.remember("find", db, lambda db: find.build(db, items))


def _filters(query) -> dict:
    out = {name: query.get(name, "") for name in ("kind", "camera", "year", "folder")}
    if any(len(v) > 300 for v in (*out.values(), query.get("q", ""))) or out["kind"] not in ("", *find.KINDS):
        raise BadRequest("this search is too long or not possible")
    return out


def search(server, db, query) -> dict:
    index = _index(server, db)
    return {**find.search(index, query.get("q", ""), find.allowed(index, **_filters(query))), **find.options(index)}


def _no_model(server, error: Exception) -> str:
    # Broken settings raise another error. Reading them again here would fail once more.
    if isinstance(error, providers.Unavailable) and not providers.load_settings(server.state).use.get("picture-search"):
        how = f"double-click {paths.show(file)}" if (file := picture_setup()) else 'run "iksha setup"'
        return f"there is no picture model yet. To get one, {how} and then search again"
    return str(error)


def search_pictures(server, db, query) -> dict:
    """Moments by what they show. Without a model the page still works, so the reason is part of the answer."""
    index, wanted = _index(server, db), query.get("q", "").strip()
    only = find.allowed(index, **_filters(query))
    try:
        provider = server.model("picture-search")
        info, step = provider.info, moments.stage(provider)
        seen = db.execute("SELECT count(*) FROM stage_results WHERE stage=? AND version=? AND settings=? AND state='done'",
                          (step.name, step.version, canonical(step.settings))).fetchone()[0]
        hits = moments.search(db, provider, wanted, only, index=server.moments) if wanted and seen else []
    except (providers.ConfigError, StageUnavailable, StageError) as error:
        return {"ready": False, "reason": _no_model(server, error), "seen": 0, "moments": []}
    return {"ready": True, "reason": None, "model": info.name, "destination": info.destination, "seen": seen,
            "processor": "--cpu" in getattr(provider, "command", ()), "moments": [
        {**h, "file": find.show(index["entries"][h["content_id"]])} for h in hits if h["content_id"] in index["entries"]]}


def highlights_of(server, db, query) -> dict:
    """Clips of 30 to 60 seconds that may be worth cutting out of one video."""
    content_id, about = _number(query, "id"), query.get("about", "").strip()[:300]
    clips.recording(db, content_id)  # Only what is still in the catalogue.
    try:
        found = highlights.suggest(db, server.model("picture-search"), [content_id], about, server.moments.words)
    except (providers.ConfigError, StageUnavailable, StageError) as error:
        return {"ready": False, "reason": _no_model(server, error)}
    if found["unseen"]:
        return {"ready": False, "reason": "Iksha has not seen this video yet. Press “Let Iksha see videos” on the Find page"}
    return {"ready": True, "reason": None, **found}


def event_highlights(server, db, query) -> dict:
    """The best short clips from all videos of one event, compared with each other."""
    year, name = query.get("year", ""), query.get("event", "")
    items = {i["content_id"]: paths.show(i["name"]) for i in server.remember("library", db, _library)["items"]
             if (i["year"], i["event"], i["kind"]) == (year, name, "video")}
    if not items:
        raise LookupError("this event has no videos")
    try:
        found = highlights.suggest(db, server.model("picture-search"), list(items), query.get("about", "").strip()[:300],
                                   server.moments.words, most=MOST_PER_EVENT)
    except (providers.ConfigError, StageUnavailable, StageError) as error:
        return {"ready": False, "reason": _no_model(server, error)}
    used = {part["content_id"] for part in (*found["suggestions"], *found["rest"])} | set(found["unseen"])
    return {"ready": True, "reason": None, **found, "videos": len(items), "names": {n: items[n] for n in used}}


def see_places(server, db, query) -> dict:
    return {"places": suggest.places(db, moments.stages(server.model("picture-search")))}


def plan(server, db, query) -> dict:
    return ContentReader(db).plan()


# Write routes: (server, db, body) -> data

def decide(server, db, body) -> dict:
    decision = body.get("decision")
    location_id = _number(body, "location_id", 0)
    if decision not in (("keep", None) if location_id else ("dismiss", "revisit", None)):
        raise BadRequest("unknown decision")
    duplicates.decide(db, _number(body, "content_id"), decision, location_id)
    return {}


def judge(server, db, body) -> dict:
    decision = body.get("decision")
    if decision not in (*suggest.DECISIONS, None):
        raise BadRequest("unknown decision")
    suggest.decide(db, _number(body, "content_id"), decision)
    return {}


def protect(server, db, body) -> dict:
    """Protect the folder that holds a copy, or remove exactly that protection."""
    row = db.execute("SELECT path FROM locations WHERE location_id=?", (_number(body, "location_id"),)).fetchone()
    if row is None:
        raise LookupError("no such file")
    raw = os.path.dirname(row[0])
    if body.get("protect") is True:
        db.execute("INSERT OR IGNORE INTO protections VALUES(?,?,?)", (raw, "protected in review", time.time()))
    elif not db.execute("DELETE FROM protections WHERE path=?", (raw,)).rowcount:
        raise LookupError("protection was set on a parent folder; remove it there")
    return {}


def add_main(server, db, body) -> dict:
    duplicates.add_main(db, _number(body, "dir_id"))
    return {}


def remove_main(server, db, body) -> dict:
    duplicates.remove_main(db, body.get("id"))
    return {}


def recheck(server, db, body) -> dict:
    server.files.forget()
    return {}


def unprotect(server, db, body) -> dict:
    duplicates.unprotect(db, body.get("id"))
    return {}


def rescan(server, db, body) -> dict:
    server.start_scan(body.get("dir_ids"))
    return {}


def stop_scan(server, db, body) -> dict:
    Scanner(db).request(_number(body, "scan_id"), "pause")
    return {}


def save_clip(server, db, body) -> dict:
    clip_id = None if body.get("clip_id") is None else _number(body, "clip_id")
    return {"clip_id": clips.save(db, _number(body, "content_id"), body.get("start"), body.get("end"),
                                  body.get("labels", []), body.get("note", ""), clip_id)}


def remove_clip(server, db, body) -> dict:
    clips.remove(db, _number(body, "clip_id"))
    return {}


def export_folder(server, db, query) -> dict:
    return {"folder": paths.show(export.folder(server.state))}


def export_clips(server, db, body) -> dict:
    """Save clips as new video files in a folder outside the library."""
    numbers, target = body.get("clip_ids"), _folder(body.get("folder"))
    if not isinstance(numbers, list) or not 0 < len(numbers) <= export.MOST or not all(type(n) is int for n in numbers):
        raise BadRequest(f"choose between 1 and {export.MOST} clips")
    if server.busy:
        raise JobBusy("Iksha is already working. Stop that first, or wait until it ends.")
    target = export.prepare(db, server.state, target)
    server.start_job("export", work=lambda db, progress: export.export(db, progress, numbers, target))
    return {}


def show_exported(server, db, body) -> dict:
    target = export.folder(server.state)  # Never a path from the page.
    if not os.path.isdir(target):
        raise LookupError("this folder is not there any more, or its drive is off")
    desktop.open_file(target)
    return {}


def relink_clip(server, db, body) -> dict:
    clips.relink(db, _number(body, "clip_id"))
    return {}


def name_event(server, db, body) -> dict:
    try:
        library.rename(db, body.get("year"), body.get("event"), body.get("name"))
    except ValueError as error:
        raise BadRequest(str(error)) from error
    return {}


def fix_clock(server, db, body) -> dict:
    try:
        return library.correct_clock(db, body.get("year"), body.get("event"), body.get("content_id"), body.get("actual"),
                                     body.get("whole_camera") is True)
    except ValueError as error:
        raise BadRequest(str(error)) from error


def remove_clock(server, db, body) -> dict:
    library.remove_correction(db, body.get("correction_id"))
    return {}


def add_folder(server, db, body) -> dict:
    return {"path": paths.show(server.add_folder(body.get("path")))}


def choose_folder(server, db, body) -> dict:
    chosen = server.dialog.ask()
    return {"path": chosen and paths.show(chosen)}


def start_job(server, db, body) -> dict:
    folders = None
    if body.get("dir_id") is not None:
        row = db.execute("SELECT path FROM directories WHERE dir_id=?", (_number(body, "dir_id"),)).fetchone()
        if row is None:
            raise LookupError("no such folder")
        folders = [paths.text(row[0])]
    server.start_job(body.get("kind"), folders)
    return {}


def stop_job(server, db, body) -> dict:
    if server.job:
        server.job.stop()
    return {}


def open_outside(server, db, body) -> dict:
    """Open a recording in its own program, such as the player of a 360 camera, or show it in its folder."""
    row = _present(db, _number(body, "location_id"))
    if row["kind"] not in OPENABLE:
        raise LookupError("only photos, videos and sound can be opened")
    folder, name = os.path.split(row["path"])
    if match := re.fullmatch(rb"(?i)(vid_\d{8}_\d{6}_)10(_\d{3}\.insv)", name):  # One lens. Its program opens both from the first file.
        whole = os.path.join(folder, match[1] + b"00" + match[2])
        if other := db.execute("SELECT location_id FROM locations WHERE path=? AND state='present'", (whole,)).fetchone():
            row = _present(db, other[0])
    _unchanged(row).close()
    desktop.open_file(paths.text(row["path"]), body.get("folder") is True)
    return {}


READ: dict[str, Callable] = {"/api/plan": plan, "/api/overview": overview, "/api/folder": folder, "/api/duplicates": groups,
                             "/api/recordings": recordings, "/api/recording": recording, "/api/highlights": highlights_of, "/api/highlights/event": event_highlights, "/api/clips": all_clips, "/api/export": export_folder,
                             "/api/library": library_overview, "/api/library/event": library_event,
                             "/api/suggestions": suggestions, "/api/look/places": look_places,
                             "/api/find": search, "/api/find/pictures": search_pictures, "/api/see/places": see_places}
WRITE: dict[str, Callable] = {
    "/api/open": open_outside, "/api/judge": judge, "/api/decision": decide, "/api/protect": protect, "/api/unprotect": unprotect, "/api/recheck": recheck,
    "/api/main": add_main, "/api/main/remove": remove_main, "/api/scan": rescan, "/api/pause": stop_scan,
    "/api/folder/add": add_folder, "/api/folder/choose": choose_folder,
    "/api/job/start": start_job, "/api/job/stop": stop_job,
    "/api/library/name": name_event, "/api/clock": fix_clock,
    "/api/clock/remove": remove_clock, "/api/clip": save_clip, "/api/clip/remove": remove_clip, "/api/clip/relink": relink_clip,
    "/api/export": export_clips, "/api/export/show": show_exported,
}


class RememberedFiles(LocalFiles):
    """Remembers for some minutes which copies are reachable. Asking a network drive for thousands takes long."""

    def __init__(self, keep: float = 600, keep_failure: float = 60, now=time.monotonic):
        self._known: dict[str, tuple[float, object]] = {}
        self.keep, self.keep_failure, self.now = keep, keep_failure, now

    def forget(self) -> None:
        self._known = {}

    def lstat(self, path: str) -> os.stat_result:
        when, answer = self._known.get(path, (None, None))
        if when is None or self.now() - when > (
                self.keep_failure if isinstance(answer, OSError) else self.keep):  # A short interruption must not last.
            try:
                answer = super().lstat(path)
            except OSError as error:
                answer = error
            self._known[path] = (self.now(), answer)
        if isinstance(answer, OSError):
            raise answer
        return answer


class LoadedModel:
    """The provider of one capability. Its lock is its own, so that waiting for one model never holds up another."""

    def __init__(self):
        self.lock = threading.Lock()
        self.changed: int | None = None  # The settings that it was loaded with.
        self.provider: providers.Provider | None = None

    def close(self) -> None:
        provider, self.provider = self.provider, None
        if provider:
            provider.close()


class ReviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, state: str, port: int):
        self.state, self.token = state, secrets.token_urlsafe(32)
        self._scan: threading.Thread | None = None
        self.job: Job | None = None
        self.dialog = FolderDialog()
        self.files = RememberedFiles()
        self._views_lock = threading.Lock()
        self.judged: dict[str, dict] = {}  # Speeds up the review list after each decision.
        self._views: dict[str, tuple[tuple, float, dict]] = {}
        self._watch = None  # A connection that notices when any other one changed the catalogue.
        self.edits = 0
        self._models = {capability: LoadedModel() for capability in providers.FIELDS}
        self.moments = moments.Index()
        self._lock = threading.Lock()
        self.previews = Previews(state)
        super().__init__((HOST, port), Handler)
        self.hosts = {f"{HOST}:{self.server_port}", f"localhost:{self.server_port}"}
        self.cookie = f"iksha_{self.server_port}"  # Cookies are shared between ports, so the name is not.
        self.address = f"http://{HOST}:{self.server_port}/?token={self.token}"

    def model(self, capability: str) -> providers.Provider:
        """The selected model. It stays loaded, so that only the first search has to wait for it."""
        model = self._models[capability]
        with model.lock:
            try:
                changed = (Path(self.state) / providers.SETTINGS_FILE).stat().st_mtime_ns
            except OSError:
                changed = None
            if model.provider is None or model.changed != changed:
                model.close()
                model.provider, model.changed = providers.load_settings(self.state).select(capability), changed
            return model.provider

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exception(), ConnectionError):  # The browser closed a connection, which is normal.
            super().handle_error(request, client_address)

    def start_job(self, kind: object, folders: list[str] | None = None, work: Callable | None = None) -> None:
        if work is None and (not isinstance(kind, str) or kind not in KINDS):
            raise BadRequest("unknown job")
        with self._lock:
            if self.job and self.job.running:
                raise JobBusy("Iksha is already working. Stop that first, or wait until it ends.")
            if self._scan and self._scan.is_alive():
                raise JobBusy("a scan is running; wait until it ends or pause it")
            self.files.forget()
            self.job = Job(self.state, kind, folders, work)

    @property
    def busy(self) -> bool:
        return bool(self.job and self.job.running or self._scan and self._scan.is_alive())

    def remember(self, name: str, db, build: Callable) -> dict:
        """A view of the whole catalogue, built again only after a change. It takes seconds for a large one."""
        with self._views_lock:  # A second request waits for the first result instead of doing the same work.
            if self._watch is None:
                self._watch = open_catalogue(self.state, shared=True)
            key = (self.edits, self._watch.execute("PRAGMA data_version").fetchone()[0])
            old, made, view = self._views.get(name, (None, 0.0, {}))
            # A running job changes the catalogue all the time, so its results may show up to a minute late.
            if key != old and not (self.busy and old and key[0] == old[0] and time.monotonic() - made < 60):
                view = build(db)
                self._views[name] = (key, time.monotonic(), view)
            return view

    def add_folder(self, raw: object) -> str:
        """Add one folder and scan it. Like the folder for exported clips, this path comes from the page, which needs the session."""
        path = paths.resolve_root(_folder(raw))  # A drive that is switched off can take a while, so nothing is locked yet.
        paths.check_state_outside(self.state, [path])
        with self._lock:
            self._check_idle()
            db = open_catalogue(self.state)
            try:
                for row in db.execute("SELECT path FROM roots").fetchall():
                    if paths.contains(paths.text(row[0]), path):
                        raise paths.PathError(f"this folder is already part of {paths.show(row[0])}")
                scan_id = Scanner(db).start([Scope(path)])
            finally:
                db.close()
            self._launch([scan_id])
        return path

    def _check_idle(self) -> None:
        if self._scan and self._scan.is_alive():
            raise ScanBusy("a scan is already running")
        if self.job and self.job.running:
            raise JobBusy("Iksha is reading files; stop that first or wait until it ends")

    def _launch(self, scan_ids: list[int]) -> None:
        self._scan = threading.Thread(target=self._run_scans, args=(scan_ids,), daemon=True)
        self._scan.start()

    def start_scan(self, dir_ids: object) -> None:
        """Scan folders again that were selected before. New folders are added on the command line."""
        if not isinstance(dir_ids, list) or not dir_ids or not all(type(i) is int for i in dir_ids):
            raise BadRequest("select at least one folder")
        with self._lock:
            self._check_idle()
            db = open_catalogue(self.state)
            try:
                known = {r["dir_id"]: r["path"] for r in db.execute(
                    "SELECT dir_id, path FROM directories JOIN roots USING(path)")}
                if not set(dir_ids) <= known.keys():
                    raise LookupError("only folders that were selected before can be scanned here")
                roots = [paths.text(known[i]) for i in dir_ids]
                paths.check_state_outside(self.state, roots)
                # Keep the exclusions and depth each folder was last scanned with.
                batches: dict[str, list[Scope]] = {}
                for root in roots:
                    last = db.execute(
                        "SELECT excludes, recursive FROM scan_scopes p JOIN scans USING(scan_id) WHERE p.path=? "
                        "ORDER BY scan_id DESC LIMIT 1", (paths.key(root),)).fetchone()
                    batches.setdefault(last["excludes"], []).append(Scope(root, recursive=bool(last["recursive"])))
                scan_ids = [
                    Scanner(db).start(scopes, tuple(p for p in json.loads(excludes) if p not in paths.DEFAULT_EXCLUDES))
                    for excludes, scopes in batches.items()]
            finally:
                db.close()
            self._launch(scan_ids)

    def _run_scans(self, scan_ids: list[int]) -> None:
        db = open_catalogue(self.state)  # Connections belong to one thread.
        try:
            for scan_id in scan_ids:
                if Scanner(db).run(scan_id) == "paused":
                    break
        except ScanBusy:
            pass
        finally:
            db.close()
            self.files.forget()

    def close(self) -> None:
        """Pause a running scan, so that it can be resumed, stop a running job and stop listening."""
        self.dialog.close()
        for model in self._models.values():
            with model.lock:
                model.close()
        if self.job and self.job.running:
            self.job.stop()
            self.job.join(timeout=10)
        if self._scan and self._scan.is_alive():
            db = open_catalogue(self.state)
            try:
                for row in db.execute("SELECT scan_id FROM scans WHERE status='running'").fetchall():
                    Scanner(db).request(row[0], "pause")
            finally:
                db.close()
            self._scan.join(timeout=10)
        with self._views_lock:
            if self._watch:
                self._watch.close()
                self._watch = None
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    server: ReviewServer
    server_version, sys_version = "Iksha", ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, format, *args):
        """Keep paths and tokens out of terminal logs."""

    def _head(self, status: int, length: int, kind: str, headers: dict | None = None) -> None:
        if kind.startswith(("text/", "application/")):
            kind += "; charset=utf-8"
        self.send_response(status)
        for name, value in {**SECURITY, "Content-Type": kind, "Content-Length": str(length), **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()

    def _reply(self, status: int, body: bytes, kind: str, headers: dict | None = None) -> None:
        self._head(status, len(body), kind, headers)
        self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._reply(status, json.dumps(data, ensure_ascii=True).encode(), "application/json")

    def _refuse(self, status: int, message: str) -> None:
        self.close_connection = True  # A refused request body was never read.
        self._json(status, {"error": message})

    def _known_host(self) -> bool:
        # Stops a web page whose name was re-pointed at this machine.
        return self.headers.get("Host") in self.server.hosts

    def _cookie(self, name: str) -> str | None:
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(name)
        except CookieError:
            return None
        return cookie and cookie.value

    def _signed_in(self) -> bool:
        value = self._cookie(self.server.cookie)
        return value is not None and hmac.compare_digest(value.encode(), self.server.token.encode())

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = {name: values[-1] for name, values in parse_qs(url.query).items()}
        if not self._known_host():
            return self._refuse(HTTPStatus.FORBIDDEN, "unknown host")
        if url.path == "/" and "token" in query:
            if not hmac.compare_digest(query["token"].encode(), self.server.token.encode()):
                return self._refuse(HTTPStatus.FORBIDDEN, "this address has expired; use the one printed last")
            cookie = f"{self.server.cookie}={self.server.token}; HttpOnly; SameSite=Strict; Path=/"
            return self._reply(HTTPStatus.SEE_OTHER, b"", "text/plain", {"Location": "/", "Set-Cookie": cookie})
        if not self._signed_in():
            return self._refuse(HTTPStatus.FORBIDDEN, "open the address printed by iksha review")
        if url.path in ASSETS:
            name, kind = ASSETS[url.path]
            data = resources.files(__package__).joinpath(name).read_bytes()
            if url.path == "/" and (theme := self._cookie(THEME)) in ("light", "dark"):  # Otherwise the page would flash first.
                data = data.replace(b'<html lang="en">', f'<html lang="en" data-theme="{theme}">'.encode(), 1)
            return self._reply(HTTPStatus.OK, data, kind)
        if url.path == "/extra-copies.csv":
            # The mark at the start tells spreadsheet programs that names may have letters such as é.
            return self._run(lambda db: self._reply(
                HTTPStatus.OK, duplicates.extra_copies(db, self.server.files).encode("utf-8-sig"), "text/csv; charset=utf-8",
                {"Content-Disposition": 'attachment; filename="iksha-extra-copies.csv"'}))
        if url.path in ("/media/preview", "/media/play"):
            send = self._preview if url.path == "/media/preview" else self._play
            return self._run(lambda db: send(db, query))
        if url.path == "/api/job":  # Asked every second, so it does not open the catalogue.
            job = self.server.job
            scan = self.server._scan
            return self._json(HTTPStatus.OK, {"job": job and job.show(), "scanning": bool(scan and scan.is_alive())})
        if url.path not in READ:
            return self._refuse(HTTPStatus.NOT_FOUND, "not found")
        self._run(lambda db: READ[url.path](self.server, db, query))

    def do_POST(self) -> None:
        origin = self.headers.get("Origin")
        if not self._known_host() or origin not in {f"http://{host}" for host in self.server.hosts}:
            return self._refuse(HTTPStatus.FORBIDDEN, "requests must come from the review page")
        if not self._signed_in():
            return self._refuse(HTTPStatus.FORBIDDEN, "open the address printed by iksha review")
        if self.headers.get_content_type() != "application/json":
            return self._refuse(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "JSON only")
        if self.path not in WRITE:
            return self._refuse(HTTPStatus.NOT_FOUND, "not found")
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit() and int(length) <= MAX_BODY):
            return self._refuse(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request is too large")
        try:
            body = json.loads(self.rfile.read(int(length)))
        except (ValueError, RecursionError):
            return self._refuse(HTTPStatus.BAD_REQUEST, "invalid JSON")
        if not isinstance(body, dict):
            return self._refuse(HTTPStatus.BAD_REQUEST, "expected an object")
        self.server.edits += 1  # Before the answer, because the page asks for the new view right after it.
        self._run(lambda db: WRITE[self.path](self.server, db, body))
        self.server.edits += 1  # A view that was built during the change may be old.

    def _preview(self, db, query) -> None:
        item = clips.recording(db, _number(query, "id"))
        row = _present(db, item["location_id"])
        _unchanged(row).close()
        digest = db.execute("SELECT digest FROM contents WHERE content_id=?", (row["content_id"],)).fetchone()[0]
        length = item["metadata"]["duration"] if item["metadata"] else None
        at = query.get("at")
        if at is not None:
            if not (length and re.fullmatch(r"\d{1,6}(\.\d{1,3})?", at, re.ASCII) and float(at) <= length):
                raise BadRequest("this time is not part of the recording")
            at = min(float(at), max(0.0, length - 0.05))
        self._reply(HTTPStatus.OK, self.server.previews.get(digest, paths.text(row["path"]), length, at), "image/jpeg")

    def _play(self, db, query) -> None:
        """Send a file, or the part of it that the player asked for."""
        row = _present(db, _number(query, "id"))
        kind = PLAYABLE.get(row["ext"])
        if kind is None:
            raise LookupError("this format cannot be played in a browser")
        with _unchanged(row) as handle:
            size, first, last, status = row["size"], 0, row["size"] - 1, HTTPStatus.OK
            headers = {"Accept-Ranges": "bytes"}
            if asked := self.headers.get("Range"):
                match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", asked, re.ASCII)
                if match and any(match.groups()):
                    if match[1]:
                        first, last = int(match[1]), min(int(match[2] or last), last)
                    else:
                        first = max(0, size - int(match[2]))
                    if first > last:
                        return self._reply(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", kind,
                                           {"Content-Range": f"bytes */{size}"})
                    status, headers["Content-Range"] = HTTPStatus.PARTIAL_CONTENT, f"bytes {first}-{last}/{size}"
            left = last - first + 1
            self._head(status, left, kind, headers)
            handle.seek(first)
            while left and (block := handle.read(min(left, 1 << 18))):
                self.wfile.write(block)
                left -= len(block)
            if left:  # The file shrank. Closing early tells the browser that the response is incomplete.
                self.close_connection = True

    def _run(self, action: Callable) -> None:
        try:
            db = open_catalogue(self.server.state)
            try:
                data = action(db)
            finally:
                db.close()
        except (ConnectionError, TimeoutError):  # The browser stopped listening, for example after seeking.
            self.close_connection = True
        except (BadRequest, clips.ClipError) as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except LookupError as error:
            self._json(HTTPStatus.NOT_FOUND, {"error": str(error.args[0] if error.args else error)})
        except (ScanBusy, JobBusy, DesktopError, paths.PathError, CatalogueError, StageError, StageUnavailable,
                providers.ConfigError) as error:
            self._json(HTTPStatus.CONFLICT, {"error": str(error)})
        else:
            if data is not None:  # Media routes have already answered.
                self._json(HTTPStatus.OK, data)


def serve(state: str, port: int = 0) -> ReviewServer:
    return ReviewServer(state, port)
