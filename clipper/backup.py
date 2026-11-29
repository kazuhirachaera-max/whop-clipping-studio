"""Backups and restores of Clipping Studio data. Python standard library only.

    python3 -m clipper.backup create [--label NAME]   make a verified backup
    python3 -m clipper.backup list                    list backups
    python3 -m clipper.backup verify <folder>         re-check a backup's files
    python3 -m clipper.backup restore <folder>        restore (the app must be stopped)

What a backup contains: everything in data/projects (project settings, notes and brief
files, YouTube references and the videos), data/campaigns, data/campaigns_trash and
data/settings, plus manifest.json with every file's size and SHA-256.

Videos are hard-linked when possible: no extra disk space, and the backup still holds the
original bytes even if the project's video is later replaced or deleted (the app always
writes a new file rather than changing one in place). If hard links aren't possible,
videos are copied after a free-space check.

Safety rules:
  * A backup is assembled in a ".partial-…" folder and only renamed into place after every
    file has been verified, so a half-finished backup never looks complete.
  * Restoring never deletes anything: the current data is moved to data/pre-restore-<time>/
    (which gets its own manifest, so a restore can be undone the same way).
  * No step of creating, verifying or restoring a backup deletes an original video.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from . import __version__
from .storage import VIDEO_EXTENSIONS, StoreError, safe_child

DATA_SUBDIRS = ("projects", "campaigns", "campaigns_trash", "settings")
MANIFEST = "manifest.json"
SPACE_MARGIN = 50 * 1024 * 1024
CHUNK = 1024 * 1024


class BackupError(Exception):
    """A problem explained in plain language. Nothing was changed when this is raised."""


# ------------------------------------------------------------------ helpers

def _stamp(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d_%H%M%S", time.localtime(now if now is not None else time.time()))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _copy_with_hash(src: Path, dst: Path) -> str:
    h = hashlib.sha256()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        for block in iter(lambda: fin.read(CHUNK), b""):
            h.update(block)
            fout.write(block)
    shutil.copystat(src, dst)
    return h.hexdigest()


def _is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def _collect(base: Path, subdirs=DATA_SUBDIRS) -> list[tuple[str, Path]]:
    """All regular files under the data folders (symlinks and temp files skipped)."""
    out = []
    for sub in subdirs:
        top = base / sub
        if not top.is_dir() or top.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
            dirnames[:] = [d for d in dirnames if not (Path(dirpath) / d).is_symlink()]
            for name in sorted(filenames):
                p = Path(dirpath) / name
                if p.is_symlink() or not p.is_file() or name.endswith(".tmp"):
                    continue
                out.append((p.relative_to(base).as_posix(), p))
    return out


def _rel_parts(rel: str) -> list[str]:
    """Validate a manifest path: must be inside one of the data folders."""
    parts = rel.split("/")
    if not parts or parts[0] not in DATA_SUBDIRS or any(p in ("", ".", "..") for p in parts):
        raise BackupError(f"The backup manifest contains an unsafe path: {rel!r}")
    return parts


def _inside(base: Path, rel: str) -> Path:
    try:
        return safe_child(base, *_rel_parts(rel))
    except StoreError:
        raise BackupError(f"The backup manifest contains an unsafe path: {rel!r}")


def _can_hardlink(src_dir: Path, dst_dir: Path) -> bool:
    probe = src_dir / f".linkprobe-{os.getpid()}"
    target = dst_dir / f".linkprobe-{os.getpid()}"
    try:
        probe.write_bytes(b"x")
        os.link(probe, target)
        return True
    except OSError:
        return False
    finally:
        for p in (target, probe):
            try:
                p.unlink()
            except OSError:
                pass


def _unique(root: Path, name: str) -> Path:
    candidate, n = root / name, 2
    while candidate.exists():
        candidate, n = root / f"{name}-{n}", n + 1
    return candidate


def _write_manifest(folder: Path, entries: list[dict], kind: str) -> None:
    manifest = {
        "kind": kind,
        "app_version": __version__,
        "created_at": time.time(),
        "file_count": len(entries),
        "total_bytes": sum(e["size"] for e in entries),
        "files": entries,
    }
    (folder / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")


def read_manifest(folder: Path) -> dict:
    try:
        data = json.loads((Path(folder) / MANIFEST).read_text(encoding="utf-8"))
        if not isinstance(data.get("files"), list):
            raise ValueError
        return data
    except (OSError, ValueError, AttributeError):
        raise BackupError(f"{folder} is not a Clipping Studio backup (no valid manifest.json).")


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


# ------------------------------------------------------------------ create

def create_backup(data_dir: Path, label: str = "", now: float | None = None,
                  include: list[str] | None = None, kind: str = "backup") -> Path:
    """Make a verified backup and return its folder.

    By default everything is included (kind "backup", restorable with restore_backup).
    `include` limits it to paths starting with the given prefixes, e.g. one campaign before
    it is purged; such partial backups get another `kind` and are restored by hand.
    """
    data_dir = Path(data_dir).resolve()
    root = data_dir / "backups"
    root.mkdir(parents=True, exist_ok=True)
    label = re.sub(r"[^a-z0-9-]+", "-", label.lower()).strip("-")[:40]
    name = _stamp(now) + (f"-{label}" if label else "")
    final = _unique(root, name)
    partial = root / f".partial-{final.name}"
    if partial.exists():
        shutil.rmtree(partial)  # an unfinished copy from an earlier crash (never the originals)
    files = _collect(data_dir)
    if include is not None:
        files = [(rel, p) for rel, p in files if any(rel.startswith(pre) for pre in include)]
    partial.mkdir()
    try:
        link_ok = _can_hardlink(data_dir, partial)
        need = sum(p.stat().st_size for _, p in files if not (link_ok and _is_video(p)))
        free = shutil.disk_usage(root).free
        if need + SPACE_MARGIN > free:
            raise BackupError(
                f"Not enough disk space for a backup: it needs about {_fmt_bytes(need + SPACE_MARGIN)}"
                f" but only {_fmt_bytes(free)} is free. Nothing was changed. Delete an old "
                "project or old backups, then try again.")
        entries = []
        for rel, src in files:
            dst = _inside(partial, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            linked = False
            if link_ok and _is_video(src):
                try:
                    os.link(src, dst)
                    linked = True
                except OSError:
                    linked = False
            if linked:
                digest = _sha256(dst)
            else:
                if _is_video(src) and src.stat().st_size + SPACE_MARGIN > shutil.disk_usage(root).free:
                    raise BackupError("Not enough disk space to copy the videos into the backup. "
                                      "Nothing was changed.")
                digest = _copy_with_hash(src, dst)
            entries.append({"path": rel, "size": dst.stat().st_size, "sha256": digest,
                            "linked": linked})
        _write_manifest(partial, entries, kind)
        problems = verify_backup(partial)
        if problems:
            raise BackupError("The backup didn't verify: " + "; ".join(problems[:3]))
        os.rename(partial, final)
    except BaseException:
        # Remove only our own unfinished copy. Removing a hard link never removes the original.
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return final


# ------------------------------------------------------------------ verify

def verify_backup(folder: Path) -> list[str]:
    """Return a list of problems (empty list = every file present with the right size and hash)."""
    folder = Path(folder)
    manifest = read_manifest(folder)
    problems = []
    for entry in manifest["files"]:
        try:
            path = _inside(folder, entry["path"])
        except BackupError as e:
            problems.append(str(e))
            continue
        if not path.is_file():
            problems.append(f"missing: {entry['path']}")
        elif path.stat().st_size != entry["size"]:
            problems.append(f"wrong size: {entry['path']}")
        elif _sha256(path) != entry["sha256"]:
            problems.append(f"changed or damaged: {entry['path']}")
    return problems


# ------------------------------------------------------------------ restore

def restore_backup(data_dir: Path, backup: Path, now: float | None = None) -> dict:
    """Restore a backup. The current data is moved aside, never deleted."""
    data_dir = Path(data_dir).resolve()
    backup = Path(backup).resolve()
    problems = verify_backup(backup)
    if problems:
        raise BackupError("This backup can't be restored because it didn't verify: "
                          + "; ".join(problems[:3]) + ". Nothing was changed.")
    manifest = read_manifest(backup)
    if manifest.get("kind") not in ("backup", "pre-restore"):
        raise BackupError(
            "This is a partial backup (for example of one deleted campaign). Restore it by "
            "copying its folder back by hand, as described in the README. Nothing was changed.")
    link_ok = _can_hardlink(backup, data_dir)
    need = sum(e["size"] for e in manifest["files"]
               if not (link_ok and Path(e["path"]).suffix.lower() in VIDEO_EXTENSIONS))
    free = shutil.disk_usage(data_dir).free
    if need + SPACE_MARGIN > free:
        raise BackupError(f"Not enough disk space to restore: needs about {_fmt_bytes(need)}, "
                          f"{_fmt_bytes(free)} free. Nothing was changed.")

    aside = _unique(data_dir, f"pre-restore-{_stamp(now)}")
    aside.mkdir()
    moved = []
    for sub in DATA_SUBDIRS:
        if (data_dir / sub).exists():
            os.rename(data_dir / sub, aside / sub)
            moved.append(sub)
    # The moved-aside data gets its own manifest so it can be restored the same way.
    _write_manifest(aside, [{"path": rel, "size": p.stat().st_size, "sha256": _sha256(p),
                             "linked": False} for rel, p in _collect(aside)], "pre-restore")
    try:
        for entry in manifest["files"]:
            src = _inside(backup, entry["path"])
            dst = _inside(data_dir, entry["path"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            linked = False
            if link_ok and _is_video(src):
                try:
                    os.link(src, dst)
                    linked = True
                except OSError:
                    linked = False
            if not linked:
                shutil.copy2(src, dst)
        bad = [e["path"] for e in manifest["files"]
               if _inside(data_dir, e["path"]).stat().st_size != e["size"]
               or _sha256(_inside(data_dir, e["path"])) != e["sha256"]]
        if bad:
            raise BackupError(f"Restored files didn't match the backup: {bad[:3]}")
    except BaseException:
        # Put things back the way they were. The half-restored copy is kept for inspection.
        failed = _unique(data_dir, f"failed-restore-{_stamp(now)}")
        failed.mkdir()
        for sub in DATA_SUBDIRS:
            if (data_dir / sub).exists():
                os.rename(data_dir / sub, failed / sub)
        for sub in moved:
            os.rename(aside / sub, data_dir / sub)
        raise
    for sub in DATA_SUBDIRS:
        (data_dir / sub).mkdir(exist_ok=True)
    return {"restored_files": len(manifest["files"]), "previous_data_moved_to": str(aside)}


# ------------------------------------------------------------------ listing

def list_backups(data_dir: Path) -> list[dict]:
    data_dir = Path(data_dir)
    out = []
    folders = sorted((data_dir / "backups").glob("*")) if (data_dir / "backups").is_dir() else []
    folders += sorted(data_dir.glob("pre-restore-*"))
    for f in folders:
        if not f.is_dir() or f.name.startswith("."):
            continue
        try:
            m = read_manifest(f)
        except BackupError:
            continue
        out.append({"folder": str(f), "kind": m.get("kind"), "created_at": m.get("created_at"),
                    "files": m.get("file_count"), "total_bytes": m.get("total_bytes")})
    return out


def has_backup(data_dir: Path) -> bool:
    return any(b["kind"] == "backup" for b in list_backups(data_dir))


# ------------------------------------------------------------------ command line

def _server_running(port: int) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://localhost:{port}/api/health", timeout=2):
            return True
    except OSError:
        return False


def main(argv=None) -> int:
    from .config import Config
    config = Config.from_env()
    parser = argparse.ArgumentParser(prog="python3 -m clipper.backup",
                                     description="Back up or restore Clipping Studio data.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="make a verified backup")
    c.add_argument("--label", default="")
    sub.add_parser("list", help="list backups")
    v = sub.add_parser("verify", help="check a backup's files")
    v.add_argument("folder")
    r = sub.add_parser("restore", help="restore a backup (stop the app first)")
    r.add_argument("folder")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "create":
            folder = create_backup(config.data_dir, args.label)
            m = read_manifest(folder)
            linked = sum(e["size"] for e in m["files"] if e.get("linked"))
            print(f"Backup complete: {folder}")
            print(f"  {m['file_count']} files, {_fmt_bytes(m['total_bytes'])} "
                  f"({_fmt_bytes(linked)} of videos hard-linked, using no extra space). Verified.")
        elif args.cmd == "list":
            items = list_backups(config.data_dir)
            if not items:
                print("No backups yet. Make one with: bash scripts/backup.sh")
            for b in items:
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(b["created_at"] or 0))
                print(f"{when}  {b['kind']:<11} {b['files']:>5} files  "
                      f"{_fmt_bytes(b['total_bytes'] or 0):>9}  {b['folder']}")
        elif args.cmd == "verify":
            problems = verify_backup(Path(args.folder))
            if problems:
                print("Backup has problems:")
                for p in problems:
                    print("  -", p)
                return 1
            print("Backup verified: every file is present and unchanged.")
        elif args.cmd == "restore":
            if _server_running(config.port):
                print("Clipping Studio is still running. Stop it first (Ctrl+C in its terminal), "
                      "then run the restore again.")
                return 1
            result = restore_backup(config.data_dir, Path(args.folder))
            print(f"Restored {result['restored_files']} files.")
            print(f"Your previous data was moved (not deleted) to: {result['previous_data_moved_to']}")
            print("Start the app again with: bash scripts/start.sh")
    except BackupError as e:
        print(f"Error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
