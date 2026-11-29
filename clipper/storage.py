"""Projects and resumable uploads, stored as plain files on disk.

Layout under the data directory:
    projects/<project_id>/project.json   project settings + file info
    projects/<project_id>/video.<ext>    the uploaded source video
    projects/<project_id>/brief.<ext>    the project's notes file (optional; formerly "brief")
    projects/<project_id>/project.v1.bak.json  one-time copy made before a v1 file is upgraded
    uploads/<upload_id>.json             an upload in progress
    uploads/<upload_id>.part             bytes received so far

Project files are upgraded lazily: an older project.json is read with new fields filled in
memory, and only rewritten (after a one-time .bak copy) when the project is next saved.
Nothing is removed from a project during an upgrade.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from .config import Config

CONTENT_TYPES = {
    "gaming": "Gaming",
    "gta6": "GTA 6",  # kept for projects created before campaigns existed
    "podcast": "Podcast",
    "interview": "Interview",
    "business": "Business",
    "motivation_lifestyle": "Motivation & lifestyle",
    "education": "Education",
    "influencer": "Influencers & creators",
    "product_promotion": "Product promotion",
    "general": "General",
    "other": "Other",
}

PROJECT_SCHEMA_VERSION = 2
CAPTION_PLATFORMS = ("tiktok", "instagram", "youtube")


def project_defaults() -> dict:
    """Fields added in schema 2. Fresh objects every call (never shared between projects)."""
    return {
        "campaign_id": None,
        "campaign_source_id": None,
        "caption_drafts": {k: "" for k in CAPTION_PLATFORMS},
        "performance": [],
        "compliance_confirmations": {},
        "compliance_review": None,
        "youtube_reference": None,
    }


def upgrade_project(project: dict) -> dict:
    """Add any missing schema-2 fields in place. Never removes or changes existing values."""
    for key, value in project_defaults().items():
        project.setdefault(key, value)
    if isinstance(project.get("caption_drafts"), dict):
        for k in CAPTION_PLATFORMS:
            project["caption_drafts"].setdefault(k, "")
    project["schema_version"] = PROJECT_SCHEMA_VERSION
    return project

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v"}
BRIEF_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".heic", ".webp", ".txt", ".md"}

MIME_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".heic": "image/heic",
    ".webp": "image/webp",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}

PERMISSION_MESSAGE = ("Please tick the box to confirm you own this video or have permission "
                      "to use it for this campaign.")

SOURCE_LABELS = {
    "upload": "Uploaded from your device",
    "direct": "Imported from a direct link",
    "dropbox": "Imported from Dropbox",
    "google_drive": "Imported from Google Drive",
}

_ID_RE = re.compile(r"^[a-f0-9]{16}$")
MAX_CAPTION_LEN = 5000
MAX_POSTS = 100
POST_PLATFORMS = ("tiktok", "instagram", "youtube", "x", "facebook", "snapchat")
POST_NUMBERS = ("views", "likes", "comments", "shares", "saves", "followers", "reach")
MAX_NAME_LEN = 120
MAX_BRIEF_TEXT_LEN = 50_000


class StoreError(Exception):
    """An error that is safe to show to the user, with an HTTP status."""

    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


def _new_id() -> str:
    return secrets.token_hex(8)


def _now() -> float:
    return time.time()


def valid_id(value: str) -> bool:
    return bool(_ID_RE.match(value or ""))


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def safe_child(base: Path, *parts: str) -> Path:
    """Join `parts` onto `base`, refusing anything that could leave `base`.

    Each part must be a single plain name: no separators, no "." / "..", no NUL,
    no absolute paths. The result must also not pass through a symlink.
    """
    base_resolved = Path(base).resolve()
    for part in parts:
        if (not isinstance(part, str) or not part or part in (".", "..") or "/" in part
                or "\\" in part or "\x00" in part or part.startswith("~")
                or "%2e" in part.lower() or "%2f" in part.lower()):
            raise StoreError(400, "Invalid file or folder name.")
    target = base_resolved.joinpath(*parts)
    if target.resolve() != target or base_resolved not in target.parents:
        raise StoreError(400, "Invalid file or folder name.")
    return target


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def sniff_ok(kind: str, ext: str, head: bytes) -> bool:
    """Check the first bytes of a file match its extension (stops renamed junk)."""
    if kind == "video":
        # MP4 / MOV / M4V are all ISO base-media files: bytes 4..8 are "ftyp"
        # (some QuickTime files start with a "wide" or "mdat" atom instead).
        return head[4:8] in (b"ftyp", b"wide", b"mdat", b"moov", b"free")
    if ext == ".pdf":
        return head.startswith(b"%PDF")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".heic":
        return head[4:8] == b"ftyp"
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext in (".txt", ".md"):
        try:
            head.decode("utf-8")
            return True
        except UnicodeDecodeError:
            # The first 64 bytes may cut a multi-byte character in half.
            try:
                head[:-3].decode("utf-8")
                return True
            except UnicodeDecodeError:
                return False
    return False


class Store:
    def __init__(self, config: Config):
        self.config = config
        self.projects_dir = config.data_dir / "projects"
        self.uploads_dir = config.data_dir / "uploads"
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- projects

    def _project_dir(self, project_id: str) -> Path:
        if not valid_id(project_id):
            raise StoreError(404, "Project not found.")
        return self.projects_dir / project_id

    def _load(self, project_id: str) -> dict:
        path = self._project_dir(project_id) / "project.json"
        if not path.exists():
            raise StoreError(404, "Project not found.")
        return _read_json(path)

    def _save(self, project: dict) -> None:
        pdir = self._project_dir(project["id"])
        path = pdir / "project.json"
        if (project.get("schema_version") or 1) < PROJECT_SCHEMA_VERSION and path.exists():
            backup = pdir / "project.v1.bak.json"
            if not backup.exists():
                shutil.copy2(path, backup)  # one-time copy of the original file
        upgrade_project(project)
        project["updated_at"] = _now()
        _write_json(path, project)

    @staticmethod
    def _clean_fields(fields: dict, partial: bool) -> dict:
        out = {}
        if "name" in fields or not partial:
            name = str(fields.get("name") or "").strip()
            if not name:
                raise StoreError(400, "Please give the project a name.")
            if len(name) > MAX_NAME_LEN:
                raise StoreError(400, f"Name must be {MAX_NAME_LEN} characters or fewer.")
            out["name"] = name
        if "content_type" in fields or not partial:
            ctype = str(fields.get("content_type") or "general")
            if ctype not in CONTENT_TYPES:
                raise StoreError(400, "Unknown content type.")
            out["content_type"] = ctype
        if "brief_text" in fields or not partial:
            text = str(fields.get("brief_text") or "")
            if len(text) > MAX_BRIEF_TEXT_LEN:
                raise StoreError(400, f"Brief text must be {MAX_BRIEF_TEXT_LEN} characters or fewer.")
            out["brief_text"] = text
        return out

    @staticmethod
    def _public(project: dict) -> dict:
        p = upgrade_project(json.loads(json.dumps(project)))  # defaults in memory only
        has_brief = bool(p.get("brief_text", "").strip()) or bool(p.get("brief_file"))
        p["has_video"] = bool(p.get("video"))
        p["has_brief"] = has_brief
        p["ready"] = p["has_video"] and has_brief
        p["content_type_label"] = CONTENT_TYPES.get(p.get("content_type"), "General")
        p.setdefault("youtube_reference", None)
        if p.get("video") and p["video"].get("source"):
            p["video"] = {**p["video"], "source_label":
                          SOURCE_LABELS.get(p["video"]["source"].get("type"), "Added")}
        return p

    def create_project(self, fields: dict) -> dict:
        clean = self._clean_fields(fields, partial=False)
        with self._lock:
            pid = _new_id()
            self._project_dir(pid).mkdir(parents=True)
            now = _now()
            project = {
                "id": pid,
                "schema_version": PROJECT_SCHEMA_VERSION,
                "created_at": now,
                "updated_at": now,
                "video": None,
                "brief_file": None,
                **project_defaults(),
                **clean,
            }
            self._save(project)
        return self._public(project)

    def list_projects(self) -> list[dict]:
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        out = []
        for d in self.projects_dir.iterdir():
            if d.is_dir() and valid_id(d.name) and (d / "project.json").exists():
                try:
                    out.append(self._public(_read_json(d / "project.json")))
                except (OSError, ValueError):
                    continue
        out.sort(key=lambda p: p.get("created_at", 0), reverse=True)
        return out

    def get_project(self, project_id: str) -> dict:
        return self._public(self._load(project_id))

    @staticmethod
    def _clean_captions(value) -> dict:
        if not isinstance(value, dict) or set(value) - set(CAPTION_PLATFORMS):
            raise StoreError(400, "Caption drafts must be text for TikTok, Instagram and YouTube.")
        out = {}
        for k in CAPTION_PLATFORMS:
            text = value.get(k, "")
            if not isinstance(text, str):
                raise StoreError(400, "Caption drafts must be text.")
            text = text.replace("\r\n", "\n").replace("\x00", "")
            if len(text) > MAX_CAPTION_LEN:
                raise StoreError(400, f"Caption drafts must be {MAX_CAPTION_LEN} characters or fewer.")
            out[k] = text
        return out

    @staticmethod
    def _clean_performance(entries) -> list:
        """Post statistics typed in by the user after posting. Nothing is fetched or posted."""
        import datetime as _dt
        if not isinstance(entries, list) or len(entries) > MAX_POSTS:
            raise StoreError(400, f"Post stats must be a list of at most {MAX_POSTS} posts.")
        out = []
        allowed = {"id", "platform", "post_url", "posted_at", "audience_tier_confirmed", "note", *POST_NUMBERS}
        for i, e in enumerate(entries):
            where = f"Post {i + 1}"
            if not isinstance(e, dict) or set(e) - allowed:
                raise StoreError(400, f"{where}: unknown field.")
            if e.get("platform") not in POST_PLATFORMS:
                raise StoreError(400, f"{where}: choose a platform.")
            url = str(e.get("post_url") or "").strip()
            if url and (len(url) > 2048 or not re.match(r"^https?://[^\s]+$", url)):
                raise StoreError(400, f"{where}: the post link must start with https://")
            date = e.get("posted_at") or None
            if date is not None:
                try:
                    date = _dt.date.fromisoformat(str(date)).isoformat()
                except ValueError:
                    raise StoreError(400, f"{where}: the date must look like 2026-12-31.")
            nums = {}
            for k in POST_NUMBERS:
                v = e.get(k)
                if v in (None, ""):
                    nums[k] = None
                    continue
                if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not 0 <= v <= 10**12:
                    raise StoreError(400, f"{where}: {k} must be a whole number of 0 or more.")
                nums[k] = int(v)
            tier = e.get("audience_tier_confirmed", False)
            if not isinstance(tier, bool):
                raise StoreError(400, f"{where}: audience tier confirmation must be yes or no.")
            pid = e.get("id") or _new_id()
            if not valid_id(pid):
                raise StoreError(400, f"{where}: invalid id.")
            note = str(e.get("note") or "").strip()[:300]
            out.append({"id": pid, "platform": e["platform"], "post_url": url, "posted_at": date,
                        **nums, "audience_tier_confirmed": tier, "note": note})
        return out

    def update_project(self, project_id: str, fields: dict) -> dict:
        fields = dict(fields) if isinstance(fields, dict) else {}
        duration = fields.pop("video_duration_seconds", None)
        width = fields.pop("video_width", None)
        height = fields.pop("video_height", None)
        captions = self._clean_captions(fields.pop("caption_drafts")) if "caption_drafts" in fields else None
        posts = self._clean_performance(fields.pop("performance")) if "performance" in fields else None
        has_source = "campaign_source_id" in fields
        source_id = fields.pop("campaign_source_id", None)
        if has_source and source_id not in (None, "other") and not valid_id(source_id):
            raise StoreError(400, "Invalid campaign source.")
        clean = self._clean_fields(fields, partial=True)
        with self._lock:
            project = self._load(project_id)
            project.update(clean)
            if captions is not None:
                project["caption_drafts"] = captions
            if posts is not None:
                project["performance"] = posts
            if has_source:
                project["campaign_source_id"] = source_id
            if width is not None or height is not None:
                # The phone reads the SOURCE video's size; it says nothing about final clips.
                ok = all(isinstance(v, int) and not isinstance(v, bool) and 16 <= v <= 16384
                         for v in (width, height))
                if not ok or not project.get("video"):
                    raise StoreError(400, "Invalid video size.")
                project["video"]["width"] = width
                project["video"]["height"] = height
            if duration is not None:
                # The phone reads the length of an imported video and reports it back.
                try:
                    duration = float(duration)
                except (TypeError, ValueError):
                    raise StoreError(400, "Invalid video length.")
                if not project.get("video") or not (0 < duration < 7 * 24 * 3600):
                    raise StoreError(400, "Invalid video length.")
                project["video"]["duration_seconds"] = round(duration, 2)
            self._save(project)
        return self._public(project)

    # ------------------------------------------------ campaign links (data layer)

    def assign_campaign(self, project_id: str, campaign_id: str | None) -> dict:
        """Link a project to a campaign (or None). Confirmations made under the previous
        campaign no longer apply, so they are cleared."""
        if campaign_id is not None and not valid_id(campaign_id):
            raise StoreError(400, "Invalid campaign.")
        with self._lock:
            project = self._load(project_id)
            if project.get("campaign_id") != campaign_id:
                project["campaign_id"] = campaign_id
                project["campaign_source_id"] = None
                project["compliance_confirmations"] = {}
                project.pop("former_campaign_id", None)
                project.pop("former_campaign_name", None)
            self._save(project)
        return self._public(project)

    # ------------------------------------------------ compliance (only these two fields)

    def set_confirmation(self, project_id: str, check_id: str, entry: dict | None) -> dict:
        """Store or remove (entry=None) one manual confirmation. Nothing else is changed."""
        with self._lock:
            project = self._load(project_id)
            confirmations = dict(project.get("compliance_confirmations") or {})
            if entry is None:
                confirmations.pop(check_id, None)
            else:
                confirmations[check_id] = entry
            project["compliance_confirmations"] = confirmations
            self._save(project)
        return self._public(project)

    def set_review(self, project_id: str, review: dict) -> dict:
        with self._lock:
            project = self._load(project_id)
            project["compliance_review"] = review
            self._save(project)
        return self._public(project)

    def unassign_campaign(self, campaign_id: str, campaign_name: str) -> int:
        """Called when a campaign moves to Recently deleted. Projects are kept, never deleted."""
        count = 0
        with self._lock:
            for p in self.list_projects():
                if p.get("campaign_id") == campaign_id:
                    project = self._load(p["id"])
                    project.update(campaign_id=None, campaign_source_id=None,
                                   compliance_confirmations={},
                                   former_campaign_id=campaign_id,
                                   former_campaign_name=campaign_name)
                    self._save(project)
                    count += 1
        return count

    def relink_campaign(self, campaign_id: str) -> int:
        """Called when a campaign is restored: re-link projects it unassigned, unless the
        user has assigned them to another campaign since."""
        count = 0
        with self._lock:
            for p in self.list_projects():
                if p.get("campaign_id") is None and p.get("former_campaign_id") == campaign_id:
                    project = self._load(p["id"])
                    project["campaign_id"] = campaign_id
                    project.pop("former_campaign_id", None)
                    project.pop("former_campaign_name", None)
                    self._save(project)
                    count += 1
        return count

    def set_youtube_reference(self, project_id: str, reference: dict) -> dict:
        with self._lock:
            project = self._load(project_id)
            project["youtube_reference"] = {**reference, "saved_at": _now()}
            self._save(project)
        return self._public(project)

    def remove_youtube_reference(self, project_id: str) -> dict:
        with self._lock:
            project = self._load(project_id)
            project["youtube_reference"] = None
            self._save(project)
        return self._public(project)

    def delete_project(self, project_id: str) -> None:
        with self._lock:
            pdir = self._project_dir(project_id)
            if not pdir.exists():
                raise StoreError(404, "Project not found.")
            # Drop any unfinished uploads that belong to this project.
            for meta_path in self.uploads_dir.glob("*.json"):
                try:
                    if _read_json(meta_path).get("project_id") == project_id:
                        self._remove_upload(meta_path.stem)
                except (OSError, ValueError):
                    continue
            shutil.rmtree(pdir)

    def remove_brief_file(self, project_id: str) -> dict:
        with self._lock:
            project = self._load(project_id)
            info = project.get("brief_file")
            if info:
                (self._project_dir(project_id) / info["stored_name"]).unlink(missing_ok=True)
                project["brief_file"] = None
                self._save(project)
        return self._public(project)

    def file_path(self, project_id: str, kind: str) -> tuple[Path, str]:
        project = self._load(project_id)
        info = project.get("video" if kind == "video" else "brief_file")
        if not info:
            raise StoreError(404, "No file uploaded yet.")
        path = self._project_dir(project_id) / info["stored_name"]
        if not path.exists():
            raise StoreError(404, "File is missing on disk.")
        ext = Path(info["stored_name"]).suffix.lower()
        return path, MIME_TYPES.get(ext, "application/octet-stream")

    # ----------------------------------------------------------------- uploads

    def _upload_paths(self, upload_id: str) -> tuple[Path, Path]:
        if not valid_id(upload_id):
            raise StoreError(404, "Upload not found.")
        return self.uploads_dir / f"{upload_id}.json", self.uploads_dir / f"{upload_id}.part"

    def _remove_upload(self, upload_id: str) -> None:
        meta, part = self._upload_paths(upload_id)
        meta.unlink(missing_ok=True)
        part.unlink(missing_ok=True)

    def start_upload(self, project_id: str, fields: dict) -> dict:
        self._load(project_id)  # 404 if the project is gone
        kind = fields.get("kind")
        if kind not in ("video", "brief"):
            raise StoreError(400, "Upload kind must be 'video' or 'brief'.")
        filename = os.path.basename(str(fields.get("filename") or "")).strip()
        ext = Path(filename).suffix.lower()
        if kind == "video" and fields.get("permission_confirmed") is not True:
            raise StoreError(400, PERMISSION_MESSAGE)
        allowed = VIDEO_EXTENSIONS if kind == "video" else BRIEF_EXTENSIONS
        if ext not in allowed:
            nice = ", ".join(sorted(e.lstrip(".").upper() for e in allowed))
            raise StoreError(415, f"That file type isn't supported. Use: {nice}.")
        try:
            size = int(fields.get("size"))
        except (TypeError, ValueError):
            raise StoreError(400, "File size is missing.")
        limit = self.config.max_video_bytes if kind == "video" else self.config.max_brief_bytes
        if size <= 0:
            raise StoreError(400, "The file is empty.")
        if size > limit:
            raise StoreError(413, f"File is too large (limit {limit / 1024 ** 3:.1f} GB).")

        free = shutil.disk_usage(self.config.data_dir).free
        if size + self.config.disk_reserve_bytes > free:
            raise StoreError(
                507,
                f"Not enough disk space: need {size / 1024 ** 3:.2f} GB, "
                f"{max(free - self.config.disk_reserve_bytes, 0) / 1024 ** 3:.2f} GB available. "
                "Delete an old project to free space.",
            )

        duration = fields.get("duration_seconds")
        try:
            duration = round(float(duration), 2) if duration is not None else None
        except (TypeError, ValueError):
            duration = None

        upload_id = _new_id()
        meta = {
            "id": upload_id,
            "project_id": project_id,
            "kind": kind,
            "filename": filename,
            "ext": ext,
            "size": size,
            "duration_seconds": duration,
            "created_at": _now(),
        }
        if kind == "video":
            meta["permission_confirmed_at"] = _now()
        meta_path, part_path = self._upload_paths(upload_id)
        with self._lock:
            part_path.touch()
            _write_json(meta_path, meta)
        return {"upload_id": upload_id, "offset": 0, "size": size,
                "chunk_bytes": self.config.chunk_bytes}

    def upload_status(self, upload_id: str) -> dict:
        meta_path, part_path = self._upload_paths(upload_id)
        if not meta_path.exists():
            raise StoreError(404, "Upload not found (it may have finished or expired).")
        meta = _read_json(meta_path)
        offset = part_path.stat().st_size if part_path.exists() else 0
        return {"upload_id": upload_id, "offset": offset, "size": meta["size"],
                "project_id": meta["project_id"], "kind": meta["kind"],
                "chunk_bytes": self.config.chunk_bytes}

    def write_chunk(self, upload_id: str, offset: int, length: int, reader) -> dict:
        """Append `length` bytes from `reader` at `offset`. Finalises when complete."""
        meta_path, part_path = self._upload_paths(upload_id)
        if length > self.config.max_chunk_bytes:
            raise StoreError(413, "Chunk too large.")
        if not meta_path.exists():
            raise StoreError(404, "Upload not found (it may have finished or expired).")
        # Receive the whole chunk BEFORE taking the lock. On a phone, a connection can
        # die silently; a stalled request must never block the retry that follows it.
        buf = bytearray()
        while len(buf) < length:
            block = reader.read(min(1024 * 1024, length - len(buf)))
            if not block:
                break
            buf += block
        with self._lock:
            if not meta_path.exists():
                raise StoreError(404, "Upload not found (it may have finished or expired).")
            meta = _read_json(meta_path)
            if not part_path.exists():
                part_path.touch()
            current = part_path.stat().st_size
            if len(buf) != length:
                raise StoreError(400, "Chunk was cut off; please retry.", offset=current)
            if offset != current:
                # The phone and server disagree (e.g. a retried chunk); tell it where to resume.
                raise StoreError(409, "Offset mismatch.", offset=current)
            if current + length > meta["size"]:
                raise StoreError(400, "Chunk goes past the end of the file.")
            with open(part_path, "ab") as f:
                f.write(buf)
            new_offset = current + length
            if new_offset < meta["size"]:
                return {"offset": new_offset, "size": meta["size"], "complete": False}
            project = self._finalize(meta, part_path)
            meta_path.unlink(missing_ok=True)
            return {"offset": new_offset, "size": meta["size"], "complete": True,
                    "project": self._public(project)}

    def _finalize(self, meta: dict, part_path: Path) -> dict:
        with open(part_path, "rb") as f:
            head = f.read(64)
        if not sniff_ok(meta["kind"], meta["ext"], head):
            part_path.unlink(missing_ok=True)
            self._upload_paths(meta["id"])[0].unlink(missing_ok=True)
            raise StoreError(422, "That file doesn't look like a valid "
                             f"{meta['ext'].lstrip('.').upper()} file.")
        extra = {}
        if meta["kind"] == "video":
            extra = {"duration_seconds": meta.get("duration_seconds"),
                     "source": {"type": "upload",
                                "permission_confirmed_at": meta.get("permission_confirmed_at")}}
        return self._attach(meta["project_id"], meta["kind"], meta["ext"],
                            meta["filename"], meta["size"], part_path, extra)

    def _attach(self, project_id: str, kind: str, ext: str, original_name: str,
                size: int, src_path: Path, extra: dict) -> dict:
        """Move a finished file into the project, replacing any previous one."""
        project = self._load(project_id)
        pdir = self._project_dir(project_id)
        key = "video" if kind == "video" else "brief_file"
        stored_name = ("video" if kind == "video" else "brief") + ext
        old = project.get(key)
        if old:
            (pdir / old["stored_name"]).unlink(missing_ok=True)
        os.replace(src_path, pdir / stored_name)
        project[key] = {
            "original_name": original_name,
            "stored_name": stored_name,
            "size": size,
            "uploaded_at": _now(),
            **extra,
        }
        self._save(project)
        return project

    def attach_imported_video(self, project_id: str, src_path: Path, ext: str,
                              original_name: str, source: dict) -> dict:
        """Used by link imports once the whole file is on disk and checked."""
        with self._lock:
            size = src_path.stat().st_size
            project = self._attach(project_id, "video", ext, original_name, size, src_path,
                                   {"duration_seconds": None, "source": source})
        return self._public(project)

    def cancel_upload(self, upload_id: str) -> None:
        with self._lock:
            self._remove_upload(upload_id)

    def cleanup_stale_uploads(self) -> int:
        cutoff = _now() - self.config.stale_upload_hours * 3600
        removed = 0
        for meta_path in self.uploads_dir.glob("*.json"):
            try:
                if meta_path.stat().st_mtime < cutoff and valid_id(meta_path.stem):
                    part = self.uploads_dir / f"{meta_path.stem}.part"
                    if not part.exists() or part.stat().st_mtime < cutoff:
                        self._remove_upload(meta_path.stem)
                        removed += 1
            except OSError:
                continue
        return removed

    # ----------------------------------------------------------------- storage

    def storage_info(self) -> dict:
        usage = shutil.disk_usage(self.config.data_dir)
        return {
            "disk_total": usage.total,
            "disk_free": usage.free,
            "app_used": _dir_size(self.config.data_dir),
            "max_video_bytes": self.config.max_video_bytes,
        }
