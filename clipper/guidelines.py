"""Global Whop clipper guidelines, kept separate from campaign-specific rules.

Global guidelines are general advice. They are seeded as *recommended*, never mandatory.
Each campaign can override every guideline as inherit / required / recommended / off.
Stored in data/settings/guidelines.json.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

from .config import Config
from .storage import StoreError, _read_json, _write_json

GUIDELINE_MODES = ("inherit", "required", "recommended", "off")
_GID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_GUIDELINES = 100
MAX_TEXT = 300

DEFAULT_GUIDELINES = [
    ("quality-over-quantity", "Quality over quantity."),
    ("good-audio-video", "Avoid poor audio and video quality."),
    ("no-stealing", "Do not steal content from other users."),
    ("review-content", "Review the provided content before submission."),
    ("follow-instructions", "Make sure clips follow the campaign instructions."),
    ("hide-prohibited-logos", "Hide or remove prohibited logos when required."),
    ("no-low-effort", "Avoid rushed or low-effort submissions."),
]


def valid_guideline_id(gid) -> bool:
    return isinstance(gid, str) and bool(_GID_RE.match(gid))


def _clean_text(value) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        raise StoreError(400, "A guideline needs some text.")
    if len(text) > MAX_TEXT:
        raise StoreError(400, f"Guidelines must be {MAX_TEXT} characters or fewer.")
    return text


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32].strip("-")
    return s or "guideline"


class GuidelineStore:
    def __init__(self, config: Config):
        self.path = config.data_dir / "settings" / "guidelines.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def ensure(self) -> bool:
        """Create the default list if it doesn't exist yet. Returns True if created."""
        with self._lock:
            if self.path.exists():
                return False
            items = [{"id": gid, "text": text, "enabled": True, "built_in": True}
                     for gid, text in DEFAULT_GUIDELINES]
            _write_json(self.path, {"schema_version": 1, "items": items})
            return True

    def list(self) -> list[dict]:
        self.ensure()
        try:
            items = _read_json(self.path).get("items", [])
        except (OSError, ValueError):
            raise StoreError(500, "The guidelines file couldn't be read.")
        return [dict(i) for i in items]

    def replace(self, items) -> list[dict]:
        """Save the whole edited list (add, edit, enable/disable, remove)."""
        if not isinstance(items, list):
            raise StoreError(400, "Guidelines must be a list.")
        if len(items) > MAX_GUIDELINES:
            raise StoreError(400, f"At most {MAX_GUIDELINES} guidelines.")
        current = {i["id"]: i for i in self.list()}
        out, seen = [], set()
        for raw in items:
            if not isinstance(raw, dict) or set(raw) - {"id", "text", "enabled", "built_in"}:
                raise StoreError(400, "Each guideline needs only an id, text and enabled.")
            text = _clean_text(raw.get("text"))
            gid = raw.get("id")
            if gid is None:
                base = _slug(text)
                gid, n = base, 2
                while gid in seen or gid in current:
                    gid, n = f"{base}-{n}", n + 1
            if not valid_guideline_id(gid):
                raise StoreError(400, "Invalid guideline id.")
            if gid in seen:
                raise StoreError(400, "Two guidelines have the same id.")
            enabled = raw.get("enabled", True)
            if not isinstance(enabled, bool):
                raise StoreError(400, "'enabled' must be true or false.")
            seen.add(gid)
            out.append({"id": gid, "text": text, "enabled": enabled,
                        "built_in": bool(current.get(gid, {}).get("built_in", False))})
        with self._lock:
            _write_json(self.path, {"schema_version": 1, "items": out})
        return out


def effective_guidelines(global_items: list[dict], overrides: dict | None) -> list[dict]:
    """Combine the global list with one campaign's overrides.

    mode: the campaign override if it isn't 'inherit'; otherwise the global default
    (enabled → 'recommended', disabled → 'off'). Overrides for guidelines that no longer
    exist are ignored.
    """
    overrides = overrides or {}
    out = []
    for item in global_items:
        override = overrides.get(item["id"], "inherit")
        if override in ("required", "recommended", "off"):
            mode, origin = override, "campaign"
        else:
            mode, origin = ("recommended" if item.get("enabled", True) else "off"), "global"
        out.append({"id": item["id"], "text": item["text"], "mode": mode, "set_by": origin})
    return out
