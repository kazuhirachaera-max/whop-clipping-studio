"""HTTP server built on Python's standard library only (no installs needed).

API (all JSON unless noted):
    GET    /api/health
    GET    /api/storage
    GET    /api/projects                      ?campaign=<cid>|unassigned to filter
    POST   /api/projects                      {name, content_type, brief_text, campaign_id?}
    GET    /api/projects/<pid>
    PATCH  /api/projects/<pid>                {name?, content_type?, brief_text?, campaign_id?,
                                               campaign_source_id?, caption_drafts?, performance?}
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

Campaigns (each one fully independent; see campaigns.py):
    GET    /api/campaigns                     list + categories, platforms
    POST   /api/campaigns                     {name, category, topic, creator}
    POST   /api/campaigns/example             add the editable example campaign
    GET    /api/campaigns/<cid>               full campaign + effective guidelines
    PATCH  /api/campaigns/<cid>               {name|category|topic|creator|status|brief|guidelines|rules|unclear}
    DELETE /api/campaigns/<cid>               move to Recently deleted (projects become Unassigned)
    POST   /api/campaigns/<cid>/duplicate     explicit copy
    POST   /api/campaigns/<cid>/sources       {url, label?}  (YouTube channels/videos, Drive, Dropbox, web)
    DELETE /api/campaigns/<cid>/sources/<sid>
    PUT    /api/campaigns/<cid>/brief-file?filename=…   raw file bytes
    GET    /api/campaigns/<cid>/brief-file
    DELETE /api/campaigns/<cid>/brief-file
    PUT    /api/campaigns/<cid>/logos?filename=…        raw PNG/JPG/WEBP bytes (SVG refused)
    GET    /api/campaigns/<cid>/logos/<lid>
    DELETE /api/campaigns/<cid>/logos/<lid>
    POST   /api/campaigns/<cid>/brief/suggestions       rule suggestions (nothing is applied)
    POST   /api/campaigns/<cid>/rules/apply             {section, field, op, value} one accepted change
    GET    /api/campaigns-trash               Recently deleted
    POST   /api/campaigns-trash/<cid>/restore
    GET    /api/projects/<pid>/compliance     compliance results (read-only)
    POST   /api/projects/<pid>/compliance/confirm            {check_id, decision: clear|problem, note}
    DELETE /api/projects/<pid>/compliance/confirm/<check_id> undo an answer
    POST   /api/projects/<pid>/compliance/review             {decision: proceed|hold, note}
    GET    /api/guidelines                    global guidelines
    PUT    /api/guidelines                    {items: [...]}
"""

from __future__ import annotations

import json
import mimetypes
import os
import time
import re
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .config import Config
from .campaigns import CampaignStore
from .guidelines import GuidelineStore
from . import compliance
from .brief_rules import find_rules
from .campaigns import CAMPAIGN_CATEGORIES, PLATFORMS
from .guidelines import effective_guidelines
from .imports import ImportManager
from .migrations import startup
from .remote import (handle_from_channel_url, parse_link, parse_source_link, probe_file,
                     public_probe, youtube_lookup)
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
    ("GET", r"/api/campaigns", "list_campaigns"),
    ("POST", r"/api/campaigns", "create_campaign"),
    ("POST", r"/api/campaigns/example", "create_example"),
    ("GET", r"/api/campaigns/(\w+)", "get_campaign"),
    ("PATCH", r"/api/campaigns/(\w+)", "update_campaign"),
    ("DELETE", r"/api/campaigns/(\w+)", "delete_campaign"),
    ("POST", r"/api/campaigns/(\w+)/duplicate", "duplicate_campaign"),
    ("POST", r"/api/campaigns/(\w+)/sources", "add_source"),
    ("DELETE", r"/api/campaigns/(\w+)/sources/(\w+)", "remove_source"),
    ("PUT", r"/api/campaigns/(\w+)/brief-file", "put_campaign_brief"),
    ("GET", r"/api/campaigns/(\w+)/brief-file", "get_campaign_brief"),
    ("DELETE", r"/api/campaigns/(\w+)/brief-file", "delete_campaign_brief"),
    ("PUT", r"/api/campaigns/(\w+)/logos", "add_logo"),
    ("GET", r"/api/campaigns/(\w+)/logos/(\w+)", "get_logo"),
    ("DELETE", r"/api/campaigns/(\w+)/logos/(\w+)", "delete_logo"),
    ("POST", r"/api/campaigns/(\w+)/brief/suggestions", "brief_suggestions"),
    ("POST", r"/api/campaigns/(\w+)/rules/apply", "apply_rule"),
    ("GET", r"/api/campaigns-trash", "list_trash"),
    ("POST", r"/api/campaigns-trash/(\w+)/restore", "restore_campaign"),
    ("GET", r"/api/projects/(\w+)/compliance", "get_compliance"),
    ("POST", r"/api/projects/(\w+)/compliance/confirm", "confirm_check"),
    ("DELETE", r"/api/projects/(\w+)/compliance/confirm/([\w.:-]+)", "undo_check"),
    ("POST", r"/api/projects/(\w+)/compliance/review", "review_compliance"),
    ("GET", r"/api/guidelines", "get_guidelines"),
    ("PUT", r"/api/guidelines", "put_guidelines"),
]
COMPILED = [(m, re.compile(f"^{p}$"), h) for m, p, h in ROUTES]


class Handler(BaseHTTPRequestHandler):
    server_version = f"WhopClippingStudio/{__version__}"
    protocol_version = "HTTP/1.1"
    store: Store  # set by make_server()
    imports: ImportManager
    campaigns: CampaignStore
    guidelines: GuidelineStore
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

    def _send_file(self, path: Path, content_type: str, allow_range: bool, download_name=None,
                   user_file: bool = False):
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
        if user_file and not content_type.startswith("application/pdf"):
            # Uploaded images and text are shown, never run: no scripts, plugins or outside
            # requests. (PDFs are left out: this policy would stop browsers showing them. They
            # are already signature-checked and can't be treated as web pages thanks to nosniff.)
            self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'; "
                                                        "style-src 'unsafe-inline'; sandbox")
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
        projects = self.store.list_projects()
        wanted = self.query.get("campaign", [None])[0]
        if wanted == "unassigned":
            projects = [p for p in projects if not p.get("campaign_id")]
        elif wanted:
            projects = [p for p in projects if p.get("campaign_id") == wanted]
        campaigns = [{"id": c["id"], "name": c["name"], "is_example": c["is_example"],
                      "status": c["status"], "category": c["category"]} for c in self.campaigns.list()]
        names = {c["id"]: c["name"] for c in campaigns}
        for p in projects:
            p["campaign_name"] = names.get(p.get("campaign_id"))
        self._json({"projects": projects, "content_types": CONTENT_TYPES, "campaigns": campaigns})

    def _existing_campaign(self, cid):
        if cid is None:
            return None
        if not isinstance(cid, str):
            raise StoreError(400, "Invalid campaign.")
        try:
            return self.campaigns.get(cid)
        except StoreError:
            raise StoreError(400, "That campaign doesn't exist (it may have been deleted).")

    def h_create_project(self):
        body = self._read_json()
        cid = body.pop("campaign_id", None)
        self._existing_campaign(cid)  # check before creating anything
        p = self.store.create_project(body)
        if cid:
            p = self.store.assign_campaign(p["id"], cid)
        self._json(self._with_imports(p), 201)

    def _with_imports(self, project: dict) -> dict:
        project["active_import"] = self.imports.active_for(project["id"])
        project["last_import"] = self.imports.latest_for(project["id"])
        # Only this project's own campaign is attached: rules never come from anywhere else.
        project["campaign"] = None
        project["source_match"] = None
        cid = project.get("campaign_id")
        if cid:
            try:
                project["campaign"] = self.campaigns.get(cid)
            except StoreError:
                project["campaign"] = None
        c = project["campaign"]
        ref = project.get("youtube_reference") or {}
        handle = handle_from_channel_url(ref.get("channel_url"))
        if c and handle:
            match = next((s for s in sorted(c["sources"], key=lambda s: s["type"] != "youtube_channel")
                          if (s.get("handle") or "").lower() == handle.lower()), None)
            project["source_match"] = {"handle": handle, "source_id": match["id"] if match else None}
        return project

    def h_get_project(self, pid):
        self._json(self._with_imports(self.store.get_project(pid)))

    def h_update_project(self, pid):
        body = self._read_json()
        if "campaign_id" in body:
            cid = body.pop("campaign_id")
            self._existing_campaign(cid)
            self.store.assign_campaign(pid, cid)
        source = body.get("campaign_source_id")
        if source not in (None, "other") and "campaign_source_id" in body:
            cid = self.store.get_project(pid).get("campaign_id")
            if not cid:
                raise StoreError(400, "Choose a campaign for this project first.")
            if source not in {s["id"] for s in self._existing_campaign(cid)["sources"]}:
                raise StoreError(400, "That source isn't one of this campaign's sources.")
        self._json(self._with_imports(self.store.update_project(pid, body)))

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
        self._send_file(path, ctype, allow_range=True, download_name=name, user_file=True)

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

    # ---------------------------------------------------------------- campaigns

    def _campaign(self, cid: str) -> dict:
        c = self.campaigns.get(cid)
        c["effective_guidelines"] = effective_guidelines(self.guidelines.list(), c["guidelines"])
        return c

    def h_list_campaigns(self):
        self._json({"campaigns": self.campaigns.list(), "categories": CAMPAIGN_CATEGORIES,
                    "platforms": list(PLATFORMS), "trash_count": len(self.campaigns.list_trash())})

    def h_create_campaign(self):
        c = self.campaigns.create(self._read_json())
        self._json(self._campaign(c["id"]), 201)

    def h_create_example(self):
        c = self.campaigns.create_example()
        self._json(self._campaign(c["id"]), 201)

    def h_get_campaign(self, cid):
        self._json(self._campaign(cid))

    def h_update_campaign(self, cid):
        self.campaigns.update(cid, self._read_json())
        self._json(self._campaign(cid))

    def h_delete_campaign(self, cid):
        self._json(self.campaigns.delete(cid))

    def h_duplicate_campaign(self, cid):
        body = self._read_json()
        c = self.campaigns.duplicate(cid, copy_logos=body.get("copy_logos") is True)
        self._json(self._campaign(c["id"]), 201)

    def h_add_source(self, cid):
        body = self._read_json()
        current = self.campaigns.get(cid)
        info = parse_source_link(body.get("url"))
        if info["url"].lower() in {s["url"].lower() for s in current["sources"]}:
            raise StoreError(409, "This source is already in the list.")
        source = {"type": info["type"], "url": info["url"], "handle": info["handle"],
                  "label": str(body.get("label") or "").strip() or info["label"]}
        if info["type"] == "youtube_channel":
            source["check"] = {"status": "saved",
                               "details": "Saved by its address. YouTube has no free way to look "
                                          "up channel details, so the name isn't checked."}
        elif info["type"] == "youtube_video":
            ref = youtube_lookup(self.imports.fetcher(self.imports.config.youtube_timeout),
                                 info["video_info"])
            source["title"] = ref["title"]
            source["handle"] = handle_from_channel_url(ref.get("channel_url"))
            if ref["channel"] and not body.get("label"):
                source["label"] = f"YouTube video by {ref['channel']}"
            source["check"] = {"status": ref["status"],
                               "details": ref.get("lookup") or ref.get("message") or ""}
        else:
            source["check"] = {"status": "saved", "details": "Saved as a reference; nothing was downloaded."}
        self.campaigns.add_source(cid, source)
        self._json(self._campaign(cid), 201)

    def h_remove_source(self, cid, sid):
        self.campaigns.remove_source(cid, sid)
        self._json(self._campaign(cid))

    def h_put_campaign_brief(self, cid):
        length = self._content_length()
        if length > self.campaigns.config.campaign_brief_max_bytes:
            self.close_connection = True  # don't read a huge body we will refuse anyway
            raise StoreError(413, "Brief files can be up to "
                             f"{self.campaigns.config.campaign_brief_max_bytes // (1024 * 1024)} MB.")
        self._unread = length
        filename = self.query.get("filename", [""])[0]
        self.campaigns.save_brief_file(cid, filename, self._counting_reader(), length)
        self._json(self._campaign(cid))

    def h_get_campaign_brief(self, cid):
        path, ctype, name = self.campaigns.brief_file(cid)
        self._send_file(path, ctype, allow_range=True, download_name=name, user_file=True)

    def h_delete_campaign_brief(self, cid):
        self.campaigns.remove_brief_file(cid)
        self._json(self._campaign(cid))

    def h_add_logo(self, cid):
        length = self._content_length()
        if length > self.campaigns.config.logo_max_bytes:
            self.close_connection = True  # don't read a huge body we will refuse anyway
            raise StoreError(413, "Logos can be up to "
                             f"{self.campaigns.config.logo_max_bytes // (1024 * 1024)} MB.")
        self._unread = length
        filename = self.query.get("filename", [""])[0]
        self.campaigns.add_logo(cid, filename, self._counting_reader(), length)
        self._json(self._campaign(cid), 201)

    def h_get_logo(self, cid, lid):
        path, mime = self.campaigns.logo_file(cid, lid)
        self._send_file(path, mime, allow_range=False, user_file=True)

    def h_delete_logo(self, cid, lid):
        self.campaigns.remove_logo(cid, lid)
        self._json(self._campaign(cid))

    def h_brief_suggestions(self, cid):
        self._read_json()
        c = self.campaigns.get(cid)
        text, note = self.campaigns.brief_text_for_rules(cid)
        result = find_rules(text, c["rules"])
        existing = {u["text"].lower() for u in c["unclear"]}
        for u in result["unclear"]:
            u["already"] = u["text"].lower() in existing
        result["note"] = note
        result["empty"] = not text.strip()
        self._json(result)

    def h_apply_rule(self, cid):
        body = self._read_json()
        self.campaigns.apply_rule(cid, str(body.get("section") or ""), str(body.get("field") or ""),
                                  body.get("value"), str(body.get("op") or ""))
        self._json(self._campaign(cid))

    def h_list_trash(self):
        self._json({"campaigns": self.campaigns.list_trash(),
                    "days": self.campaigns.config.trash_days})

    def h_restore_campaign(self, cid):
        self._json(self.campaigns.restore(cid))

    # ---------------------------------------------------------------- compliance

    def _compliance(self, pid: str) -> tuple[dict, dict]:
        """Evaluate without writing anything. Uses only this project's own campaign."""
        project = self.store.get_project(pid)
        campaign = None
        if project.get("campaign_id"):
            try:
                campaign = self.campaigns.get(project["campaign_id"])
            except StoreError:
                campaign = None
        overrides = campaign["guidelines"] if campaign else {}
        guidelines = effective_guidelines(self.guidelines.list(), overrides)
        same = [p for p in self.store.list_projects()
                if campaign and p.get("campaign_id") == campaign["id"] and p["id"] != pid]
        result = compliance.evaluate(project, campaign, guidelines, same)
        result["review"] = compliance.review_status(project, result)
        result["campaign_name"] = campaign["name"] if campaign else None
        result["auto_approval"] = False  # the app never approves or posts anything
        return project, result

    def h_get_compliance(self, pid):
        self._json(self._compliance(pid)[1])

    def h_confirm_check(self, pid):
        body = self._read_json()
        check_id = str(body.get("check_id") or "")
        decision = body.get("decision")
        if decision not in ("clear", "problem"):
            raise StoreError(400, "Answer must be “clear” (passes) or “problem” (fails).")
        project, result = self._compliance(pid)
        check = next((c for c in result["checks"] if c["id"] == check_id), None)
        if not check:
            raise StoreError(404, "That check doesn't apply to this project (it may have changed).")
        if not check["confirmable"]:
            raise StoreError(400, "This check is automatic and can't be answered by hand.")
        note = str(body.get("note") or "").strip()[:500]
        self.store.set_confirmation(pid, check_id, {
            "decision": decision, "note": note, "at": time.time(),
            "campaign_id": result["campaign_id"], "rule_hash": check["rule_hash"]})
        self._json(self._compliance(pid)[1])

    def h_undo_check(self, pid, check_id):
        if len(check_id) > 100:
            raise StoreError(400, "Invalid check.")
        self.store.get_project(pid)
        self.store.set_confirmation(pid, check_id, None)
        self._json(self._compliance(pid)[1])

    def h_review_compliance(self, pid):
        body = self._read_json()
        decision = body.get("decision")
        if decision not in ("proceed", "hold"):
            raise StoreError(400, "Choose “ready to proceed” or “not ready yet”.")
        project, result = self._compliance(pid)
        if decision == "proceed" and result["mandatory_failures"]:
            raise StoreError(409, f"{result['mandatory_failures']} required check(s) failed. Fix them "
                                  "before marking this ready, or mark it “not ready yet”.")
        self.store.set_review(pid, {"decision": decision, "note": str(body.get("note") or "").strip()[:500],
                                    "at": time.time(), "fingerprint": result["fingerprint"],
                                    "campaign_id": result["campaign_id"], "overall": result["overall"]})
        self._json(self._compliance(pid)[1])

    def h_get_guidelines(self):
        self._json({"items": self.guidelines.list()})

    def h_put_guidelines(self):
        self._json({"items": self.guidelines.replace(self._read_json().get("items"))})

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
    guidelines = GuidelineStore(config)
    campaigns = CampaignStore(config, store)
    report = startup(config, store, campaigns, guidelines)
    if report["backup"]:
        sys.stderr.write(f"Made a first automatic backup: {report['backup']}\n")
    if report["purged"]:
        sys.stderr.write(f"Removed {len(report['purged'])} campaign(s) from Recently deleted "
                         "(backed up first).\n")
    handler = type("BoundHandler", (Handler,), {"store": store, "imports": imports,
                                                "campaigns": campaigns, "guidelines": guidelines})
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
