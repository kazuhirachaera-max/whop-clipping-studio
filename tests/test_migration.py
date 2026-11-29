"""Old project files (versions 0.1–0.2.1) keep working and are never damaged."""

import json
import unittest

from clipper.migrations import startup
from clipper.storage import PROJECT_SCHEMA_VERSION

from helpers import DataTestCase, sha, write_v1_project


class MigrationTest(DataTestCase):
    def test_old_project_reads_as_unassigned_without_changing_the_file(self):
        pdir = write_v1_project(self.tmp)
        files_before = {f.name: sha(f) for f in pdir.iterdir()}
        p = self.store.get_project("0123456789abcdef")
        self.assertIsNone(p["campaign_id"])
        self.assertEqual(p["caption_drafts"], {"tiktok": "", "instagram": "", "youtube": ""})
        self.assertEqual((p["performance"], p["compliance_confirmations"]), ([], {}))
        # all existing data is still there
        self.assertEqual(p["brief_text"], "Use #ad. Tag @someone.")
        self.assertEqual(p["brief_file"]["stored_name"], "brief.pdf")
        self.assertEqual(p["youtube_reference"]["video_id"], "AXjk2qZ8_7Y")
        self.assertEqual(p["video"]["source"]["type"], "upload")
        self.assertEqual(p["content_type_label"], "GTA 6")
        self.store.list_projects()
        startup(self.config, self.store, self.campaigns, self.guidelines)
        self.assertEqual({f.name: sha(f) for f in pdir.iterdir()}, files_before)

    def test_first_save_keeps_a_one_time_backup_and_preserves_everything(self):
        pdir = write_v1_project(self.tmp)
        original = (pdir / "project.json").read_bytes()
        video_before = sha(pdir / "video.mp4")
        self.store.update_project("0123456789abcdef", {"name": "Renamed"})
        self.assertEqual((pdir / "project.v1.bak.json").read_bytes(), original)
        saved = json.loads((pdir / "project.json").read_text())
        old = json.loads(original)
        self.assertEqual(saved["schema_version"], PROJECT_SCHEMA_VERSION)
        for key, value in old.items():
            if key not in ("name", "updated_at"):
                self.assertEqual(saved[key], value, key)
        self.assertEqual(saved["name"], "Renamed")
        self.assertEqual(sha(pdir / "video.mp4"), video_before)
        # a second save never overwrites the one-time backup
        self.store.update_project("0123456789abcdef", {"name": "Again"})
        self.assertEqual((pdir / "project.v1.bak.json").read_bytes(), original)

    def test_oldest_phase1_project_without_reference_or_source(self):
        pdir = write_v1_project(self.tmp, extra={"youtube_reference": None})
        raw = json.loads((pdir / "project.json").read_text())
        del raw["youtube_reference"]
        raw["video"].pop("source")
        (pdir / "project.json").write_text(json.dumps(raw))
        p = self.store.get_project("0123456789abcdef")
        self.assertIsNone(p["youtube_reference"])
        self.assertNotIn("source_label", p["video"])
        self.store.assign_campaign("0123456789abcdef", self.campaigns.create({"name": "C"})["id"])
        self.assertTrue((pdir / "project.v1.bak.json").exists())

    def test_new_projects_are_created_at_the_current_schema(self):
        p = self.store.create_project({"name": "New"})
        raw = json.loads((self.tmp / "projects" / p["id"] / "project.json").read_text())
        self.assertEqual(raw["schema_version"], PROJECT_SCHEMA_VERSION)
        self.assertIsNone(raw["campaign_id"])
        self.assertFalse((self.tmp / "projects" / p["id"] / "project.v1.bak.json").exists())

    def test_changing_campaign_clears_confirmations_from_the_old_campaign(self):
        a = self.campaigns.create({"name": "A"})
        b = self.campaigns.create({"name": "B"})
        p = self.new_project(campaign_id=a["id"])
        pfile = self.tmp / "projects" / p["id"] / "project.json"
        raw = json.loads(pfile.read_text())
        raw["compliance_confirmations"] = {"audience-tier": {"decision": "confirmed"}}
        raw["campaign_source_id"] = "aaaaaaaaaaaaaaaa"
        pfile.write_text(json.dumps(raw))
        self.store.assign_campaign(p["id"], a["id"])  # same campaign: kept
        self.assertTrue(self.store.get_project(p["id"])["compliance_confirmations"])
        moved = self.store.assign_campaign(p["id"], b["id"])
        self.assertEqual((moved["campaign_id"], moved["compliance_confirmations"],
                          moved["campaign_source_id"]), (b["id"], {}, None))


if __name__ == "__main__":
    unittest.main()
