"""Backups and restores: complete, verified, never delete originals, undoable."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from clipper import backup
from clipper.backup import BackupError, create_backup, list_backups, restore_backup, verify_backup
from clipper.migrations import startup

from helpers import DataTestCase, fake_video, sha, write_v1_project

ROOT = Path(__file__).resolve().parent.parent


def snapshot(base: Path) -> dict:
    """{relative path: sha256} of everything in the data folders."""
    out = {}
    for sub in backup.DATA_SUBDIRS:
        for p in sorted((base / sub).rglob("*")) if (base / sub).exists() else []:
            if p.is_file():
                out[p.relative_to(base).as_posix()] = sha(p)
    return out


class BackupTest(DataTestCase):
    def setUp(self):
        super().setUp()
        self.pdir = write_v1_project(self.tmp)
        self.campaign = self.campaigns.create_example()
        self.guidelines.ensure()
        self.video = self.pdir / "video.mp4"
        self.video_hash = sha(self.video)

    def test_backup_contains_everything_and_verifies(self):
        folder = create_backup(self.tmp)
        manifest = json.loads((folder / "manifest.json").read_text())
        paths = {e["path"] for e in manifest["files"]}
        for expected in ["projects/0123456789abcdef/project.json",
                         "projects/0123456789abcdef/video.mp4",
                         "projects/0123456789abcdef/brief.pdf",
                         f"campaigns/{self.campaign['id']}/campaign.json",
                         "settings/guidelines.json"]:
            self.assertIn(expected, paths)
        video_entry = next(e for e in manifest["files"] if e["path"].endswith("video.mp4"))
        self.assertTrue(video_entry["linked"])  # hard link: no extra disk space
        self.assertEqual(video_entry["sha256"], self.video_hash)
        self.assertEqual(verify_backup(folder), [])
        self.assertFalse(any(p.name.startswith(".partial") for p in (self.tmp / "backups").iterdir()))
        self.assertEqual(sha(self.video), self.video_hash)

    def test_backup_keeps_the_original_video_after_it_is_replaced_or_deleted(self):
        folder = create_backup(self.tmp)
        # The app replaces videos by writing a new file (os.replace), never in place.
        new = self.pdir / "video.new"
        new.write_bytes(fake_video(1000))
        os.replace(new, self.video)
        self.assertEqual(sha(folder / "projects/0123456789abcdef/video.mp4"), self.video_hash)
        self.video.unlink()
        self.assertEqual(sha(folder / "projects/0123456789abcdef/video.mp4"), self.video_hash)
        self.assertEqual(verify_backup(folder), [])

    def test_verify_detects_damage(self):
        folder = create_backup(self.tmp)
        (folder / "settings/guidelines.json").write_text("{}")             # size changes
        cfile = folder / f"campaigns/{self.campaign['id']}/campaign.json"   # same size, new bytes
        data = bytearray(cfile.read_bytes())
        data[-2] = ord("X") if data[-2] != ord("X") else ord("Y")
        cfile.write_bytes(bytes(data))
        (folder / "projects/0123456789abcdef/brief.pdf").unlink()
        problems = verify_backup(folder)
        self.assertTrue(any("wrong size: settings/guidelines.json" in p for p in problems), problems)
        self.assertTrue(any(f"changed or damaged: campaigns/{self.campaign['id']}" in p
                            for p in problems), problems)
        self.assertTrue(any("missing: projects/0123456789abcdef/brief.pdf" in p for p in problems))

    def test_low_disk_space_aborts_cleanly(self):
        before = snapshot(self.tmp)
        with mock.patch("clipper.backup.shutil.disk_usage") as du:
            du.return_value = shutil._ntuple_diskusage(10**9, 10**9, 1000)
            with self.assertRaises(BackupError) as cm:
                create_backup(self.tmp)
        self.assertIn("Not enough disk space", str(cm.exception))
        self.assertEqual(list((self.tmp / "backups").iterdir()), [])  # no partial backup left
        self.assertEqual(snapshot(self.tmp), before)

    def test_without_hard_links_videos_are_copied(self):
        with mock.patch("clipper.backup._can_hardlink", return_value=False):
            folder = create_backup(self.tmp)
        entry = next(e for e in json.loads((folder / "manifest.json").read_text())["files"]
                     if e["path"].endswith("video.mp4"))
        self.assertFalse(entry["linked"])
        self.assertEqual(sha(folder / entry["path"]), self.video_hash)

    def test_restore_moves_current_data_aside_and_can_be_undone(self):
        original = snapshot(self.tmp)
        folder = create_backup(self.tmp)
        # Things change after the backup…
        self.campaigns.delete(self.campaign["id"])
        self.campaigns.create({"name": "Created later"})
        self.store.update_project("0123456789abcdef", {"name": "Changed"})
        changed = snapshot(self.tmp)
        result = restore_backup(self.tmp, folder)
        self.assertEqual(snapshot(self.tmp), original)
        aside = Path(result["previous_data_moved_to"])
        self.assertTrue(aside.name.startswith("pre-restore-"))
        self.assertEqual(snapshot(aside), changed)         # nothing was deleted
        self.assertEqual(verify_backup(aside), [])          # and it's restorable
        restore_backup(self.tmp, aside)                     # undo the restore
        self.assertEqual(snapshot(self.tmp), changed)
        self.assertEqual(sha(folder / "projects/0123456789abcdef/video.mp4"), self.video_hash)

    def test_restore_refuses_damaged_unsafe_or_partial_backups(self):
        before = snapshot(self.tmp)
        folder = create_backup(self.tmp)
        damaged = Path(shutil.copytree(folder, self.tmp / "damaged"))
        (damaged / "settings/guidelines.json").write_text("{}")
        unsafe = Path(shutil.copytree(folder, self.tmp / "unsafe"))
        m = json.loads((unsafe / "manifest.json").read_text())
        m["files"].append({"path": "projects/../../escape.txt", "size": 1, "sha256": "0", "linked": False})
        (unsafe / "manifest.json").write_text(json.dumps(m))
        partial = Path(shutil.copytree(folder, self.tmp / "partial"))
        m = json.loads((partial / "manifest.json").read_text())
        m["kind"] = "purged-campaign"
        (partial / "manifest.json").write_text(json.dumps(m))
        for bad, words in [(damaged, "didn't verify"), (unsafe, "unsafe path"),
                           (partial, "partial backup"), (self.tmp / "nothing", "not a Clipping Studio backup")]:
            with self.assertRaises(BackupError, msg=bad) as cm:
                restore_backup(self.tmp, bad)
            self.assertIn(words, str(cm.exception))
        self.assertEqual(snapshot(self.tmp), before)
        self.assertEqual(list(self.tmp.glob("pre-restore-*")), [])

    def test_failed_restore_puts_everything_back(self):
        folder = create_backup(self.tmp)
        self.campaigns.create({"name": "After backup"})
        current = snapshot(self.tmp)
        with mock.patch("clipper.backup.shutil.copy2", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                restore_backup(self.tmp, folder)
        self.assertEqual(snapshot(self.tmp), current)
        self.assertEqual(len(list(self.tmp.glob("failed-restore-*"))), 1)

    def test_first_start_makes_one_automatic_backup(self):
        report = startup(self.config, self.store, self.campaigns, self.guidelines)
        self.assertTrue(report["backup"])
        self.assertEqual(verify_backup(Path(report["backup"])), [])
        self.assertIsNone(startup(self.config, self.store, self.campaigns, self.guidelines)["backup"])
        self.assertEqual(len([b for b in list_backups(self.tmp) if b["kind"] == "backup"]), 1)

    def test_command_line(self):
        env = {**os.environ, "CLIPPER_DATA_DIR": str(self.tmp), "PORT": "1"}
        run = lambda *a: subprocess.run([sys.executable, "-m", "clipper.backup", *a], cwd=ROOT,
                                        env=env, capture_output=True, text=True, timeout=60)
        out = run("create", "--label", "Before Test!")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Backup complete", out.stdout)
        folder = next((self.tmp / "backups").glob("*-before-test"))
        self.assertIn("verified", run("verify", str(folder)).stdout)
        self.assertIn(str(folder), run("list").stdout)
        out = run("restore", str(folder))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("moved (not deleted)", out.stdout)


if __name__ == "__main__":
    unittest.main()
