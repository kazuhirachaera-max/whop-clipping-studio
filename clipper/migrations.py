"""Things done once when the server starts. Each step is safe to repeat.

1. If projects exist but no backup has ever been made, make one (before anything else).
2. Create the default global guidelines if they don't exist.
3. Create the editable example campaign ONCE. A marker file remembers this, so deleting
   the example never brings it back by itself ("Add example campaign" can recreate it).
4. Remove campaigns that have been in Recently deleted for longer than the retention
   period, after backing each one up. Projects and videos are never touched.

Project files themselves are upgraded lazily (see storage.upgrade_project): nothing on disk
changes at startup.
"""

from __future__ import annotations

import sys

from .backup import BackupError, create_backup, has_backup
from .campaigns import CampaignStore
from .config import Config
from .guidelines import GuidelineStore
from .storage import Store, _now, _read_json, _write_json


def _warn(message: str) -> None:
    sys.stderr.write(f"[startup] {message}\n")


def startup(config: Config, projects: Store, campaigns: CampaignStore,
            guidelines: GuidelineStore, now: float | None = None) -> dict:
    report = {"backup": None, "guidelines_created": False, "guidelines_added": [],
              "example_created": None, "purged": []}
    data_dir = config.data_dir

    has_projects = any((d / "project.json").exists() for d in projects.projects_dir.iterdir()
                       if d.is_dir())
    if has_projects and not has_backup(data_dir):
        try:
            report["backup"] = str(create_backup(data_dir, label="auto-first-start", now=now))
        except (BackupError, OSError) as e:
            _warn(f"Automatic first backup was skipped: {e}")

    try:
        report["guidelines_created"] = guidelines.ensure()
    except OSError as e:
        _warn(f"Couldn't create the default guidelines: {e}")

    # New built-in guidelines (0.3.0-dev.5): full verified backup first, then append-only.
    report["guidelines_added"] = []
    try:
        if guidelines.missing_defaults():
            create_backup(data_dir, label="before-guidelines-update", now=now)
            report["guidelines_added"] = guidelines.append_missing_defaults()
    except (BackupError, OSError, ValueError) as e:
        _warn(f"New guidelines were not added (nothing changed): {e}")

    marker = data_dir / "settings" / "seeded.json"
    try:
        seeded = _read_json(marker) if marker.exists() else {}
    except (OSError, ValueError):
        seeded = {"unreadable": True}  # never re-seed if we can't tell
    if not seeded:
        try:
            example = campaigns.create_example()
            _write_json(marker, {"example_seeded_at": _now(), "example_id": example["id"]})
            report["example_created"] = example["id"]
        except Exception as e:  # the app must still start
            _warn(f"Couldn't create the example campaign: {e!r}")

    try:
        report["purged"] = campaigns.purge_expired(now=now)
    except (BackupError, OSError) as e:
        _warn(f"Recently deleted clean-up was skipped: {e}")
    return report
