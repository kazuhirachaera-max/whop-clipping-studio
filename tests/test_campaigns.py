"""Campaign store, guidelines and the example profile (milestone 1, data layer)."""

import json
import re
import time
import unittest
from pathlib import Path

from clipper.campaigns import CAMPAIGN_CATEGORIES, empty_logo_settings, empty_rules
from clipper.guidelines import DEFAULT_GUIDELINES, effective_guidelines
from clipper.migrations import startup
from clipper.storage import StoreError

from helpers import DataTestCase, sha

ROOT = Path(__file__).resolve().parent.parent


class CampaignCrudTest(DataTestCase):
    def test_new_campaign_starts_from_the_empty_template(self):
        c = self.campaigns.create({"name": "Podcast clips", "category": "podcast",
                                   "creator": "Some Host"})
        self.assertEqual(c["rules"], empty_rules())
        self.assertEqual((c["sources"], c["logos"], c["unclear"], c["guidelines"]), ([], [], [], {}))
        self.assertEqual(c["logo_settings"], empty_logo_settings())
        self.assertEqual((c["is_example"], c["status"], c["category_label"]),
                         (False, "active", "Podcast"))
        self.assertTrue(Path(self.tmp, "campaigns", c["id"], "campaign.json").exists())

    def test_create_and_edit_validation(self):
        for bad, words in [
            ({}, "name"),
            ({"name": "  "}, "name"),
            ({"name": "x", "category": "nope"}, "category"),
            ({"name": "x", "is_example": True}, "can't be changed"),
            ({"name": "x", "rules": {"caption": {"first_lines": {}}}}, "unknown setting"),
            ({"name": "x", "rules": {"colour": {}}}, "unknown rule group"),
            ({"name": "x", "rules": {"clip": {"min_seconds": 60, "max_seconds": 15}}}, "maximum"),
            ({"name": "x", "rules": {"clip": {"min_seconds": "ten"}}}, "number"),
            ({"name": "x", "rules": {"clip": {"min_seconds": True}}}, "number"),
            ({"name": "x", "rules": {"clip": {"clips_required": 2.5}}}, "whole number"),
            ({"name": "x", "rules": {"clip": {"aspect_ratio": "2:1"}}}, "9:16"),
            ({"name": "x", "rules": {"clip": {"min_resolution": "big"}}}, "1080x1920"),
            ({"name": "x", "rules": {"clip": {"platforms": ["myspace"]}}}, "tiktok"),
            ({"name": "x", "rules": {"content": {"freshness": {"mode": "after_date"}}}}, "after a date"),
            ({"name": "x", "rules": {"content": {"freshness": {"mode": "any", "after_date": "31/12/26"}}}}, "date"),
            ({"name": "x", "rules": {"performance": {"engagement_formula": {"numerator": ["views"], "denominator": "views"}}}}, "numerator"),
            ({"name": "x", "rules": {"performance": {"min_engagement_rate_pct": 150}}}, "between"),
            ({"name": "x", "guidelines": {"Bad Id!": "required"}}, "guideline id"),
            ({"name": "x", "guidelines": {"no-stealing": "mandatory"}}, "inherit"),
            ({"name": "x", "unclear": [{"text": ""}]}, "empty"),
            ({"name": "x" * 121}, "120"),
        ]:
            with self.assertRaises(StoreError, msg=bad) as cm:
                self.campaigns.create(bad)
            self.assertEqual(cm.exception.status, 400)
            self.assertIn(words, cm.exception.message, bad)

    def test_empty_text_means_not_set(self):
        c = self.campaigns.create({"name": "A", "rules": {
            "clip": {"min_resolution": " ", "aspect_ratio": None},
            "content": {"freshness": {"mode": None, "after_date": ""}}}})
        self.assertIsNone(c["rules"]["clip"]["min_resolution"])
        self.assertIsNone(c["rules"]["content"]["freshness"]["after_date"])
        c = self.campaigns.update(c["id"], {"rules": {"clip": {"min_resolution": "1080×1920"}}})
        self.assertEqual(c["rules"]["clip"]["min_resolution"], "1080x1920")

    def test_section_edit_replaces_one_section_only(self):
        c = self.campaigns.create({"name": "A", "rules": {
            "caption": {"required_hashtags": ["#ad", "#AD", " ", "#gaming"],
                        "first_line": {"tiktok": "@a"}},
            "clip": {"min_seconds": 15, "max_seconds": 60, "preferred_seconds": 30,
                     "platforms": ["tiktok", "tiktok", "youtube"]}}})
        self.assertEqual(c["rules"]["caption"]["required_hashtags"], ["#ad", "#gaming"])
        self.assertEqual(c["rules"]["clip"]["platforms"], ["tiktok", "youtube"])
        c = self.campaigns.update(c["id"], {"rules": {"caption": {"required_mentions": ["@b"]}}})
        # caption replaced as a whole (missing keys → unset), clip untouched
        self.assertEqual(c["rules"]["caption"]["required_hashtags"], [])
        self.assertEqual(c["rules"]["caption"]["first_line"]["tiktok"], "")
        self.assertEqual(c["rules"]["clip"]["min_seconds"], 15.0)
        formula = {"numerator": ["likes", "comments"], "denominator": "followers", "note": "brief §3"}
        c = self.campaigns.update(c["id"], {"rules": {"performance": {"engagement_formula": formula,
                                                                      "min_engagement_rate_pct": 1}}})
        self.assertEqual(c["rules"]["performance"]["engagement_formula"], formula)

    def test_guideline_overrides_and_unclear_items(self):
        c = self.campaigns.create({"name": "A", "guidelines": {"no-stealing": "required",
                                                               "review-content": "inherit"},
                                   "unclear": [{"text": "Two lengths given", "origin": "brief"}]})
        self.assertEqual(c["guidelines"], {"no-stealing": "required"})  # inherit isn't stored
        self.assertEqual(c["open_unclear"], 1)
        self.assertRegex(c["unclear"][0]["id"], r"^[a-f0-9]{16}$")

    def test_sources(self):
        c = self.campaigns.create({"name": "A"})
        c = self.campaigns.add_source(c["id"], {"type": "youtube_channel",
                                                "url": "https://www.youtube.com/@Host",
                                                "handle": "@Host"})
        sid = c["sources"][0]["id"]
        for bad in [{"type": "tv", "url": "https://x.com"}, {"type": "website", "url": "ftp://x"},
                    {"type": "website", "url": "https://x.com", "handle": "no-at"},
                    {"type": "website", "url": "https://x.com", "cookie": "x"}]:
            with self.assertRaises(StoreError, msg=bad):
                self.campaigns.add_source(c["id"], bad)
        c = self.campaigns.remove_source(c["id"], sid)
        self.assertEqual(c["sources"], [])

    def test_unlimited_campaigns(self):
        ids = {self.campaigns.create({"name": f"Campaign {i}", "category": "education"})["id"]
               for i in range(200)}
        listed = self.campaigns.list()
        self.assertEqual(len(listed), 200)
        self.assertEqual({c["id"] for c in listed}, ids)

    def test_invalid_ids_never_touch_the_disk(self):
        for cid in ["../../etc", "..", "", "0123456789ABCDEF", "0123456789abcdef/x", "%2e%2e"]:
            with self.assertRaises(StoreError) as cm:
                self.campaigns.get(cid)
            self.assertEqual(cm.exception.status, 404)


class IsolationBasicsTest(DataTestCase):
    """Milestone-1 level isolation: data never leaks between campaigns."""

    def test_new_campaign_inherits_nothing_from_the_example(self):
        example = self.campaigns.create_example()
        self.assertTrue(example["rules"]["caption"]["first_line"]["tiktok"])  # example has rules
        b = self.campaigns.create({"name": "Business podcast", "category": "business"})
        self.assertEqual(b["rules"], empty_rules())
        self.assertEqual((b["sources"], b["guidelines"], b["unclear"]), ([], {}, []))

    def test_editing_one_campaign_never_changes_another(self):
        a = self.campaigns.create_example()
        b = self.campaigns.create({"name": "B"})
        b_file = self.tmp / "campaigns" / b["id"] / "campaign.json"
        before = sha(b_file)
        self.campaigns.update(a["id"], {"rules": {"caption": {"required_hashtags": ["#new"]}}})
        self.assertEqual(sha(b_file), before)
        a_file = self.tmp / "campaigns" / a["id"] / "campaign.json"
        before = sha(a_file)
        self.campaigns.update(b["id"], {"rules": {"clip": {"max_seconds": 90}}})
        self.assertEqual(sha(a_file), before)

    def test_duplicate_is_an_independent_deep_copy(self):
        a = self.campaigns.create_example()
        d = self.campaigns.duplicate(a["id"])
        self.assertNotEqual(d["id"], a["id"])
        self.assertEqual(d["name"], "Copy of " + a["name"])
        self.assertFalse(d["is_example"])
        self.assertEqual(d["rules"], a["rules"])
        self.campaigns.update(d["id"], {"rules": {"caption": {"first_line": {"tiktok": "@other"}}}})
        self.assertEqual(self.campaigns.get(a["id"])["rules"]["caption"]["first_line"]["tiktok"],
                         a["rules"]["caption"]["first_line"]["tiktok"])

    def test_no_campaign_values_are_hardcoded_in_source(self):
        """Example-campaign names and brands may only appear in the example data file."""
        pattern = re.compile(r"foltyn|\bstake\b|rainbet|kalshi", re.I)
        offenders = []
        for path in (ROOT / "clipper").rglob("*"):
            if path.suffix in (".py", ".js", ".html", ".css") and pattern.search(path.read_text()):
                offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])


class TrashTest(DataTestCase):
    def test_delete_moves_to_trash_and_unassigns_projects_without_deleting_them(self):
        c = self.campaigns.create({"name": "Doomed"})
        p = self.new_project(campaign_id=c["id"], video=True)
        video = self.tmp / "projects" / p["id"] / "video.mp4"
        before = sha(video)
        result = self.campaigns.delete(c["id"])
        self.assertEqual(result["unassigned_projects"], 1)
        self.assertFalse((self.tmp / "campaigns" / c["id"]).exists())
        self.assertTrue((self.tmp / "campaigns_trash" / c["id"] / "campaign.json").exists())
        project = self.store.get_project(p["id"])
        self.assertIsNone(project["campaign_id"])
        self.assertEqual(project["former_campaign_name"], "Doomed")
        self.assertEqual(sha(video), before)
        self.assertEqual([t["id"] for t in self.campaigns.list_trash()], [c["id"]])
        with self.assertRaises(StoreError):
            self.campaigns.get(c["id"])

    def test_restore_relinks_projects_unless_reassigned(self):
        c = self.campaigns.create({"name": "Back soon"})
        other = self.campaigns.create({"name": "Other"})
        p1 = self.new_project("one", c["id"])
        p2 = self.new_project("two", c["id"])
        self.campaigns.delete(c["id"])
        self.store.assign_campaign(p2["id"], other["id"])  # user moved this one meanwhile
        restored = self.campaigns.restore(c["id"])
        self.assertEqual(restored["relinked_projects"], 1)
        self.assertEqual(self.store.get_project(p1["id"])["campaign_id"], c["id"])
        self.assertEqual(self.store.get_project(p2["id"])["campaign_id"], other["id"])
        self.assertNotIn("deleted_at", restored)

    def test_purge_after_retention_backs_up_and_never_touches_projects(self):
        c = self.campaigns.create({"name": "Old"})
        p = self.new_project(campaign_id=c["id"], video=True)
        video = self.tmp / "projects" / p["id"] / "video.mp4"
        before = sha(video)
        self.campaigns.delete(c["id"])
        self.assertEqual(self.campaigns.purge_expired(now=time.time() + 29 * 86400), [])
        self.assertEqual(self.campaigns.purge_expired(now=time.time() + 31 * 86400), [c["id"]])
        self.assertFalse((self.tmp / "campaigns_trash" / c["id"]).exists())
        backups = [b for b in (self.tmp / "backups").iterdir() if "purged-campaign" in b.name]
        self.assertEqual(len(backups), 1)
        manifest = json.loads((backups[0] / "manifest.json").read_text())
        self.assertEqual(manifest["kind"], "purged-campaign")
        self.assertTrue((backups[0] / "campaigns_trash" / c["id"] / "campaign.json").exists())
        self.assertEqual(sha(video), before)
        self.assertTrue(self.store.get_project(p["id"]))


class GuidelinesTest(DataTestCase):
    def test_defaults_are_recommended_never_mandatory(self):
        items = self.guidelines.list()
        self.assertEqual([i["id"] for i in items], [g[0] for g in DEFAULT_GUIDELINES])
        self.assertTrue(all(i["enabled"] and i["built_in"] for i in items))
        eff = effective_guidelines(items, {})
        self.assertEqual({e["mode"] for e in eff}, {"recommended"})

    def test_edit_disable_add_remove(self):
        items = self.guidelines.list()
        items[0]["text"] = "Quality first, always."
        items[1]["enabled"] = False
        items = [i for i in items if i["id"] != "no-low-effort"]
        items.append({"text": "Credit the original creator", "enabled": True})
        saved = self.guidelines.replace(items)
        self.assertEqual(saved[0]["text"], "Quality first, always.")
        self.assertFalse(saved[1]["enabled"])
        self.assertNotIn("no-low-effort", [i["id"] for i in saved])
        self.assertEqual(saved[-1]["id"], "credit-the-original-creator")
        self.assertFalse(saved[-1]["built_in"])
        for bad in [[{"id": "x", "text": ""}], [{"id": "Bad Id", "text": "a"}],
                    [{"id": "a", "text": "x"}, {"id": "a", "text": "y"}],
                    [{"text": "a", "enabled": "yes"}], "nope"]:
            with self.assertRaises(StoreError, msg=bad):
                self.guidelines.replace(bad)

    def test_effective_modes(self):
        items = self.guidelines.list()
        items[1]["enabled"] = False
        eff = {e["id"]: e for e in effective_guidelines(
            items, {"quality-over-quantity": "required", "no-stealing": "off",
                    "removed-guideline": "required"})}
        self.assertEqual((eff["quality-over-quantity"]["mode"], eff["quality-over-quantity"]["set_by"]),
                         ("required", "campaign"))
        self.assertEqual(eff["good-audio-video"]["mode"], "off")      # disabled globally
        self.assertEqual(eff["no-stealing"]["mode"], "off")           # turned off by campaign
        self.assertEqual(eff["review-content"]["mode"], "recommended")
        self.assertNotIn("removed-guideline", eff)


class ExampleAndStartupTest(DataTestCase):
    def test_example_profile_comes_from_the_data_file(self):
        c = self.campaigns.create_example()
        self.assertTrue(c["is_example"])
        self.assertEqual((c["name"], c["category"], c["topic"]), ("Foltyn GTA Clipper", "gaming", "GTA 6"))
        self.assertEqual(c["sources"][0]["handle"], "@FoltynGaming3")
        fl = c["rules"]["caption"]["first_line"]
        self.assertEqual((fl["instagram"], fl["youtube"], fl["tiktok"]),
                         ("@realfoltyn", "@FoltynFamily", "@klfoltyn"))
        self.assertEqual(c["rules"]["performance"]["min_engagement_rate_pct"], 0.75)
        self.assertIsNone(c["rules"]["performance"]["engagement_formula"])  # not in the brief
        self.assertEqual(c["rules"]["performance"]["audience_tier"], "T1")
        self.assertEqual(c["rules"]["content"]["excluded_topics"], ["GTA 5"])
        self.assertEqual(c["rules"]["branding"]["prohibited_logos"], ["Stake", "Rainbet", "Kalshi"])
        self.assertIsNone(c["rules"]["clip"]["min_seconds"])               # not in the brief
        self.assertIsNone(c["rules"]["branding"]["logo_required"])         # not in the brief
        self.assertEqual(c["open_unclear"], 2)
        self.assertEqual(set(c["guidelines"]) - {g[0] for g in DEFAULT_GUIDELINES}, set())

    def test_example_is_seeded_once_and_never_comes_back(self):
        report = startup(self.config, self.store, self.campaigns, self.guidelines)
        self.assertTrue(report["guidelines_created"])
        cid = report["example_created"]
        self.assertTrue(cid)
        self.assertEqual([c["id"] for c in self.campaigns.list()], [cid])
        self.assertIsNone(startup(self.config, self.store, self.campaigns,
                                  self.guidelines)["example_created"])  # restart: no duplicate
        self.campaigns.delete(cid)
        self.assertIsNone(startup(self.config, self.store, self.campaigns,
                                  self.guidelines)["example_created"])  # deleted stays deleted
        self.assertEqual(self.campaigns.list(), [])
        again = self.campaigns.create_example()  # the "Add example campaign" button
        self.assertTrue(again["is_example"])

    def test_categories_cover_the_brief(self):
        for key in ["gaming", "podcast", "interview", "business", "motivation_lifestyle",
                    "education", "influencer", "product_promotion", "other"]:
            self.assertIn(key, CAMPAIGN_CATEGORIES)


if __name__ == "__main__":
    unittest.main()
