"""Server-side imports of video files from links (direct, Dropbox, public Google Drive).

An import runs in a background thread on the server, so it keeps going while the
phone is locked. The phone polls for progress. YouTube links are never imported.
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from .config import Config
from .remote import (YOUTUBE_IMPORT_MESSAGE, Fetcher, LinkError, TransientError,
                     close_response, parse_link, probe_file, status_error, total_size)
from .storage import PERMISSION_MESSAGE, Store, StoreError, _new_id, _now, sniff_ok, valid_id

ACTIVE = ("checking", "downloading")
MAX_RETRIES = 5
SOURCE_NAMES = {"direct": "Direct link", "dropbox": "Dropbox", "google_drive": "Google Drive"}


class Cancelled(Exception):
    pass


class ImportManager:
    def __init__(self, store: Store, config: Config):
        self.store = store
        self.config = config
        self.dir = config.data_dir / "imports"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, dict] = {}
        self.cancel_flags: dict[str, threading.Event] = {}
        self.lock = threading.RLock()
        self._recover()

    def fetcher(self, timeout: float | None = None) -> Fetcher:
        return Fetcher(allow_private=self.config.allow_private_urls,
                       timeout=timeout or self.config.net_timeout)

    # ----------------------------------------------------------- bookkeeping

    def _recover(self):
        """After a restart, mark unfinished imports as interrupted; drop old records."""
        cutoff = _now() - 48 * 3600
        for meta in self.dir.glob("*.json"):
            try:
                job = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta.unlink(missing_ok=True)
                continue
            (self.dir / f"{meta.stem}.part").unlink(missing_ok=True)
            if job.get("updated_at", 0) < cutoff:
                meta.unlink(missing_ok=True)
                continue
            if job.get("status") in ACTIVE:
                job.update(status="error", updated_at=_now(),
                           error="The server restarted during this import. Tap Import again.")
                self._persist(job)
            self.jobs[job["id"]] = job
        for part in self.dir.glob("*.part"):
            if not (self.dir / f"{part.stem}.json").exists():
                part.unlink(missing_ok=True)

    def _persist(self, job: dict):
        path = self.dir / f"{job['id']}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(job), encoding="utf-8")
        os.replace(tmp, path)

    def _update(self, job: dict, persist: bool = True, **fields):
        with self.lock:
            job.update(fields, updated_at=_now())
            if persist:
                self._persist(job)

    @staticmethod
    def public(job: dict | None):
        return dict(job) if job else None

    def get(self, import_id: str) -> dict:
        if not valid_id(import_id) or import_id not in self.jobs:
            raise StoreError(404, "Import not found.")
        return self.public(self.jobs[import_id])

    def active_for(self, project_id: str):
        with self.lock:
            for job in self.jobs.values():
                if job["project_id"] == project_id and job["status"] in ACTIVE:
                    return self.public(job)
        return None

    def latest_for(self, project_id: str):
        with self.lock:
            jobs = [j for j in self.jobs.values() if j["project_id"] == project_id]
        return self.public(max(jobs, key=lambda j: j["created_at"])) if jobs else None

    # ------------------------------------------------------------- actions

    def start(self, project_id: str, fields: dict) -> dict:
        self.store.get_project(project_id)  # 404 if missing
        info = parse_link(fields.get("url"))
        if info["kind"] == "youtube":
            raise LinkError(YOUTUBE_IMPORT_MESSAGE, 422)
        if fields.get("permission_confirmed") is not True:
            raise StoreError(400, PERMISSION_MESSAGE)
        download_anyway = fields.get("download_anyway") is True
        with self.lock:
            if self.active_for(project_id):
                raise StoreError(409, "An import is already running for this project.")
            job = {
                "id": _new_id(),
                "project_id": project_id,
                "kind": info["kind"],
                "source_name": SOURCE_NAMES.get(info["kind"], "Link"),
                "url": info["url"],
                "status": "checking",
                "filename": None,
                "received": 0,
                "size": None,
                "error": None,
                "permission_confirmed_at": _now(),
                "download_anyway": download_anyway,
                "created_at": _now(),
                "updated_at": _now(),
            }
            self.jobs[job["id"]] = job
            self.cancel_flags[job["id"]] = threading.Event()
            self._persist(job)
        threading.Thread(target=self._run, args=(job, info, download_anyway),
                         daemon=True, name=f"import-{job['id']}").start()
        return self.public(job)

    def cancel(self, import_id: str) -> dict:
        job = self.jobs.get(import_id) if valid_id(import_id) else None
        if not job:
            raise StoreError(404, "Import not found.")
        flag = self.cancel_flags.get(import_id)
        if job["status"] in ACTIVE and flag:
            flag.set()
        return self.public(job)

    def cancel_for_project(self, project_id: str, wait: float = 5.0):
        ids = [j["id"] for j in list(self.jobs.values())
               if j["project_id"] == project_id and j["status"] in ACTIVE]
        for import_id in ids:
            self.cancel(import_id)
        deadline = time.time() + wait
        while ids and time.time() < deadline and any(
                self.jobs[i]["status"] in ACTIVE for i in ids):
            time.sleep(0.05)

    # ------------------------------------------------------------- worker

    def _check_cancel(self, job):
        if self.cancel_flags[job["id"]].is_set():
            raise Cancelled()

    def _sleep(self, job, seconds):
        if self.cancel_flags[job["id"]].wait(seconds):
            raise Cancelled()

    def _run(self, job: dict, info: dict, download_anyway: bool):
        part = self.dir / f"{job['id']}.part"
        try:
            fetcher = self.fetcher()
            probe = probe_file(fetcher, info, download_anyway=download_anyway)
            if probe["needs_confirmation"]:
                raise LinkError("Google Drive needs you to confirm “Download anyway” first.", 409)
            self._check_cancel(job)
            size = probe["size"]
            if size is not None and size > self.config.max_video_bytes:
                raise StoreError(413, "This video is larger than the "
                                 f"{self.config.max_video_bytes / 1024 ** 3:.0f} GB limit.")
            self._ensure_space(size or 0)
            self._update(job, status="downloading", filename=probe["filename"], size=size)
            self._download(job, fetcher, probe, part)
            with open(part, "rb") as f:
                head = f.read(64)
            if not sniff_ok("video", probe["ext"], head):
                raise LinkError("The downloaded file isn't a valid MP4/MOV video.", 422)
            self.store.attach_imported_video(
                job["project_id"], part, probe["ext"], probe["filename"],
                {"type": info["kind"], "url": info["url"],
                 "permission_confirmed_at": job["permission_confirmed_at"]})
            self._update(job, status="done", received=job["received"])
        except Cancelled:
            self._update(job, status="cancelled")
        except StoreError as e:
            self._update(job, status="error", error=e.message)
        except Exception as e:  # unexpected: log it, show a plain message
            sys.stderr.write(f"Import {job['id']} failed: {e!r}\n")
            self._update(job, status="error", error="Something went wrong during the import.")
        finally:
            part.unlink(missing_ok=True)
            self.cancel_flags.pop(job["id"], None)

    def _ensure_space(self, needed: int):
        free = shutil.disk_usage(self.config.data_dir).free
        if needed + self.config.disk_reserve_bytes > free:
            raise StoreError(507, "Not enough disk space for this video. Delete an old "
                             "project to free space.")

    def _download(self, job: dict, fetcher: Fetcher, probe: dict, part: Path):
        url, total, kind = probe["_fetch_url"], probe["size"], job["kind"]
        received, failures, last_save = 0, 0, 0.0
        part.write_bytes(b"")
        while True:
            self._check_cancel(job)
            headers = {"Range": f"bytes={received}-"} if received else {}
            attempt_start = received
            try:
                resp = fetcher.open(url, headers)
            except TransientError:
                resp = None
            if resp is not None:
                try:
                    if received and resp.status == 200:
                        received = 0  # the site ignored the resume request: start over
                        part.write_bytes(b"")
                    elif resp.status not in (200, 206):
                        if resp.status < 500:
                            raise status_error(resp.status, kind)
                        raise TransientError(f"HTTP {resp.status}")
                    ctype = (resp.getheader("Content-Type") or "").lower()
                    if "text/html" in ctype:
                        raise LinkError("The link stopped returning the video (it may have "
                                        "expired). Check the link again.", 422)
                    if total is None and not received:
                        total = total_size(resp)
                        self._update(job, size=total)
                    with open(part, "ab") as f:
                        while True:
                            self._check_cancel(job)
                            block = resp.read(1024 * 1024)
                            if not block:
                                break
                            f.write(block)
                            received += len(block)
                            if received > self.config.max_video_bytes:
                                raise StoreError(413, "This video is larger than the limit.")
                            if received % (256 * 1024 * 1024) < len(block):
                                self._ensure_space(0)
                            now = time.time()
                            self._update(job, persist=now - last_save > 2, received=received)
                            if now - last_save > 2:
                                last_save = now
                    if total is None or received >= total:
                        if total is not None and received > total:
                            raise LinkError("The file at this link changed while importing. "
                                            "Try again.", 422)
                        self._update(job, received=received)
                        return
                    raise TransientError("connection ended early")
                except (TransientError, OSError, http.client.HTTPException):
                    pass  # fall through to retry
                finally:
                    close_response(resp)
            failures = 1 if received > attempt_start else failures + 1  # progress resets the count
            if failures > MAX_RETRIES:
                raise StoreError(502, "The download kept failing. Check your link and try again later.")
            if not probe["resumable"]:
                received = 0
                part.write_bytes(b"")
            self._update(job, received=received)
            self._sleep(job, min(2 ** failures, 30))
