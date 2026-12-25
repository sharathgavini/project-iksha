"""Review interface on the loopback address.

Requests name catalogue rows by number and never by path, so no request can point Iksha at
another file. Every request needs the session cookie that the printed address sets.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlsplit

from .. import duplicates, paths, report
from ..db import CatalogueError, open_catalogue
from ..scanner import ScanBusy, Scanner, Scope

HOST = "127.0.0.1"
MAX_BODY = 10_000
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/app.css": ("app.css", "text/css")}
SECURITY = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self'; media-src 'self'; form-action 'none'; base-uri 'none'; "
                               "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class BadRequest(ValueError):
    pass


def _number(data: dict, name: str, default: int | None = None) -> int:
    value = data.get(name, default)
    if isinstance(value, str) and value.isascii() and value.isdigit():
        value = int(value)
    if type(value) is not int or not 0 <= value < 2**63:
        raise BadRequest(f"{name} must be a whole number")
    return value


# Read routes: (db, query) -> data

def overview(db, query) -> dict:
    return {**report.summary(db), "roots": report.folders(db)["children"], "scans": report.scans(db, 10)["scans"]}


def folder(db, query) -> dict:
    row = db.execute("SELECT path FROM directories WHERE dir_id=?", (_number(query, "id"),)).fetchone()
    if row is None:
        raise LookupError("no such folder")
    return report.folders(db, paths.text(row[0]))


def groups(db, query) -> dict:
    view = query.get("view", "open")
    if view not in duplicates.VIEWS:
        raise BadRequest("unknown view")
    return duplicates.summary(db, limit=min(_number(query, "limit", 50), 500), view=view)


# Write routes: (server, db, body) -> data

def decide(server, db, body) -> dict:
    decision = body.get("decision")
    location_id = _number(body, "location_id", 0)
    if decision not in (("keep", None) if location_id else ("dismiss", "revisit", None)):
        raise BadRequest("unknown decision")
    duplicates.decide(db, _number(body, "content_id"), decision, location_id)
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


def rescan(server, db, body) -> dict:
    server.start_scan(body.get("dir_ids"))
    return {}


def stop_scan(server, db, body) -> dict:
    Scanner(db).request(_number(body, "scan_id"), "pause")
    return {}


READ: dict[str, Callable] = {"/api/overview": overview, "/api/folder": folder, "/api/duplicates": groups}
WRITE: dict[str, Callable] = {
    "/api/decision": decide, "/api/protect": protect, "/api/scan": rescan, "/api/pause": stop_scan,
}


class ReviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, state: str, port: int):
        self.state, self.token = state, secrets.token_urlsafe(32)
        self._scan: threading.Thread | None = None
        self._lock = threading.Lock()
        super().__init__((HOST, port), Handler)
        self.hosts = {f"{HOST}:{self.server_port}", f"localhost:{self.server_port}"}
        self.cookie = f"iksha_{self.server_port}"  # Cookies are shared between ports, so the name is not.
        self.address = f"http://{HOST}:{self.server_port}/?token={self.token}"

    def start_scan(self, dir_ids: object) -> None:
        """Scan folders again that were selected before. New folders are added on the command line."""
        if not isinstance(dir_ids, list) or not dir_ids or not all(type(i) is int for i in dir_ids):
            raise BadRequest("select at least one folder")
        with self._lock:
            if self._scan and self._scan.is_alive():
                raise ScanBusy("a scan is already running")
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
            self._scan = threading.Thread(target=self._run_scans, args=(scan_ids,), daemon=True)
            self._scan.start()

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

    def close(self) -> None:
        """Pause a running scan, so that it can be resumed, and stop listening."""
        if self._scan and self._scan.is_alive():
            db = open_catalogue(self.state)
            try:
                for row in db.execute("SELECT scan_id FROM scans WHERE status='running'").fetchall():
                    Scanner(db).request(row[0], "pause")
            finally:
                db.close()
            self._scan.join(timeout=10)
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    server: ReviewServer
    server_version, sys_version = "Iksha", ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, format, *args):
        """Keep paths and tokens out of terminal logs."""

    def _reply(self, status: int, body: bytes, kind: str, headers: dict | None = None) -> None:
        self.send_response(status)
        for name, value in {**SECURITY, "Content-Type": f"{kind}; charset=utf-8",
                            "Content-Length": str(len(body)), **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._reply(status, json.dumps(data, ensure_ascii=True).encode(), "application/json")

    def _refuse(self, status: int, message: str) -> None:
        self.close_connection = True  # A refused request body was never read.
        self._json(status, {"error": message})

    def _known_host(self) -> bool:
        # Stops a web page whose name was re-pointed at this machine.
        return self.headers.get("Host") in self.server.hosts

    def _signed_in(self) -> bool:
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get(self.server.cookie)
        except CookieError:
            return False
        return cookie is not None and hmac.compare_digest(cookie.value.encode(), self.server.token.encode())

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
            return self._reply(HTTPStatus.OK, resources.files(__package__).joinpath(name).read_bytes(), kind)
        if url.path not in READ:
            return self._refuse(HTTPStatus.NOT_FOUND, "not found")
        self._run(lambda db: READ[url.path](db, query))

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
        self._run(lambda db: WRITE[self.path](self.server, db, body))

    def _run(self, action: Callable) -> None:
        try:
            db = open_catalogue(self.server.state)
            try:
                data = action(db)
            finally:
                db.close()
        except BadRequest as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except LookupError as error:
            self._json(HTTPStatus.NOT_FOUND, {"error": str(error.args[0] if error.args else error)})
        except (ScanBusy, paths.PathError, CatalogueError) as error:
            self._json(HTTPStatus.CONFLICT, {"error": str(error)})
        else:
            self._json(HTTPStatus.OK, data)


def serve(state: str, port: int = 0) -> ReviewServer:
    return ReviewServer(state, port)
