"""Campaign profiles: unlimited, independent, stored as plain files.

    campaigns/<campaign_id>/campaign.json        settings and rules
    campaigns/<campaign_id>/logos/<logo_id>.<ext> logo files (milestone 3)
    campaigns/<campaign_id>/brief.<ext>           campaign brief file (milestone 2)
    campaigns_trash/<campaign_id>/…               "Recently deleted" (restorable for N days)

Isolation rules:
  * A new campaign starts from an EMPTY template. Nothing is inherited from any other
    campaign or from built-in values. `null` / empty means "not configured → not checked".
  * The only way rules are copied is an explicit Duplicate.
  * Campaign folders never contain project videos, and nothing here deletes a video.
"""

from __future__ import annotations

import copy
import datetime as _dt
import json
import os
import re
import shutil
import threading
from pathlib import Path
from urllib.parse import urlsplit

from .config import Config
from .guidelines import GUIDELINE_MODES, valid_guideline_id
from .storage import (BRIEF_EXTENSIONS, MIME_TYPES, VIDEO_EXTENSIONS, Store, StoreError,
                      _new_id, _now, _read_json, _write_json, safe_child, sniff_ok, valid_id)

CAMPAIGN_SCHEMA_VERSION = 1
# Example profiles are plain data files in this folder (no campaign values live in code).
EXAMPLES_DIR = Path(__file__).resolve().parent / "examples"

CAMPAIGN_CATEGORIES = {
    "gaming": "Gaming",
    "podcast": "Podcast",
    "interview": "Interview",
    "business": "Business & entrepreneurship",
    "motivation_lifestyle": "Motivation & lifestyle",
    "education": "Education",
    "influencer": "Influencers & creators",
    "product_promotion": "Product promotion",
    "general": "General",
    "other": "Other",
}
PLATFORMS = ("tiktok", "instagram", "youtube", "x", "facebook", "snapchat")
SOURCE_TYPES = ("youtube_channel", "youtube_video", "drive", "dropbox", "website", "other")
ENGAGEMENT_FIELDS = ("likes", "comments", "shares", "saves")
MAX_SOURCES = 50
MAX_UNCLEAR = 100


# ------------------------------------------------------------------ the empty template

def empty_rules() -> dict:
    """Every rule unset. A fresh object on every call, so campaigns never share state."""
    return {
        "content": {
            "sources_only": None,
            "approved_categories": [],
            "prohibited_content": [],
            "excluded_topics": [],
            "creator_restrictions": "",
            "freshness": {"mode": None, "after_date": None, "max_age_days": None},
            "duplicates": {"no_reposts": None, "unique_edit_required": None},
        },
        "clip": {
            "min_seconds": None, "max_seconds": None, "preferred_seconds": None,
            "clips_required": None, "aspect_ratio": None, "min_resolution": None, "platforms": [],
        },
        "caption": {
            "first_line": {"tiktok": "", "instagram": "", "youtube": "", "any": ""},
            "required_mentions": [], "required_hashtags": [], "language": "", "style": "",
            "prohibited_phrases": [], "unique_caption_required": None,
            "min_length": None, "max_length": None,
        },
        "branding": {"logo_required": None, "prohibited_logos": [],
                     "prohibited_logo_severity": "warning"},
        "performance": {"min_engagement_rate_pct": None, "engagement_formula": None,
                        "audience_tier": "", "account_requirements": "", "other": ""},
        "submission": {"prohibited_post_types": [], "instructions": ""},
        "additional": {"custom_instructions": "", "special_restrictions": "", "editor_notes": ""},
    }


def empty_logo_settings() -> dict:
    """Where and when the campaign logo goes. Used by the future rendering phase.

    position: a corner, or "custom" with x_pct/y_pct = the logo's CENTRE as % of the frame.
    width_pct: logo width as % of the frame width. margin_pct: gap from the edges (% of width).
    timing.mode: always | first (first `seconds`) | last (last `seconds`) | range (start_s–end_s).
    """
    return {"logo_id": None, "position": "top_right", "x_pct": None, "y_pct": None,
            "width_pct": 15, "opacity_pct": 100, "margin_pct": 3,
            "timing": {"mode": "always", "seconds": None, "start_s": None, "end_s": None}}


LOGO_POSITIONS = ("top_left", "top_right", "bottom_left", "bottom_right", "custom")
LOGO_TIMING_MODES = ("always", "first", "last", "range")
LOGO_FORMATS = {"png": (".png", "image/png"), "jpeg": (".jpg", "image/jpeg"),
                "webp": (".webp", "image/webp")}
LOGO_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_LOGOS = 20


def _num(value, lo, hi, where, required=False):
    if value is None:
        if required:
            _bad(where, "is needed")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        _bad(where, "must be a number")
    if not lo <= value <= hi:
        _bad(where, f"must be between {lo:g} and {hi:g}")
    return round(float(value), 2)


def validate_logo_settings(value, logo_ids) -> dict:
    if not isinstance(value, dict):
        _bad("logo_settings", "must be a group of settings")
    allowed = set(empty_logo_settings())
    unknown = sorted(set(value) - allowed)
    if unknown:
        _bad(f"logo_settings.{unknown[0]}", "unknown setting")
    out = empty_logo_settings()
    out.update({k: v for k, v in value.items() if k != "timing"})
    if out["logo_id"] is not None and out["logo_id"] not in logo_ids:
        _bad("logo_settings.logo_id", "choose one of this campaign's uploaded logos")
    if out["position"] not in LOGO_POSITIONS:
        _bad("logo_settings.position", "must be a corner or custom")
    custom = out["position"] == "custom"
    out["x_pct"] = _num(out["x_pct"], 0, 100, "logo_settings.x_pct", required=custom)
    out["y_pct"] = _num(out["y_pct"], 0, 100, "logo_settings.y_pct", required=custom)
    out["width_pct"] = _num(out["width_pct"], 3, 50, "logo_settings.width_pct", required=True)
    out["opacity_pct"] = _num(out["opacity_pct"], 10, 100, "logo_settings.opacity_pct", required=True)
    out["margin_pct"] = _num(out["margin_pct"], 0, 20, "logo_settings.margin_pct", required=True)
    timing = value.get("timing", {}) or {}
    if not isinstance(timing, dict):
        _bad("logo_settings.timing", "must be a group of settings")
    unknown = sorted(set(timing) - {"mode", "seconds", "start_s", "end_s"})
    if unknown:
        _bad(f"logo_settings.timing.{unknown[0]}", "unknown setting")
    mode = timing.get("mode", "always")
    if mode not in LOGO_TIMING_MODES:
        _bad("logo_settings.timing.mode", "must be always, first, last or range")
    t = {"mode": mode,
         "seconds": _num(timing.get("seconds"), 0.5, 600, "logo_settings.timing.seconds",
                         required=mode in ("first", "last")),
         "start_s": _num(timing.get("start_s"), 0, 3600, "logo_settings.timing.start_s",
                         required=mode == "range"),
         "end_s": _num(timing.get("end_s"), 0, 3600, "logo_settings.timing.end_s",
                       required=mode == "range")}
    if mode == "range" and t["end_s"] <= t["start_s"]:
        _bad("logo_settings.timing.end_s", "must be after the start time")
    out["timing"] = t
    return out


def logo_settings_problems(c: dict) -> list[str]:
    """Why the logo setup is incomplete (empty list = complete). Used by compliance checks."""
    logos = c.get("logos") or []
    if not logos:
        return ["No logo has been uploaded."]
    settings = c.get("logo_settings") or {}
    if not settings.get("logo_id"):
        return ["No logo is selected for use in clips."]
    if settings["logo_id"] not in {l["id"] for l in logos}:
        return ["The selected logo is missing. Choose another one."]
    try:
        validate_logo_settings(settings, {l["id"] for l in logos})
    except StoreError as e:
        return [f"Logo settings are incomplete: {e.message}"]
    return []


def empty_campaign(cid: str, now: float) -> dict:
    return {
        "id": cid,
        "schema_version": CAMPAIGN_SCHEMA_VERSION,
        "name": "",
        "category": "general",
        "topic": "",
        "creator": "",
        "status": "active",
        "is_example": False,
        "created_at": now,
        "updated_at": now,
        "sources": [],
        "brief": {"text": "", "file": None, "updated_at": None},
        "guidelines": {},
        "rules": empty_rules(),
        "unclear": [],
        "logos": [],
        "logo_settings": empty_logo_settings(),
    }


# ------------------------------------------------------------------ validation

RULE_SPEC = {
    "content": {
        "sources_only": ("bool?",),
        "approved_categories": ("strlist", 30, 80),
        "prohibited_content": ("strlist", 100, 300),
        "excluded_topics": ("strlist", 50, 100),
        "creator_restrictions": ("text", 2000),
        "freshness": {"mode": ("enum?", ("any", "new_only", "after_date", "max_age")),
                      "after_date": ("date?",), "max_age_days": ("int?", 1, 3650)},
        "duplicates": {"no_reposts": ("bool?",), "unique_edit_required": ("bool?",)},
    },
    "clip": {
        "min_seconds": ("num?", 1, 3600), "max_seconds": ("num?", 1, 3600),
        "preferred_seconds": ("num?", 1, 3600), "clips_required": ("int?", 1, 100),
        "aspect_ratio": ("enum?", ("9:16", "16:9", "1:1", "4:5")),
        "min_resolution": ("res?",), "platforms": ("enumlist", PLATFORMS),
    },
    "caption": {
        "first_line": {"tiktok": ("text", 300), "instagram": ("text", 300),
                       "youtube": ("text", 300), "any": ("text", 300)},
        "required_mentions": ("strlist", 30, 100), "required_hashtags": ("strlist", 30, 100),
        "language": ("text", 40), "style": ("text", 500),
        "prohibited_phrases": ("strlist", 200, 100), "unique_caption_required": ("bool?",),
        "min_length": ("int?", 1, 10000), "max_length": ("int?", 1, 10000),
    },
    "branding": {"logo_required": ("bool?",), "prohibited_logos": ("strlist", 50, 100),
                 "prohibited_logo_severity": ("enum", ("warning", "fail"))},
    "performance": {"min_engagement_rate_pct": ("num?", 0, 100), "engagement_formula": ("formula?",),
                    "audience_tier": ("text", 60), "account_requirements": ("text", 2000),
                    "other": ("text", 2000)},
    "submission": {"prohibited_post_types": ("strlist", 20, 80), "instructions": ("text", 5000)},
    "additional": {"custom_instructions": ("text", 10000), "special_restrictions": ("text", 5000),
                   "editor_notes": ("text", 5000)},
}

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _bad(where: str, why: str):
    raise StoreError(400, f"{where}: {why}", field=where)


def _text(value, limit: int, where: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        _bad(where, "must be text")
    value = _CONTROL.sub("", value).strip()
    if len(value) > limit:
        _bad(where, f"must be {limit} characters or fewer")
    return value


def _check(spec, value, default, where: str):
    if isinstance(spec, dict):
        if value is None:
            value = {}
        if not isinstance(value, dict):
            _bad(where, "must be a group of settings")
        unknown = sorted(set(value) - set(spec))
        if unknown:
            _bad(f"{where}.{unknown[0]}", "unknown setting")
        return {k: _check(spec[k], value[k] if k in value else copy.deepcopy(default[k]),
                          default[k], f"{where}.{k}") for k in spec}
    kind = spec[0]
    if kind == "text":
        return _text(value, spec[1], where)
    if kind == "bool?":
        if value is None or isinstance(value, bool):
            return value
        _bad(where, "must be yes, no or not set")
    if kind in ("num?", "int?"):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
            _bad(where, "must be a number")
        if kind == "int?" and int(value) != value:
            _bad(where, "must be a whole number")
        if not spec[1] <= value <= spec[2]:
            _bad(where, f"must be between {spec[1]} and {spec[2]}")
        return int(value) if kind == "int?" else float(value)
    if kind == "enum":
        if value not in spec[1]:
            _bad(where, f"must be one of {', '.join(spec[1])}")
        return value
    if kind == "enum?":
        if value is None or value in spec[1]:
            return value
        _bad(where, f"must be one of {', '.join(spec[1])}, or not set")
    if kind == "enumlist":
        if not isinstance(value, list) or any(v not in spec[1] for v in value):
            _bad(where, f"must be a list of: {', '.join(spec[1])}")
        return list(dict.fromkeys(value))
    if kind == "strlist":
        if not isinstance(value, list):
            _bad(where, "must be a list")
        out, seen = [], set()
        for i, item in enumerate(value):
            item = _text(item, spec[2], f"{where}[{i}]")
            if item and item.lower() not in seen:
                seen.add(item.lower())
                out.append(item)
        if len(out) > spec[1]:
            _bad(where, f"at most {spec[1]} items")
        return out
    if kind == "date?":
        if value is None or value == "":
            return None
        try:
            return _dt.date.fromisoformat(value).isoformat()
        except (TypeError, ValueError):
            _bad(where, "must be a date like 2026-12-31")
    if kind == "res?":
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        value = value.strip().lower().replace("×", "x") if isinstance(value, str) else value
        if isinstance(value, str) and re.match(r"^\d{3,4}x\d{3,4}$", value):
            return value
        _bad(where, "must look like 1080x1920")
    if kind == "formula?":
        if value is None:
            return None
        if not isinstance(value, dict) or set(value) - {"numerator", "denominator", "note"}:
            _bad(where, "needs numerator, denominator and an optional note")
        num = value.get("numerator")
        if not isinstance(num, list) or not num or any(n not in ENGAGEMENT_FIELDS for n in num):
            _bad(f"{where}.numerator", f"must list some of: {', '.join(ENGAGEMENT_FIELDS)}")
        if value.get("denominator") not in ("views", "followers", "reach"):
            _bad(f"{where}.denominator", "must be views, followers or reach")
        return {"numerator": list(dict.fromkeys(num)), "denominator": value["denominator"],
                "note": _text(value.get("note"), 300, f"{where}.note")}
    raise AssertionError(f"unknown spec {spec!r}")  # pragma: no cover


def validate_rule_section(section: str, value) -> dict:
    if section not in RULE_SPEC:
        _bad(f"rules.{section}", "unknown rule group")
    out = _check(RULE_SPEC[section], value, empty_rules()[section], f"rules.{section}")
    if section == "clip":
        lo, hi, pref = out["min_seconds"], out["max_seconds"], out["preferred_seconds"]
        if lo is not None and hi is not None and lo > hi:
            _bad("rules.clip.min_seconds", "can't be longer than the maximum")
        if pref is not None and ((lo is not None and pref < lo) or (hi is not None and pref > hi)):
            _bad("rules.clip.preferred_seconds", "must be between the minimum and maximum")
    if section == "caption":
        lo, hi = out["min_length"], out["max_length"]
        if lo is not None and hi is not None and lo > hi:
            _bad("rules.caption.min_length", "can't be more than the maximum length")
    if section == "content":
        f = out["freshness"]
        if f["mode"] == "after_date" and not f["after_date"]:
            _bad("rules.content.freshness.after_date", "needed when freshness is 'after a date'")
        if f["mode"] == "max_age" and not f["max_age_days"]:
            _bad("rules.content.freshness.max_age_days", "needed when freshness is 'maximum age'")
    return out


def _validate_guidelines(value) -> dict:
    if not isinstance(value, dict) or len(value) > 100:
        _bad("guidelines", "must map guideline ids to a mode")
    out = {}
    for gid, mode in value.items():
        if not valid_guideline_id(gid):
            _bad("guidelines", f"invalid guideline id {gid!r}")
        if mode not in GUIDELINE_MODES:
            _bad(f"guidelines.{gid}", f"must be one of {', '.join(GUIDELINE_MODES)}")
        if mode != "inherit":
            out[gid] = mode
    return out


def _validate_unclear(value) -> list:
    if not isinstance(value, list) or len(value) > MAX_UNCLEAR:
        _bad("unclear", f"must be a list of at most {MAX_UNCLEAR} items")
    out = []
    for i, item in enumerate(value):
        where = f"unclear[{i}]"
        if not isinstance(item, dict) or set(item) - {"id", "text", "origin", "status", "note"}:
            _bad(where, "needs text, origin, status and an optional note")
        text = _text(item.get("text"), 1000, f"{where}.text")
        if not text:
            _bad(f"{where}.text", "can't be empty")
        uid = item.get("id") or _new_id()
        if not valid_id(uid):
            _bad(f"{where}.id", "invalid id")
        origin = item.get("origin", "user")
        status = item.get("status", "open")
        if origin not in ("brief", "user"):
            _bad(f"{where}.origin", "must be brief or user")
        if status not in ("open", "resolved"):
            _bad(f"{where}.status", "must be open or resolved")
        out.append({"id": uid, "text": text, "origin": origin, "status": status,
                    "note": _text(item.get("note"), 1000, f"{where}.note")})
    return out


def _validate_source(raw) -> dict:
    if not isinstance(raw, dict) or set(raw) - {"type", "url", "handle", "label", "title", "check"}:
        _bad("source", "needs a type and url (plus optional handle, label, title)")
    if raw.get("type") not in SOURCE_TYPES:
        _bad("source.type", f"must be one of {', '.join(SOURCE_TYPES)}")
    url = _text(raw.get("url"), 2048, "source.url")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or re.search(r"\s", url):
        _bad("source.url", "must be a full https:// link")
    handle = _text(raw.get("handle"), 101, "source.handle")
    if handle and not re.match(r"^@[A-Za-z0-9._-]{1,100}$", handle):
        _bad("source.handle", "must look like @channelname")
    check = raw.get("check") or {}
    if not isinstance(check, dict):
        _bad("source.check", "invalid")
    return {"id": _new_id(), "type": raw["type"], "url": url, "handle": handle or None,
            "label": _text(raw.get("label"), 120, "source.label"),
            "title": _text(raw.get("title"), 300, "source.title") or None,
            "check": {"status": _text(check.get("status"), 30, "source.check.status"),
                      "details": _text(check.get("details"), 500, "source.check.details")}}


TOP_LEVEL_EDITABLE = {"name", "category", "topic", "creator", "status", "brief", "guidelines",
                      "rules", "unclear", "logo_settings"}


# ------------------------------------------------------------------ store

class CampaignStore:
    def __init__(self, config: Config, projects: Store):
        self.config = config
        self.projects = projects
        self.dir = config.data_dir / "campaigns"
        self.trash = config.data_dir / "campaigns_trash"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.trash.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # paths --------------------------------------------------------------
    def _folder(self, cid: str, trash: bool = False) -> Path:
        if not valid_id(cid):
            raise StoreError(404, "Campaign not found.")
        return safe_child(self.trash if trash else self.dir, cid)

    def _load(self, cid: str, trash: bool = False) -> dict:
        path = self._folder(cid, trash) / "campaign.json"
        if not path.exists():
            raise StoreError(404, "Campaign not found." if not trash
                             else "That campaign isn't in Recently deleted.")
        return _read_json(path)

    def _save(self, c: dict, trash: bool = False) -> None:
        c["updated_at"] = _now()
        _write_json(self._folder(c["id"], trash) / "campaign.json", c)

    # views --------------------------------------------------------------
    def _project_counts(self) -> dict:
        counts: dict = {}
        for p in self.projects.list_projects():
            if p.get("campaign_id"):
                counts[p["campaign_id"]] = counts.get(p["campaign_id"], 0) + 1
        return counts

    @staticmethod
    def _public(c: dict, project_count: int = 0) -> dict:
        out = copy.deepcopy(c)
        out["category_label"] = CAMPAIGN_CATEGORIES.get(c.get("category"), "General")
        out["project_count"] = project_count
        out["open_unclear"] = sum(1 for u in c.get("unclear", []) if u.get("status") == "open")
        return out

    @staticmethod
    def _summary(c: dict, project_count: int) -> dict:
        logo = next((l for l in c.get("logos", [])
                     if l["id"] == (c.get("logo_settings") or {}).get("logo_id")), None)
        return {
            "id": c["id"], "name": c["name"], "category": c["category"],
            "category_label": CAMPAIGN_CATEGORIES.get(c["category"], "General"),
            "topic": c.get("topic", ""), "creator": c.get("creator", ""),
            "status": c.get("status", "active"), "is_example": c.get("is_example", False),
            "created_at": c["created_at"], "updated_at": c["updated_at"],
            "project_count": project_count, "source_count": len(c.get("sources", [])),
            "logo_id": logo["id"] if logo else None,
            "deleted_at": c.get("deleted_at"),
        }

    # CRUD ---------------------------------------------------------------
    def _apply(self, c: dict, fields: dict) -> None:
        """Validate and apply an edit. Unknown keys are refused so typos can't create rules."""
        if not isinstance(fields, dict):
            raise StoreError(400, "Expected a group of settings.")
        unknown = sorted(set(fields) - TOP_LEVEL_EDITABLE)
        if unknown:
            _bad(unknown[0], "this setting can't be changed here")
        if "name" in fields:
            name = _text(fields["name"], 120, "name")
            if not name:
                _bad("name", "please give the campaign a name")
            c["name"] = name
        if "category" in fields:
            if fields["category"] not in CAMPAIGN_CATEGORIES:
                _bad("category", "unknown category")
            c["category"] = fields["category"]
        if "topic" in fields:
            c["topic"] = _text(fields["topic"], 80, "topic")
        if "creator" in fields:
            c["creator"] = _text(fields["creator"], 120, "creator")
        if "status" in fields:
            if fields["status"] not in ("active", "paused"):
                _bad("status", "must be active or paused")
            c["status"] = fields["status"]
        if "brief" in fields:
            brief = fields["brief"]
            if not isinstance(brief, dict) or set(brief) - {"text"}:
                _bad("brief", "only the brief text can be changed here")
            c["brief"]["text"] = _text(brief.get("text"), 50_000, "brief.text")
            c["brief"]["updated_at"] = _now()
        if "guidelines" in fields:
            c["guidelines"] = _validate_guidelines(fields["guidelines"])
        if "unclear" in fields:
            c["unclear"] = _validate_unclear(fields["unclear"])
        if "rules" in fields:
            rules = fields["rules"]
            if not isinstance(rules, dict):
                _bad("rules", "must be a group of rule sections")
            for section, value in rules.items():
                c["rules"][section] = validate_rule_section(section, value)
        if "logo_settings" in fields:
            c["logo_settings"] = validate_logo_settings(
                fields["logo_settings"], {l["id"] for l in c.get("logos", [])})

    def create(self, fields: dict) -> dict:
        if not isinstance(fields, dict):
            raise StoreError(400, "Expected a group of settings.")
        if not str(fields.get("name") or "").strip():
            _bad("name", "please give the campaign a name")
        with self._lock:
            cid = _new_id()
            c = empty_campaign(cid, _now())
            self._apply(c, fields)
            self._folder(cid).mkdir(parents=True)
            self._save(c)
        return self._public(c)

    def list(self) -> list[dict]:
        counts = self._project_counts()
        out = []
        for d in self.dir.iterdir():
            if d.is_dir() and valid_id(d.name) and (d / "campaign.json").exists():
                try:
                    c = _read_json(d / "campaign.json")
                except (OSError, ValueError):
                    continue
                out.append(self._summary(c, counts.get(c["id"], 0)))
        out.sort(key=lambda c: (not c["is_example"], -c["created_at"]))
        return out

    def get(self, cid: str) -> dict:
        c = self._load(cid)
        return self._public(c, self._project_counts().get(cid, 0))

    def update(self, cid: str, fields: dict) -> dict:
        with self._lock:
            c = self._load(cid)
            self._apply(c, fields)
            self._save(c)
        return self.get(cid)

    def add_source(self, cid: str, source: dict) -> dict:
        with self._lock:
            c = self._load(cid)
            if len(c["sources"]) >= MAX_SOURCES:
                _bad("sources", f"at most {MAX_SOURCES} sources")
            c["sources"].append(_validate_source(source))
            self._save(c)
        return self.get(cid)

    def remove_source(self, cid: str, sid: str) -> dict:
        with self._lock:
            c = self._load(cid)
            before = len(c["sources"])
            c["sources"] = [s for s in c["sources"] if s["id"] != sid]
            if len(c["sources"]) == before:
                raise StoreError(404, "Source not found.")
            self._save(c)
        return self.get(cid)

    def duplicate(self, cid: str, copy_logos: bool = False) -> dict:
        """The only way to copy rules: an explicit, user-confirmed duplicate."""
        with self._lock:
            src = self._load(cid)
            new = copy.deepcopy(src)
            new_id = _new_id()
            now = _now()
            new.update(id=new_id, name=("Copy of " + src["name"])[:120], is_example=False,
                       created_at=now, updated_at=now)
            new.pop("deleted_at", None)
            src_dir, dst_dir = self._folder(cid), self._folder(new_id)
            dst_dir.mkdir(parents=True)
            if copy_logos and src.get("logos"):
                (dst_dir / "logos").mkdir()
                for logo in src["logos"]:
                    shutil.copy2(safe_child(src_dir, "logos", logo["stored_name"]),
                                 safe_child(dst_dir, "logos", logo["stored_name"]))
            else:
                new["logos"] = []
                new["logo_settings"]["logo_id"] = None
            brief_file = (src.get("brief") or {}).get("file")
            if brief_file:
                shutil.copy2(safe_child(src_dir, brief_file["stored_name"]),
                             safe_child(dst_dir, brief_file["stored_name"]))
            self._save(new)
        return self.get(new_id)

    # rules, one change at a time (used when accepting a brief suggestion) --------
    def apply_rule(self, cid: str, section: str, field: str, value, op: str) -> dict:
        """Apply ONE explicitly accepted change. `field` may be nested, e.g. first_line.tiktok."""
        if op not in ("set", "add"):
            _bad("op", "must be set or add")
        with self._lock:
            c = self._load(cid)
            if section == "unclear":
                text = _text(value, 1000, "unclear")
                if text and text.lower() not in {u["text"].lower() for u in c["unclear"]}:
                    c["unclear"] = _validate_unclear(c["unclear"] + [{"text": text, "origin": "brief"}])
                self._save(c)
                return self.get(cid)
            if section not in RULE_SPEC:
                _bad(f"rules.{section}", "unknown rule group")
            data = copy.deepcopy(c["rules"][section])
            spec, target = RULE_SPEC[section], data
            keys = str(field or "").split(".")
            for key in keys[:-1]:
                if not isinstance(spec.get(key), dict):
                    _bad(f"rules.{section}.{field}", "unknown setting")
                spec, target = spec[key], target[key]
            last = keys[-1]
            if last not in spec or isinstance(spec[last], dict):
                _bad(f"rules.{section}.{field}", "unknown setting")
            if op == "add":
                if not isinstance(target[last], list):
                    _bad(f"rules.{section}.{field}", "is not a list")
                if str(value).lower() not in {str(v).lower() for v in target[last]}:
                    target[last] = target[last] + [value]
            else:
                target[last] = value
            c["rules"][section] = validate_rule_section(section, data)
            self._save(c)
        return self.get(cid)

    # logos ----------------------------------------------------------------
    def add_logo(self, cid: str, filename: str, reader, length: int) -> dict:
        from .images import ImageError, inspect_image
        name = os.path.basename(str(filename or "")).strip()[:150] or "logo"
        ext = Path(name).suffix.lower()
        if ext == ".svg":
            raise StoreError(415, "SVG files can't be used as logos, for safety. Use a PNG "
                                  "(ideally with a transparent background), JPG or WEBP.")
        if ext not in LOGO_EXTENSIONS:
            raise StoreError(415, "Logos must be PNG, JPG or WEBP images.")
        if length <= 0:
            raise StoreError(400, "The file is empty.")
        if length > self.config.logo_max_bytes:
            raise StoreError(413, f"Logos can be up to {self.config.logo_max_bytes // (1024 * 1024)} MB.")
        c = self._load(cid)
        if len(c.get("logos", [])) >= MAX_LOGOS:
            raise StoreError(400, f"A campaign can have at most {MAX_LOGOS} logos. Remove one first.")
        data = bytearray()
        while len(data) < length:
            block = reader.read(min(1024 * 1024, length - len(data)))
            if not block:
                break
            data += block
        if len(data) != length:
            raise StoreError(400, "The upload was cut off. Please try again.")
        try:
            info = inspect_image(bytes(data))
        except ImageError as e:
            raise StoreError(422, str(e))
        stored_ext, mime = LOGO_FORMATS[info["format"]]
        lid = _new_id()
        with self._lock:
            c = self._load(cid)
            folder = safe_child(self._folder(cid), "logos")
            folder.mkdir(exist_ok=True)
            stored = f"{lid}{stored_ext}"
            tmp = safe_child(folder, f".{lid}.tmp")
            tmp.write_bytes(bytes(data))
            os.replace(tmp, safe_child(folder, stored))
            c.setdefault("logos", []).append({
                "id": lid, "original_name": name, "stored_name": stored, "mime": mime,
                "width": info["width"], "height": info["height"], "has_alpha": info["has_alpha"],
                "size": len(data), "uploaded_at": _now()})
            if not c["logo_settings"].get("logo_id"):
                c["logo_settings"]["logo_id"] = lid  # the first logo becomes the active one
            self._save(c)
        return self.get(cid)

    def _logo(self, c: dict, lid: str) -> dict:
        if not valid_id(lid):
            raise StoreError(404, "Logo not found.")
        for logo in c.get("logos", []):
            if logo["id"] == lid:
                return logo
        raise StoreError(404, "Logo not found.")

    def logo_file(self, cid: str, lid: str) -> tuple[Path, str]:
        logo = self._logo(self._load(cid), lid)
        path = safe_child(self._folder(cid), "logos", logo["stored_name"])
        if not path.exists():
            raise StoreError(404, "The logo file is missing on disk.")
        return path, logo["mime"]

    def remove_logo(self, cid: str, lid: str) -> dict:
        with self._lock:
            c = self._load(cid)
            logo = self._logo(c, lid)
            safe_child(self._folder(cid), "logos", logo["stored_name"]).unlink(missing_ok=True)
            c["logos"] = [l for l in c["logos"] if l["id"] != lid]
            if c["logo_settings"].get("logo_id") == lid:
                c["logo_settings"]["logo_id"] = c["logos"][0]["id"] if c["logos"] else None
            self._save(c)
        return self.get(cid)

    # campaign brief file -------------------------------------------------
    def save_brief_file(self, cid: str, filename: str, reader, length: int) -> dict:
        name = os.path.basename(str(filename or "")).strip()[:150]
        ext = Path(name).suffix.lower()
        if ext not in BRIEF_EXTENSIONS:
            nice = ", ".join(sorted(e.lstrip(".").upper() for e in BRIEF_EXTENSIONS))
            raise StoreError(415, f"That file type isn't supported for briefs. Use: {nice}.")
        if length <= 0:
            raise StoreError(400, "The file is empty.")
        if length > self.config.campaign_brief_max_bytes:
            raise StoreError(413, "Brief files can be up to "
                             f"{self.config.campaign_brief_max_bytes // (1024 * 1024)} MB.")
        self._load(cid)
        folder = self._folder(cid)
        tmp = safe_child(folder, f".upload-{_new_id()}.tmp")
        received = 0
        try:
            with open(tmp, "wb") as f:
                while received < length:
                    block = reader.read(min(1024 * 1024, length - received))
                    if not block:
                        break
                    f.write(block)
                    received += len(block)
            if received != length:
                raise StoreError(400, "The upload was cut off. Please try again.")
            with open(tmp, "rb") as f:
                head = f.read(64)
            if not sniff_ok("brief", ext, head):
                raise StoreError(422, f"That file doesn't look like a valid {ext.lstrip('.').upper()} file.")
            with self._lock:
                c = self._load(cid)
                old = c["brief"].get("file")
                if old:
                    safe_child(folder, old["stored_name"]).unlink(missing_ok=True)
                stored = "brief" + ext
                os.replace(tmp, safe_child(folder, stored))
                c["brief"]["file"] = {"original_name": name, "stored_name": stored,
                                      "size": received, "uploaded_at": _now()}
                c["brief"]["updated_at"] = _now()
                self._save(c)
        finally:
            tmp.unlink(missing_ok=True)
        return self.get(cid)

    def brief_file(self, cid: str) -> tuple[Path, str, str]:
        info = self._load(cid)["brief"].get("file")
        if not info:
            raise StoreError(404, "No brief file uploaded yet.")
        path = safe_child(self._folder(cid), info["stored_name"])
        if not path.exists():
            raise StoreError(404, "The brief file is missing on disk.")
        ext = Path(info["stored_name"]).suffix.lower()
        return path, MIME_TYPES.get(ext, "application/octet-stream"), info["original_name"]

    def remove_brief_file(self, cid: str) -> dict:
        with self._lock:
            c = self._load(cid)
            info = c["brief"].get("file")
            if info:
                safe_child(self._folder(cid), info["stored_name"]).unlink(missing_ok=True)
                c["brief"]["file"] = None
                self._save(c)
        return self.get(cid)

    def brief_text_for_rules(self, cid: str) -> tuple[str, str | None]:
        """The text the rule finder reads: brief text, plus the brief file if it's plain text.
        PDF and image text can't be read without installing a free tool (later phase)."""
        c = self._load(cid)
        text, note = c["brief"].get("text") or "", None
        info = c["brief"].get("file")
        if info:
            ext = Path(info["stored_name"]).suffix.lower()
            if ext in (".txt", ".md"):
                raw = safe_child(self._folder(cid), info["stored_name"]).read_bytes()[:200_000]
                text = (text + "\n\n" + raw.decode("utf-8", "replace")).strip()
            else:
                note = ("The text inside PDF and image files can't be read yet (that needs a free "
                        "tool installed in a later phase). Copy the brief's text into the Brief "
                        "text box to find rules in it.")
        return text, note

    # Recently deleted ----------------------------------------------------
    def delete(self, cid: str) -> dict:
        """Move to Recently deleted. Its projects are kept and become Unassigned."""
        with self._lock:
            c = self._load(cid)
            dst = self._folder(cid, trash=True)
            if dst.exists():
                raise StoreError(409, "A deleted copy of this campaign already exists.")
            c["deleted_at"] = _now()
            self._save(c)
            os.rename(self._folder(cid), dst)
        unassigned = self.projects.unassign_campaign(cid, c["name"])
        return {"deleted": True, "unassigned_projects": unassigned,
                "restorable_until": c["deleted_at"] + self.config.trash_days * 86400}

    def list_trash(self) -> list[dict]:
        out = []
        for d in self.trash.iterdir():
            if d.is_dir() and valid_id(d.name) and (d / "campaign.json").exists():
                try:
                    c = _read_json(d / "campaign.json")
                except (OSError, ValueError):
                    continue
                s = self._summary(c, 0)
                s["restorable_until"] = (c.get("deleted_at") or 0) + self.config.trash_days * 86400
                out.append(s)
        out.sort(key=lambda c: -(c["deleted_at"] or 0))
        return out

    def restore(self, cid: str) -> dict:
        with self._lock:
            c = self._load(cid, trash=True)
            if self._folder(cid).exists():
                raise StoreError(409, "This campaign already exists.")
            c.pop("deleted_at", None)
            self._save(c, trash=True)
            os.rename(self._folder(cid, trash=True), self._folder(cid))
        relinked = self.projects.relink_campaign(cid)
        result = self.get(cid)
        result["relinked_projects"] = relinked
        return result

    def purge_expired(self, now: float | None = None) -> list[str]:
        """Remove campaigns deleted more than `trash_days` ago, after backing them up.
        Only campaign folders are removed: never projects, never videos."""
        from .backup import create_backup  # local import: backup imports storage only
        now = now if now is not None else _now()
        cutoff = now - self.config.trash_days * 86400
        expired = [c["id"] for c in self.list_trash() if (c["deleted_at"] or now) < cutoff]
        purged = []
        for cid in expired:
            folder = self._folder(cid, trash=True)
            if any(p.suffix.lower() in VIDEO_EXTENSIONS for p in folder.rglob("*")):
                continue  # campaigns never hold videos; if one does, leave it for a human
            create_backup(self.config.data_dir, label=f"purged-campaign-{cid}",
                          include=[f"campaigns_trash/{cid}/"], kind="purged-campaign")
            shutil.rmtree(folder)
            purged.append(cid)
        return purged

    # example --------------------------------------------------------------
    def create_example(self) -> dict:
        """Create the editable example profile from its data file (no rules live in code)."""
        files = sorted(EXAMPLES_DIR.glob("*.json"))
        if not files:
            raise StoreError(404, "No example campaign is available.")
        data = json.loads(files[0].read_text(encoding="utf-8"))
        sources = data.pop("sources", [])
        created = self.create({k: data[k] for k in ("name", "category", "topic", "creator")})
        cid = created["id"]
        rest = {k: v for k, v in data.items() if k in TOP_LEVEL_EDITABLE
                and k not in ("name", "category", "topic", "creator")}
        self.update(cid, rest)
        for s in sources:
            self.add_source(cid, s)
        with self._lock:
            c = self._load(cid)
            c["is_example"] = True
            self._save(c)
        return self.get(cid)
