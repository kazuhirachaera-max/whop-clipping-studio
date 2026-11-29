"""Milestone 5: the universal compliance checker.

Covers the 15 required scenarios: Foltyn tagging, the 0.75% threshold, a Podcast campaign
with zero rules, independent new campaigns, global guidelines vs campaign rules, missing
tags, duplicate captions, missing engagement data, below/above threshold, manual review
status, unverified quality, isolation, old projects, data preservation, and no automatic
approval or publishing. Plus confirmations, staleness, logo, output and migration cases.
"""

import hashlib
import http.client
import io
import json
import re
import shutil
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from clipper import compliance
from clipper.config import Config
from clipper.guidelines import DEFAULT_GUIDELINES, ORIGINAL_DEFAULT_IDS, GuidelineStore
from clipper.migrations import startup
from clipper.server import make_server

from helpers import DataTestCase, fake_video, write_v1_project

ROOT = Path(__file__).resolve().parent.parent


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ComplianceApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="clipper-comp-"))
        write_v1_project(cls.tmp, pid="aaaaaaaaaaaaaaaa")       # a v0.2-era project
        cls.app = make_server(Config(data_dir=cls.tmp, host="127.0.0.1", port=0, disk_reserve_bytes=0))
        cls.port = cls.app.server_address[1]
        cls.store = cls.app.RequestHandlerClass.store
        cls.campaigns = cls.app.RequestHandlerClass.campaigns
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        cls.example = next(c for c in cls.campaigns.list() if c["is_example"])["id"]

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---------------------------------------------------------------- helpers
    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                     headers={"Content-Type": "application/json"} if body is not None else {})
        res = conn.getresponse()
        out = res.read()
        conn.close()
        return res.status, (json.loads(out) if out else None)

    def campaign(self, name="Podcast", **fields):
        status, c = self.req("POST", "/api/campaigns", {"name": name, "category": "podcast", **fields})
        self.assertEqual(status, 201, c)
        return c

    def project(self, campaign_id=None, video=False, drafts=None, posts=None, name="P"):
        status, p = self.req("POST", "/api/projects", {"name": name, "campaign_id": campaign_id})
        self.assertEqual(status, 201, p)
        if video:
            self.add_video(p["id"])
        patch = {}
        if drafts is not None:
            patch["caption_drafts"] = {"tiktok": "", "instagram": "", "youtube": "", **drafts}
        if posts is not None:
            patch["performance"] = posts
        if patch:
            status, p = self.req("PATCH", f"/api/projects/{p['id']}", patch)
            self.assertEqual(status, 200, p)
        return p

    def add_video(self, pid, uploaded_at=1.0, name="v.mp4"):
        pdir = self.tmp / "projects" / pid
        (pdir / "video.mp4").write_bytes(fake_video())
        raw = json.loads((pdir / "project.json").read_text())
        raw["video"] = {"original_name": name, "stored_name": "video.mp4", "size": 300_000,
                        "uploaded_at": uploaded_at,
                        "source": {"type": "upload", "permission_confirmed_at": uploaded_at}}
        (pdir / "project.json").write_text(json.dumps(raw))

    def comp(self, pid):
        status, r = self.req("GET", f"/api/projects/{pid}/compliance")
        self.assertEqual(status, 200, r)
        return r

    @staticmethod
    def check(r, cid):
        return next((c for c in r["checks"] if c["id"] == cid), None)

    def answer(self, pid, cid, decision, note=""):
        return self.req("POST", f"/api/projects/{pid}/compliance/confirm",
                        {"check_id": cid, "decision": decision, "note": note})

    # ------------------------------------------- 1 + 6: example tags, missing mandatory tags
    def test_01_example_first_line_tags_per_platform(self):
        p = self.project(self.example, drafts={
            "tiktok": "Poor to rich in one heist #gta6",                     # tag missing
            "instagram": "Insane heist\n@realfoltyn",                         # tag not on the first line
            "youtube": "@FOLTYNFAMILY craziest heist"})                       # right tag, different case
        r = self.comp(p["id"])
        tt, ig, yt = (self.check(r, f"caption.{k}.first_line") for k in ("tiktok", "instagram", "youtube"))
        self.assertEqual((tt["status"], ig["status"], yt["status"]), ("fail", "fail", "pass"))
        self.assertIn("@klfoltyn", tt["detail"])
        self.assertIn("not on the first line", ig["detail"])
        self.assertEqual(tt["fix"], "Start the TikTok caption with: @klfoltyn")
        self.assertEqual((r["overall"], r["mandatory_failures"]), ("fail", 2))
        # a TikTok tag on Instagram doesn't count: each platform has its own requirement
        self.req("PATCH", f"/api/projects/{p['id']}", {"caption_drafts": {
            "tiktok": "@klfoltyn heist", "instagram": "@klfoltyn heist", "youtube": "@FoltynFamily heist"}})
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "caption.tiktok.first_line")["status"], "pass")
        self.assertEqual(self.check(r, "caption.instagram.first_line")["status"], "fail")

    # ------------------------------------------------------- 2 + 9: example 0.75% threshold
    def test_02_example_engagement_threshold(self):
        low = {"platform": "tiktok", "views": 10_000, "likes": 40, "comments": 5, "shares": 2, "saves": 1}  # 0.48%
        p = self.project(self.example, posts=[low])
        r = self.comp(p["id"])
        rate = self.check(r, "engagement.rate")
        self.assertEqual(rate["label"], "Engagement at least 0.75%")
        self.assertEqual(rate["status"], "review")               # formula not agreed yet: never auto-pass/fail
        self.assertIn("would fail", rate["detail"])
        self.assertEqual(self.check(r, "engagement.formula")["status"], "review")
        status, r = self.answer(p["id"], "engagement.formula", "clear")
        self.assertEqual(status, 200, r)
        self.assertEqual(self.check(r, "engagement.rate")["status"], "fail")
        self.assertIn("0.48%", self.check(r, "engagement.rate")["detail"])
        high = {**low, "likes": 120}                               # 1.28%
        self.req("PATCH", f"/api/projects/{p['id']}", {"performance": [high]})
        self.assertEqual(self.check(self.comp(p["id"]), "engagement.rate")["status"], "pass")

    def test_09_campaign_formula_below_and_above(self):
        c = self.campaign("Formula campaign", rules={"performance": {
            "min_engagement_rate_pct": 3, "engagement_formula": {"numerator": ["likes"], "denominator": "followers"}}})
        p = self.project(c["id"], posts=[{"platform": "instagram", "likes": 20, "followers": 1000}])   # 2%
        r = self.comp(p["id"])
        self.assertIsNone(self.check(r, "engagement.formula"))     # the campaign set its own formula
        self.assertEqual(self.check(r, "engagement.rate")["status"], "fail")
        self.assertIn("(likes) ÷ followers × 100", self.check(r, "engagement.rate")["detail"])
        self.req("PATCH", f"/api/projects/{p['id']}", {"performance": [{"platform": "instagram", "likes": 40, "followers": 1000}]})
        self.assertEqual(self.check(self.comp(p["id"]), "engagement.rate")["status"], "pass")

    # ------------------------------------------------------- 3: zero-rule podcast campaign
    def test_03_podcast_with_zero_rules(self):
        c = self.campaign("Empty podcast")
        p = self.project(c["id"], video=True, drafts={"tiktok": "Great episode about money"},
                         posts=[{"platform": "tiktok", "views": 100, "likes": 0}])
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "campaign.rules")["status"], "not_verified")
        self.assertNotEqual(r["overall"], "pass")                  # zero rules can never pass
        self.assertEqual(r["counts"]["fail"], 0)
        self.assertEqual(self.check(r, "engagement.rate")["status"], "not_applicable")
        self.assertFalse([x for x in r["checks"] if x["id"].startswith("caption.")])
        text = json.dumps(r).lower()
        for leaked in ["klfoltyn", "realfoltyn", "foltynfamily", "0.75", "gta 5", "kalshi", "t1 audience\""]:
            self.assertNotIn(leaked, text)

    # ------------------------------------------------------- 4: new campaign, independent rules
    def test_04_new_campaign_independent_rules(self):
        c = self.campaign("Brand promo", category="product_promotion", rules={"caption": {
            "required_hashtags": ["#ad"], "required_mentions": ["@brand"], "prohibited_phrases": ["giveaway"],
            "max_length": 60, "first_line": {"any": "@brand"}}})
        p = self.project(c["id"], drafts={"tiktok": "Win this giveaway now! #adventure",
                                          "instagram": "@brand our new bottle is here #ad"})
        r = self.comp(p["id"])
        req_tt = self.check(r, "caption.tiktok.required")
        self.assertEqual(req_tt["status"], "fail")
        self.assertIn("#ad", req_tt["detail"])                    # "#adventure" doesn't count as #ad
        self.assertIn("@brand", req_tt["detail"])
        self.assertEqual(self.check(r, "caption.tiktok.prohibited")["status"], "fail")
        self.assertEqual(self.check(r, "caption.tiktok.first_line")["status"], "fail")
        self.assertEqual(self.check(r, "caption.instagram.required")["status"], "pass")
        self.assertEqual(self.check(r, "caption.instagram.first_line")["status"], "pass")
        self.assertEqual(self.check(r, "caption.instagram.length")["status"], "pass")
        self.req("PATCH", f"/api/projects/{p['id']}", {"caption_drafts": {"instagram": "@brand " + "x" * 80 + " #ad", "tiktok": "", "youtube": ""}})
        self.assertEqual(self.check(self.comp(p["id"]), "caption.instagram.length")["status"], "fail")
        self.assertNotIn("klfoltyn", json.dumps(r).lower())

    # ------------------------------------------------------- 5: guidelines kept separate
    def test_05_global_guidelines_are_separate_from_campaign_rules(self):
        c = self.campaign("Guideline test", guidelines={"no-stealing": "required", "quality-over-quantity": "off"})
        p = self.project(c["id"])
        r = self.comp(p["id"])
        g = [x for x in r["checks"] if x["group"] == "guidelines"]
        self.assertTrue(g and all(x["id"].startswith("guideline:") for x in g))
        self.assertFalse([x for x in r["checks"] if x["group"] != "guidelines" and x["id"].startswith("guideline:")])
        by = {x["id"]: x for x in g}
        self.assertTrue(by["guideline:no-stealing"]["mandatory"])              # required by this campaign
        self.assertNotIn("guideline:quality-over-quantity", by)                # turned off by this campaign
        self.assertFalse(by["guideline:review-content"]["mandatory"])          # global default: recommended
        self.assertIn("guideline:t1-audience", by)                             # new global guideline, recommended
        self.assertFalse(by["guideline:t1-audience"]["mandatory"])
        # guidelines never turn into campaign rules
        self.assertEqual(self.req("GET", f"/api/campaigns/{c['id']}")[1]["rules"]["performance"]["audience_tier"], "")
        # switching a global guideline off removes it for campaigns that inherit it
        status, data = self.req("GET", "/api/guidelines")
        items = [{**i, "enabled": i["id"] != "review-content" and i["enabled"]} for i in data["items"]]
        self.req("PUT", "/api/guidelines", {"items": items})
        self.assertIsNone(self.check(self.comp(p["id"]), "guideline:review-content"))
        self.req("PUT", "/api/guidelines", {"items": [{**i, "enabled": True} for i in data["items"]]})

    # ------------------------------------------------------- 7: duplicate / similar captions
    def test_07_duplicate_and_similar_captions_within_one_campaign_only(self):
        c = self.campaign("Dupes", rules={"caption": {"unique_caption_required": True}})
        base = "This vault heist went completely wrong and we lost everything in seconds"
        self.project(c["id"], drafts={"tiktok": base}, name="First")
        same = self.project(c["id"], drafts={"instagram": base.upper() + "!!"}, name="Second")
        r = self.comp(same["id"])
        d = self.check(r, "caption.duplicates")
        self.assertEqual(d["status"], "fail")
        self.assertIn("“First”", d["detail"])
        similar = self.project(c["id"], drafts={"tiktok": "This vault heist went totally wrong and we lost everything in seconds"},
                               name="Third")
        self.assertEqual(self.check(self.comp(similar["id"]), "caption.duplicates")["status"], "review")
        other = self.campaign("Other dupes", rules={"caption": {"unique_caption_required": True}})
        elsewhere = self.project(other["id"], drafts={"tiktok": base})
        self.assertEqual(self.check(self.comp(elsewhere["id"]), "caption.duplicates")["status"], "pass")
        self.assertEqual(self.check(r, "caption.own_words")["method"], "manual")   # other creators can't be checked

    # ------------------------------------------------------- 8: missing engagement data
    def test_08_missing_engagement_data_is_not_verified(self):
        c = self.campaign("Engagement", rules={"performance": {"min_engagement_rate_pct": 2,
                                                              "engagement_formula": {"numerator": ["likes"], "denominator": "views"}}})
        p = self.project(c["id"])
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "engagement.rate")["status"], "not_verified")
        self.assertIn("Not verified", self.check(r, "engagement.rate")["detail"])
        self.req("PATCH", f"/api/projects/{p['id']}", {"performance": [{"platform": "tiktok", "likes": 50}]})
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "engagement.rate")["status"], "not_verified")
        self.assertIn("views", self.check(r, "engagement.rate")["detail"])

    # ------------------------------------------------------- 10: manual review status
    def test_10_manual_review_status(self):
        c = self.campaign("Review flow", rules={"caption": {"required_hashtags": ["#ad"]}})
        p = self.project(c["id"], video=True, drafts={"tiktok": "no tag here"})
        r = self.comp(p["id"])
        self.assertEqual(r["review"]["state"], "not_reviewed")
        status, err = self.req("POST", f"/api/projects/{p['id']}/compliance/review", {"decision": "proceed"})
        self.assertEqual(status, 409)                                   # blocked while a required check fails
        self.assertIn("failed", err["error"])
        status, r = self.req("POST", f"/api/projects/{p['id']}/compliance/review", {"decision": "hold", "note": "fix tags"})
        self.assertEqual((r["review"]["state"], r["review"]["review"]["decision"]), ("reviewed", "hold"))
        self.req("PATCH", f"/api/projects/{p['id']}", {"caption_drafts": {"tiktok": "now with #ad", "instagram": "", "youtube": ""}})
        r = self.comp(p["id"])
        self.assertEqual(r["review"]["state"], "review_required")        # results changed since the review
        self.assertEqual(r["mandatory_failures"], 0)
        status, r = self.req("POST", f"/api/projects/{p['id']}/compliance/review", {"decision": "proceed"})
        self.assertEqual((status, r["review"]["review"]["decision"]), (200, "proceed"))
        self.assertEqual(self.req("POST", f"/api/projects/{p['id']}/compliance/review", {"decision": "approve"})[0], 400)

    # ------------------------------------------------------- 11: unverified video/audio quality
    def test_11_quality_is_manual_and_resets_with_a_new_video(self):
        c = self.campaign("Quality")
        p = self.project(c["id"], video=True)
        r = self.comp(p["id"])
        for cid in ("quality.video", "quality.audio"):
            q = self.check(r, cid)
            self.assertEqual((q["status"], q["method"], q["mandatory"]), ("review", "manual", True))
            self.assertIn("can't be inspected automatically", q["detail"])
        self.assertEqual(self.check(r, "quality.source_size")["status"], "not_verified")
        status, r = self.answer(p["id"], "quality.video", "clear", "watched it")
        q = self.check(r, "quality.video")
        self.assertEqual((q["status"], q["method"], q["confirmation"]["note"]), ("pass", "confirmed", "watched it"))
        status, r = self.answer(p["id"], "quality.audio", "problem", "echo")
        self.assertEqual(self.check(r, "quality.audio")["status"], "fail")
        self.add_video(p["id"], uploaded_at=2.0)                         # a new video: old answers no longer apply
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "quality.video")["status"], "review")
        self.assertTrue(self.check(r, "quality.video")["stale_confirmation"])
        status, r = self.req("DELETE", f"/api/projects/{p['id']}/compliance/confirm/quality.video")
        self.assertNotIn("quality.video", self.store.get_project(p["id"])["compliance_confirmations"])

    def test_answers_cannot_override_automatic_checks(self):
        c = self.campaign("Automatic", rules={"caption": {"required_hashtags": ["#ad"]}})
        p = self.project(c["id"], drafts={"tiktok": "missing"})
        status, err = self.answer(p["id"], "caption.tiktok.required", "clear")
        self.assertEqual(status, 400)
        self.assertIn("automatic", err["error"])
        self.assertEqual(self.check(self.comp(p["id"]), "caption.tiktok.required")["status"], "fail")
        for decision in ["confirmed", "pass", "", None]:
            self.assertEqual(self.answer(p["id"], "quality.video", decision)[0], 400, decision)
        self.assertEqual(self.answer(p["id"], "no.such.check", "clear")[0], 404)

    def test_answers_go_stale_when_the_rule_changes(self):
        c = self.campaign("Stale", rules={"submission": {"prohibited_post_types": ["Story shares"]}})
        p = self.project(c["id"])
        status, r = self.answer(p["id"], "posting.types", "clear")
        self.assertEqual(self.check(r, "posting.types")["status"], "pass")
        self.req("PATCH", f"/api/campaigns/{c['id']}", {"rules": {"submission": {"prohibited_post_types": ["Story shares", "Duets"]}}})
        self.assertEqual(self.check(self.comp(p["id"]), "posting.types")["status"], "review")

    # ------------------------------------------------------- 12: campaign isolation
    def test_12_isolation_when_moving_and_in_evaluate(self):
        p = self.project(self.example, drafts={"tiktok": "no tag"})
        self.answer(p["id"], "quality.video", "clear") if self.check(self.comp(p["id"]), "quality.video") else None
        self.answer(p["id"], "posting.types", "clear")
        self.assertTrue(self.store.get_project(p["id"])["compliance_confirmations"])
        pod = self.campaign("Moved here")
        self.req("PATCH", f"/api/projects/{p['id']}", {"campaign_id": pod["id"]})
        r = self.comp(p["id"])
        self.assertEqual(r["campaign_id"], pod["id"])
        self.assertIsNone(self.check(r, "caption.tiktok.first_line"))
        self.assertIsNone(self.check(r, "posting.types"))
        self.assertEqual(self.store.get_project(p["id"])["compliance_confirmations"], {})
        with self.assertRaises(ValueError):                              # can't be fed another campaign's rules
            compliance.evaluate(self.store.get_project(p["id"]), self.campaigns.get(self.example), [], [])

    def test_source_checks_use_only_this_campaigns_sources(self):
        c = self.campaign("Sources", rules={"content": {"sources_only": True}})
        sid = self.req("POST", f"/api/campaigns/{c['id']}/sources", {"url": "https://www.youtube.com/@Approved"})[1]["sources"][0]["id"]
        p = self.project(c["id"], video=True)
        self.assertEqual(self.check(self.comp(p["id"]), "source.approved")["status"], "not_verified")
        self.req("PATCH", f"/api/projects/{p['id']}", {"campaign_source_id": "other"})
        self.assertEqual(self.check(self.comp(p["id"]), "source.approved")["status"], "fail")
        self.req("PATCH", f"/api/projects/{p['id']}", {"campaign_source_id": sid})
        self.assertEqual(self.check(self.comp(p["id"]), "source.approved")["status"], "pass")
        self.store.set_youtube_reference(p["id"], {"video_id": "AXjk2qZ8_7Y", "title": "x",
                                                    "channel_url": "https://www.youtube.com/@SomeoneElse"})
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "source.approved")["status"], "fail")
        self.assertIn("@SomeoneElse", self.check(r, "source.approved")["detail"])

    def test_logo_and_output_states(self):
        c = self.campaign("Logo rules", rules={"branding": {"logo_required": True, "prohibited_logos": ["Acme"]},
                                               "clip": {"min_seconds": 15, "max_seconds": 60, "aspect_ratio": "9:16"}})
        p = self.project(c["id"])
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "branding.logo")["status"], "fail")
        self.assertIn("none is uploaded", self.check(r, "branding.logo")["detail"])
        self.assertEqual(self.check(r, "output.clips")["status"], "not_verified")
        self.assertIn("haven't been rendered", self.check(r, "output.clips")["detail"])
        self.assertEqual(self.check(r, "branding.prohibited_logos")["method"], "manual")
        png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (16).to_bytes(4, "big") * 2 + b"\x08\x06\x00\x00\x00" + b"\x00" * 30
        self.campaigns.add_logo(c["id"], "logo.png", io.BytesIO(png), len(png))
        cur = self.campaigns.get(c["id"])
        self.req("PATCH", f"/api/campaigns/{c['id']}", {"logo_settings": {**cur["logo_settings"], "logo_id": None}})
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "branding.logo")["status"], "fail")
        self.assertIn("No logo is selected", self.check(r, "branding.logo")["detail"])
        self.req("PATCH", f"/api/campaigns/{c['id']}", {"logo_settings": {**cur["logo_settings"]}})
        r = self.comp(p["id"])
        self.assertEqual(self.check(r, "branding.logo")["status"], "pass")
        self.assertEqual(self.check(r, "branding.logo_rendered")["status"], "review")

    def test_negative_language_only_when_the_campaign_prohibits_it(self):
        c = self.campaign("Respect", rules={"content": {"prohibited_content": ["Negativity toward the host"]}})
        p = self.project(c["id"], drafts={"tiktok": "This host is trash honestly"})
        self.assertEqual(self.check(self.comp(p["id"]), "caption.tiktok.negativity")["status"], "review")
        free = self.campaign("No tone rule")
        q = self.project(free["id"], drafts={"tiktok": "This host is trash honestly"})
        self.assertIsNone(self.check(self.comp(q["id"]), "caption.tiktok.negativity"))

    # ------------------------------------------------------- 13 + 14 + 15
    def test_13_old_project_compatibility_and_get_is_read_only(self):
        pdir = self.tmp / "projects" / "aaaaaaaaaaaaaaaa"
        raw = json.loads((pdir / "project.json").read_text())
        raw["video"].pop("source", None)                                  # pre-0.2.0 upload: no permission record
        (pdir / "project.json").write_text(json.dumps(raw))
        before = sha(pdir / "project.json")
        r = self.comp("aaaaaaaaaaaaaaaa")
        self.assertEqual(self.check(r, "campaign.assigned")["status"], "fail")   # Unassigned
        self.assertEqual(self.check(r, "source.permission")["method"], "manual")
        self.assertEqual(r["review"]["state"], "not_reviewed")
        self.assertEqual(sha(pdir / "project.json"), before)               # GET wrote nothing
        self.assertFalse((pdir / "project.v1.bak.json").exists())

    def test_14_answers_and_reviews_change_only_the_compliance_fields(self):
        c = self.campaign("Preserve", rules={"submission": {"prohibited_post_types": ["Duets"]}})
        p = self.project(c["id"], video=True, drafts={"tiktok": "my caption"},
                         posts=[{"platform": "tiktok", "views": 100, "likes": 5}])
        self.req("PATCH", f"/api/projects/{p['id']}", {"brief_text": "my notes"})
        pdir = self.tmp / "projects" / p["id"]
        before = json.loads((pdir / "project.json").read_text())
        video_before = sha(pdir / "video.mp4")
        campaign_before = sha(self.tmp / "campaigns" / c["id"] / "campaign.json")
        self.answer(p["id"], "posting.types", "clear")
        self.answer(p["id"], "quality.audio", "problem", "hiss")
        self.req("DELETE", f"/api/projects/{p['id']}/compliance/confirm/quality.audio")
        self.req("POST", f"/api/projects/{p['id']}/compliance/review", {"decision": "hold"})
        after = json.loads((pdir / "project.json").read_text())
        ignore = {"compliance_confirmations", "compliance_review", "updated_at"}
        self.assertEqual({k: v for k, v in before.items() if k not in ignore},
                         {k: v for k, v in after.items() if k not in ignore})
        self.assertEqual(sha(pdir / "video.mp4"), video_before)
        self.assertEqual(sha(self.tmp / "campaigns" / c["id"] / "campaign.json"), campaign_before)
        self.assertEqual(list(after["compliance_confirmations"]), ["posting.types"])

    def test_15_no_automatic_approval_or_publishing(self):
        p = self.project(self.campaign("Quiet")["id"], video=True)
        pfile = self.tmp / "projects" / p["id"] / "project.json"
        before = sha(pfile)
        r = self.comp(p["id"])
        self.assertIs(r["auto_approval"], False)
        self.assertEqual(r["review"]["state"], "not_reviewed")
        self.assertEqual(sha(pfile), before)
        # evaluation needs no network at all
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")), \
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("network used")):
            compliance.evaluate(self.store.get_project(p["id"]), self.campaigns.get(p["campaign_id"]), [], [])
        source = (ROOT / "clipper" / "compliance.py").read_text()
        for forbidden in ["import socket", "urllib", "http.client", "requests", "open(", "write_", "subprocess"]:
            self.assertNotIn(forbidden, source)
        self.assertFalse(re.search(r"\b(publish|upload_to|post_to)\b", source))


class GuidelineMigrationTest(DataTestCase):
    def test_fresh_install_gets_all_guidelines_without_a_backup(self):
        report = startup(self.config, self.store, self.campaigns, self.guidelines)
        self.assertEqual([i["id"] for i in self.guidelines.list()], [g[0] for g in DEFAULT_GUIDELINES])
        self.assertEqual(report["guidelines_added"], [])
        self.assertFalse((self.tmp / "backups").exists() and any("guidelines" in b.name for b in (self.tmp / "backups").iterdir()))

    def test_existing_settings_get_a_backup_then_an_append_only_update(self):
        path = self.tmp / "settings" / "guidelines.json"
        items = [{"id": gid, "text": text, "enabled": True, "built_in": True}
                 for gid, text in DEFAULT_GUIDELINES if gid in ORIGINAL_DEFAULT_IDS]
        items[0]["text"] = "My own wording"                               # user edit
        items = [i for i in items if i["id"] != "no-low-effort"]          # user deleted one
        items.append({"id": "my-rule", "text": "Credit the creator", "enabled": False, "built_in": False})
        path.write_text(json.dumps({"schema_version": 1, "items": items}))  # 0.3.0-dev.4 file: no "offered"
        original = path.read_bytes()
        report = startup(self.config, self.store, self.campaigns, self.guidelines)
        self.assertEqual(report["guidelines_added"], ["t1-audience", "supplied-cutdowns"])
        saved = {i["id"]: i for i in self.guidelines.list()}
        self.assertEqual(saved["quality-over-quantity"]["text"], "My own wording")
        self.assertNotIn("no-low-effort", saved)                          # deleted stays deleted
        self.assertFalse(saved["my-rule"]["enabled"])
        self.assertTrue(saved["t1-audience"]["enabled"])
        backup = next(b for b in (self.tmp / "backups").iterdir() if "before-guidelines-update" in b.name)
        self.assertEqual((backup / "settings" / "guidelines.json").read_bytes(), original)
        # restart: nothing more is added; deleting a new one keeps it deleted
        self.assertEqual(startup(self.config, self.store, self.campaigns, self.guidelines)["guidelines_added"], [])
        self.guidelines.replace([i for i in self.guidelines.list() if i["id"] != "t1-audience"])
        self.assertEqual(startup(self.config, self.store, self.campaigns, self.guidelines)["guidelines_added"], [])
        self.assertNotIn("t1-audience", {i["id"] for i in self.guidelines.list()})


if __name__ == "__main__":
    unittest.main()
