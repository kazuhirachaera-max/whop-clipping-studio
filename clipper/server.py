"""HTTP server built on Python's standard library only (no installs needed).

API (all JSON unless noted):
    GET    /api/health
    GET    /api/storage
    GET    /api/projects
    POST   /api/projects                      {name, content_type, brief_text}
    GET    /api/projects/<pid>
    PATCH  /api/projects/<pid>                {name?, content_type?, brief_text?}
    DELETE /api/projects/<pid>
    DELETE /api/projects/<pid>/brief-file
    GET    /api/projects/<pid>/video          raw bytes, supports Range (for Safari playback)
    GET    /api/projects/<pid>/brief-file     raw bytes
    POST   /api/projects/<pid>/uploads        {kind, filename, size, duration_seconds?}
    GET    /api/uploads/<uid>                 how many bytes the server already has
    PUT    /api/uploads/<uid>?offset=N        raw chunk bytes
    DELETE /api/uploads/<uid>
    POST   /api/projects/<pid>/check-link     {url}  identify YouTube / check a file link
    DELETE /api/projects/<pid>/youtube        remove the saved YouTube reference
    POST   /api/projects/<pid>/imports        {url, permission_confirmed, download_anyway?}
    GET    /api/imports/<iid>                 import progress
    DELETE /api/imports/<iid>                 cancel an import
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .config import Config
from .imports import ImportManager
from .remote import probe_file, public_probe, parse_link, youtube_lookup
from .storage import CONTENT_TYPES, Store, StoreError

WEB_DIR = Path(__file__).resolve().parent / "web"
UNKNOWN_ROUTE_MESSAGE = (
    "The server doesn't recognise this request. It's probably still running an older "
    "version of Clipping Studio. Restart it: in the Codespaces terminal press Ctrl+C, "
    "then run: bash scripts/start.sh")
MAX_JSON_BYTES = 256 * 1024

ROUTES = [
    ("GET", r"/api/health", "health"),
    ("GET", r"/api/storage", "storage"),
    ("GET", r"/api/projects", "list_projects"),
    ("POST", r"/api/projects", "create_project"),
    ("GET", r"/api/projects/(\w+)", "get_project"),
    ("PATCH", r"/api/projects/(\w+)", "update_project"),
    ("DELETE", r"/api/projects/(\w+)", "delete_project"),
    ("GET", r"/api/projects/(\w+)/video", "get_video"),
    ("HEAD", r"/api/projects/(\w+)/video", "get_video"),
    ("GET", r"/api/projects/(\w+)/brief-file", "get_brief_file"),
    ("DELETE", r"/api/projects/(\w+)/brief-file", "delete_brief_file"),
    ("POST", r"/api/projects/(\w+)/uploads", "start_upload"),
    ("GET", r"/api/uploads/(\w+)", "upload_status"),
    ("PUT", r"/api/uploads/(\w+)", "upload_chunk"),
    ("DELETE", r"/api/uploads/(\w+)", "cancel_upload"),
    ("POST", r"/api/projects/(\w+)/check-link", "check_link"),
    ("DELETE", r"/api/projects/(\w+)/youtube", "delete_youtube"),
    ("POST", r"/api/projects/(\w+)/imports", "start_import"),
    ("GET", r"/api/imports/(\w+)", "import_status"),
    ("DELETE", r"/api/imports/(\w+)", "cancel_import"),
]
COMPILED = [(m, re.compile(f"^{p}$"), h) for m, p, h in ROUTES]


class Handler(BaseHTTPRequestHandler):
    server_version = f"WhopClippingStudio/{__version__}"
    protocol_version = "HTTP/1.1"
    store: Store  # set by make_server()
    imports: ImportManager
    timeout = 60  # seconds of silence before a dead phone connection is dropped

    def handle(self):
        # Phones drop connections all the time (tunnels, lock screen, switching apps).
        # That's normal here, so don't print a stack trace for it.
        try:
            super().handle()
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    # Quieter logs: one line per request, no noise for static files.
    def log_message(self, fmt, *args):
        if self.path.startswith("/api/"):
            sys.stderr.write(f"{self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}\n")

    # ----------------------------------------------------------- dispatching

    def _dispatch(self):
        url = urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        self.query = parse_qs(url.query)
        self._unread = None  # one handler object serves many keep-alive requests
        try:
            if not path.startswith("/api/"):
                if self.command in ("GET", "HEAD"):
                    return self._static(path)
                raise StoreError(405, "Method not allowed.")
            path_matched = False
            for method, pattern, handler in COMPILED:
                m = pattern.match(path)
                if m:
                    path_matched = True
                    if method == self.command:
                        return getattr(self, "h_" + handler)(*m.groups())
            if path_matched:
                raise StoreError(405, "Method not allowed.")
            # An unknown API address almost always means the page is newer than the
            # running server (code updated with `git pull` but the server not restarted).
            raise StoreError(404, UNKNOWN_ROUTE_MESSAGE, code="unknown_route",
                             server_version=__version__)
        except StoreError as e:
            self._drain_body()
            self._json({"error": e.message, **e.extra}, e.status)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as e:  # never leak a stack trace to the phone
            sys.stderr.write(f"Internal error: {e!r}\n")
            self._drain_body()
            self._json({"error": "Something went wrong on the server."}, 500)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _dispatch

    # ------------------------------------------------------------- helpers

    def _content_length(self) -> int:
        try:
            return max(int(self.headers.get("Content-Length") or 0), 0)
        except ValueError:
            raise StoreError(400, "Bad Content-Length.")

    def _drain_body(self):
        """Read and discard any unread request body so keep-alive stays in sync."""
        remaining = getattr(self, "_unread", None)
        if remaining is None:
            remaining = self._content_length() if self.command in ("POST", "PUT", "PATCH") else 0
        if remaining > 64 * 1024 * 1024:
            self.close_connection = True
            return
        while remaining > 0:
            block = self.rfile.read(min(remaining, 1024 * 1024))
            if not block:
                break
            remaining -= len(block)
        self._unread = 0

    def _read_json(self) -> dict:
        length = self._content_length()
        if length > MAX_JSON_BYTES:
            raise StoreError(413, "Request too large.")
        raw = self.rfile.read(length) if length else b"{}"
        self._unread = 0
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            raise StoreError(400, "Invalid JSON.")
        if not isinstance(data, dict):
            raise StoreError(400, "Expected a JSON object.")
        return data

    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def _json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str, allow_range: bool, download_name=None):
        size = path.stat().st_size
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get("Range") if allow_range else None
        if rng:
            m = re.match(r"^bytes=(\d*)-(\d*)$", rng.strip())
            if not m or (not m.group(1) and not m.group(2)):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:  # suffix range: last N bytes
                start = max(size - int(m.group(2)), 0)
            end = min(end, size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        if allow_range:
            self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download_name:
            safe = re.sub(r'[^\w.\- ]', "_", download_name)
            self.send_header("Content-Disposition", f'inline; filename="{safe}"')
        self._security_headers()
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                block = f.read(min(remaining, 1024 * 1024))
                if not block:
                    break
                self.wfile.write(block)
                remaining -= len(block)

    def _static(self, path: str):
        rel = "index.html" if path == "/" else path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if WEB_DIR not in target.parents or not target.is_file():
            # Unknown paths fall back to the app so links like /#/p/... still work.
            target = WEB_DIR / "index.html"
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix == ".webmanifest":
            ctype = "application/manifest+json"
        if ctype.startswith("text/") or ctype.endswith(("javascript", "json")):
            ctype += "; charset=utf-8"
        self._send_file(target, ctype, allow_range=False)

    # ------------------------------------------------------------ handlers

    def h_health(self):
        self._json({"ok": True, "version": __version__, "pid": os.getpid()})

    def h_storage(self):
        self._json(self.store.storage_info())

    def h_list_projects(self):
        self._json({"projects": self.store.list_projects(), "content_types": CONTENT_TYPES})

    def h_create_project(self):
        self._json(self.store.create_project(self._read_json()), 201)

    def _with_imports(self, project: dict) -> dict:
        project["active_import"] = self.imports.active_for(project["id"])
        project["last_import"] = self.imports.latest_for(project["id"])
        return project

    def h_get_project(self, pid):
        self._json(self._with_imports(self.store.get_project(pid)))

    def h_update_project(self, pid):
        self._json(self._with_imports(self.store.update_project(pid, self._read_json())))

    def h_delete_project(self, pid):
        self.store.get_project(pid)  # 404 first
        self.imports.cancel_for_project(pid)
        self.store.delete_project(pid)
        self._json({"deleted": True})

    def h_get_video(self, pid):
        path, ctype = self.store.file_path(pid, "video")
        self._send_file(path, ctype, allow_range=True)

    def h_get_brief_file(self, pid):
        path, ctype = self.store.file_path(pid, "brief")
        name = self.store.get_project(pid)["brief_file"]["original_name"]
        self._send_file(path, ctype, allow_range=True, download_name=name)

    def h_delete_brief_file(self, pid):
        self._json(self.store.remove_brief_file(pid))

    def h_start_upload(self, pid):
        self._json(self.store.start_upload(pid, self._read_json()), 201)

    def h_upload_status(self, uid):
        self._json(self.store.upload_status(uid))

    def h_upload_chunk(self, uid):
        try:
            offset = int(self.query.get("offset", [""])[0])
        except ValueError:
            raise StoreError(400, "Missing ?offset=")
        length = self._content_length()
        if length <= 0:
            raise StoreError(400, "Empty chunk.")
        self._unread = length
        result = self.store.write_chunk(uid, offset, length, self._counting_reader())
        self._json(result)

    def h_cancel_upload(self, uid):
        self.store.cancel_upload(uid)
        self._json({"cancelled": True})

    def h_check_link(self, pid):
        self.store.get_project(pid)
        info = parse_link(self._read_json().get("url"))
        if info["kind"] == "youtube":
            # Identify only. YouTube videos are never downloaded.
            ref = youtube_lookup(self.imports.fetcher(self.imports.config.youtube_timeout), info)
            project = self.store.set_youtube_reference(pid, ref)
            return self._json({"kind": "youtube", "youtube": ref,
                               "project": self._with_imports(project)})
        probe = probe_file(self.imports.fetcher(), info, download_anyway=False)
        self._json({"kind": info["kind"], "url": info["url"], "file": public_probe(probe)})

    def h_delete_youtube(self, pid):
        self._json(self._with_imports(self.store.remove_youtube_reference(pid)))

    def h_start_import(self, pid):
        self._json(self.imports.start(pid, self._read_json()), 201)

    def h_import_status(self, iid):
        self._json(self.imports.get(iid))

    def h_cancel_import(self, iid):
        self._json(self.imports.cancel(iid))

    def _counting_reader(self):
        handler = self

        class Reader:
            def read(self, n):
                block = handler.rfile.read(n)
                handler._unread = max(handler._unread - len(block), 0)
                return block

        return Reader()


def make_server(config: Config) -> ThreadingHTTPServer:
    store = Store(config)
    removed = store.cleanup_stale_uploads()
    if removed:
        sys.stderr.write(f"Removed {removed} unfinished upload(s) older than "
                         f"{config.stale_upload_hours}h.\n")
    imports = ImportManager(store, config)
    handler = type("BoundHandler", (Handler,), {"store": store, "imports": imports})
    server = ThreadingHTTPServer((config.host, config.port), handler)
    server.daemon_threads = True
    return server


def main():
    config = Config.from_env()
    server = make_server(config)
    host, port = server.server_address[:2]
    print(f"Whop Clipping Studio {__version__} running on http://{host}:{port}")
    print(f"Data folder: {config.data_dir}")
    print("In Codespaces: open the PORTS tab and open port "
          f"{port} in your browser. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
