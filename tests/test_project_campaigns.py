"""Projects linked to campaigns (milestone 4): assignment, isolation, drafts, post stats."""

import hashlib
import http.client
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from clipper.config import Config
from clipper.server import make_server

from helpers import fake_video, write_v1_project


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ProjectCampaignTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="clipper-pc-"))
        write_v1_project(cls.tmp, pid="aaaaaaaaaaaaaaaa")  # an old (v0.2) project with video + notes
        cls.app = make_server(Config(data_dir=cls.tmp, host="127.0.0.1", port=0, disk_reserve_bytes=0))
        cls.port = cls.app.server_address[1]
        cls.store = cls.app.RequestHandlerClass.store
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        status, data = cls.req(cls, "GET", "/api/campaigns")
        cls.example = next(c for c in data["campaigns"] if c["is_example"])["id"]

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                     headers={"Content-Type": "application/json"} if body is not None else {})
        res = conn.getresponse()
        out = res.read()
        conn.close()
        return res.status, (json.loads(out) if out else None)

    def campaign(self, name="Podcast", **extra):
        status, c = self.req("POST", "/api/campaigns", {"name": name, "category": "podcast", **extra})
        self.assertEqual(status, 201, c)
        return c

    def project(self, campaign_id=None, video=False, **extra):
        status, p = self.req("POST", "/api/projects", {"name": "P", "campaign_id": campaign_id, **extra})
        self.assertEqual(status, 201, p)
        if video:
            pdir = self.tmp / "projects" / p["id"]
            (pdir / "video.mp4").write_bytes(fake_video())
            raw = json.loads((pdir / "project.json").read_text())
            raw["video"] = {"original_name": "v.mp4", "stored_name": "video.mp4", "size": 1, "uploaded_at": 1.0}
            (pdir / "project.json").write_text(json.dumps(raw))
        return p

    # ------------------------------------------------------------ assignment

    def test_create_in_a_campaign_and_unassigned(self):
        c = self.campaign()
        p = self.project(c["id"])
        self.assertEqual((p["campaign_id"], p["campaign"]["id"]), (c["id"], c["id"]))
        p = self.project(None)
        self.assertIsNone(p["campaign_id"])
        self.assertIsNone(p["campaign"])
        before = len(self.store.list_projects())
        for bad in ["0000000000000000", "../x", 5]:
            status, err = self.req("POST", "/api/projects", {"name": "X", "campaign_id": bad})
            self.assertEqual(status, 400, bad)
        self.assertEqual(len(self.store.list_projects()), before)  # nothing half-created

    def test_list_filters_and_names(self):
        a, b = self.campaign("A list"), self.campaign("B list")
        pa, pb, pu = self.project(a["id"]), self.project(b["id"]), self.project(None)
        status, data = self.req("GET", f"/api/projects?campaign={a['id']}")
        self.assertEqual([p["id"] for p in data["projects"]], [pa["id"]])
        self.assertEqual(data["projects"][0]["campaign_name"], "A list")
        status, data = self.req("GET", "/api/projects?campaign=unassigned")
        ids = [p["id"] for p in data["projects"]]
        self.assertIn(pu["id"], ids)
        self.assertNotIn(pb["id"], ids)
        self.assertIn("B list", [c["name"] for c in data["campaigns"]])

    def test_moving_clears_campaign_specific_choices_but_keeps_work(self):
        a = self.campaign("Move A")
        b = self.campaign("Move B")
        sa = self.req("POST", f"/api/campaigns/{a['id']}/sources", {"url": "https://www.youtube.com/@Ahost"})[1]["sources"][0]["id"]
        p = self.project(a["id"], video=True, brief_text="my notes")
        video = self.tmp / "projects" / p["id"] / "video.mp4"
        before = sha(video)
        status, p = self.req("PATCH", f"/api/projects/{p['id']}", {
            "campaign_source_id": sa, "caption_drafts": {"tiktok": "my caption", "instagram": "", "youtube": ""}})
        self.assertEqual(p["campaign_source_id"], sa)
        pfile = self.tmp / "projects" / p["id"] / "project.json"
        raw = json.loads(pfile.read_text())
        raw["compliance_confirmations"] = {"audience-tier": {"decision": "confirmed"}}
        pfile.write_text(json.dumps(raw))
        status, moved = self.req("PATCH", f"/api/projects/{p['id']}", {"campaign_id": b["id"]})
        self.assertEqual(status, 200, moved)
        self.assertEqual((moved["campaign_id"], moved["campaign"]["id"]), (b["id"], b["id"]))
        self.assertEqual((moved["campaign_source_id"], moved["compliance_confirmations"]), (None, {}))
        self.assertEqual((moved["caption_drafts"]["tiktok"], moved["brief_text"]), ("my caption", "my notes"))
        self.assertEqual(sha(video), before)
        status, err = self.req("PATCH", f"/api/projects/{p['id']}", {"campaign_id": "0000000000000000"})
        self.assertEqual(status, 400)
        status, un = self.req("PATCH", f"/api/projects/{p['id']}", {"campaign_id": None})
        self.assertIsNone(un["campaign"])

    def test_sources_never_cross_campaigns(self):
        a = self.campaign("Src A")
        b = self.campaign("Src B")
        sa = self.req("POST", f"/api/campaigns/{a['id']}/sources", {"url": "https://www.youtube.com/@OnlyA"})[1]["sources"][0]["id"]
        pb = self.project(b["id"])
        status, err = self.req("PATCH", f"/api/projects/{pb['id']}", {"campaign_source_id": sa})
        self.assertEqual(status, 400)
        self.assertIn("isn't one of this campaign's sources", err["error"])
        for ok in ["other", None]:
            self.assertEqual(self.req("PATCH", f"/api/projects/{pb['id']}", {"campaign_source_id": ok})[0], 200)
        pu = self.project(None)
        self.assertEqual(self.req("PATCH", f"/api/projects/{pu['id']}", {"campaign_source_id": sa})[0], 400)
        self.assertEqual(self.req("PATCH", f"/api/projects/{pb['id']}", {"campaign_source_id": "../etc"})[0], 400)

    def test_project_only_sees_its_own_campaign(self):
        b = self.campaign("Isolated", rules={"caption": {"required_hashtags": ["#mine"]}})
        p = self.project(b["id"])
        rules = p["campaign"]["rules"]
        self.assertEqual(rules["caption"]["required_hashtags"], ["#mine"])
        self.assertEqual(rules["caption"]["first_line"], {"tiktok": "", "instagram": "", "youtube": "", "any": ""})
        self.assertEqual(rules["branding"]["prohibited_logos"], [])
        self.assertIsNone(rules["performance"]["min_engagement_rate_pct"])

    def test_youtube_reference_matched_to_campaign_sources_by_handle(self):
        ref = {"url": "https://youtu.be/AXjk2qZ8_7Y", "video_id": "AXjk2qZ8_7Y", "status": "ok",
               "channel": "FoltynGaming3", "channel_url": "https://www.youtube.com/@FoltynGaming3"}
        pe = self.project(self.example)
        self.store.set_youtube_reference(pe["id"], ref)
        status, p = self.req("GET", f"/api/projects/{pe['id']}")
        source = next(s for s in p["campaign"]["sources"] if s["handle"] == "@FoltynGaming3")
        self.assertEqual(p["source_match"], {"handle": "@FoltynGaming3", "source_id": source["id"]})
        other = self.project(self.campaign("Other")["id"])
        self.store.set_youtube_reference(other["id"], ref)
        status, p = self.req("GET", f"/api/projects/{other['id']}")
        self.assertEqual(p["source_match"], {"handle": "@FoltynGaming3", "source_id": None})

    # ------------------------------------------------------- drafts and stats

    def test_caption_drafts(self):
        p = self.project(None)
        status, p2 = self.req("PATCH", f"/api/projects/{p['id']}", {"caption_drafts": {
            "tiktok": "@a\nnice clip #ad", "instagram": "", "youtube": "title"}})
        self.assertEqual((status, p2["caption_drafts"]["tiktok"]), (200, "@a\nnice clip #ad"))
        for bad in [{"twitter": "x"}, {"tiktok": 5}, {"tiktok": "x" * 5001}, "text"]:
            self.assertEqual(self.req("PATCH", f"/api/projects/{p['id']}", {"caption_drafts": bad})[0], 400, bad)

    def test_post_stats(self):
        p = self.project(None)
        good = [{"platform": "tiktok", "post_url": "https://www.tiktok.com/@me/video/1", "posted_at": "2026-12-01",
                 "views": 10000, "likes": 500, "comments": 20, "shares": 5, "saves": 10, "audience_tier_confirmed": True},
                {"platform": "instagram", "views": None, "likes": "", "audience_tier_confirmed": False}]
        status, p2 = self.req("PATCH", f"/api/projects/{p['id']}", {"performance": good})
        self.assertEqual(status, 200, p2)
        self.assertEqual(p2["performance"][0]["views"], 10000)
        self.assertRegex(p2["performance"][0]["id"], r"^[a-f0-9]{16}$")
        self.assertIsNone(p2["performance"][1]["likes"])
        base = {"platform": "tiktok"}
        for bad in [{**base, "platform": "myspace"}, {**base, "views": -1}, {**base, "views": 1.5},
                    {**base, "views": True}, {**base, "post_url": "javascript:alert(1)"},
                    {**base, "posted_at": "01/12/2026"}, {**base, "password": "x"},
                    {**base, "audience_tier_confirmed": "yes"}]:
            self.assertEqual(self.req("PATCH", f"/api/projects/{p['id']}", {"performance": [bad]})[0], 400, bad)
        self.assertEqual(self.req("PATCH", f"/api/projects/{p['id']}", {"performance": [base] * 101})[0], 400)

    def test_source_video_size_is_recorded(self):
        p = self.project(None)
        self.assertEqual(self.req("PATCH", f"/api/projects/{p['id']}", {"video_width": 1080, "video_height": 1920})[0], 400)
        pv = self.project(None, video=True)
        status, p2 = self.req("PATCH", f"/api/projects/{pv['id']}", {"video_width": 1920, "video_height": 1080})
        self.assertEqual((p2["video"]["width"], p2["video"]["height"], p2["video"]["original_name"]), (1920, 1080, "v.mp4"))
        for bad in [{"video_width": 1080}, {"video_width": 0, "video_height": 5}, {"video_width": "1080", "video_height": 1920}]:
            self.assertEqual(self.req("PATCH", f"/api/projects/{pv['id']}", bad)[0], 400, bad)

    # ------------------------------------------------------- data safety

    def test_old_project_joins_a_campaign_without_losing_anything(self):
        pdir = self.tmp / "projects" / "aaaaaaaaaaaaaaaa"
        original = (pdir / "project.json").read_bytes()
        video_before = sha(pdir / "video.mp4")
        status, p = self.req("GET", "/api/projects/aaaaaaaaaaaaaaaa")
        self.assertIsNone(p["campaign_id"])
        status, p = self.req("PATCH", "/api/projects/aaaaaaaaaaaaaaaa", {"campaign_id": self.example})
        self.assertEqual(p["campaign"]["id"], self.example)
        self.assertEqual((p["brief_text"], p["video"]["original_name"], p["youtube_reference"]["video_id"]),
                         ("Use #ad. Tag @someone.", "stream.mp4", "AXjk2qZ8_7Y"))
        self.assertEqual((pdir / "project.v1.bak.json").read_bytes(), original)
        self.assertEqual(sha(pdir / "video.mp4"), video_before)

    def test_deleting_and_restoring_a_campaign_keeps_its_projects(self):
        c = self.campaign("Temporary")
        p = self.project(c["id"], video=True)
        video = self.tmp / "projects" / p["id"] / "video.mp4"
        before = sha(video)
        self.req("DELETE", f"/api/campaigns/{c['id']}")
        status, p2 = self.req("GET", f"/api/projects/{p['id']}")
        self.assertEqual((p2["campaign_id"], p2["campaign"], p2["former_campaign_name"]), (None, None, "Temporary"))
        self.req("POST", f"/api/campaigns-trash/{c['id']}/restore")
        status, p3 = self.req("GET", f"/api/projects/{p['id']}")
        self.assertEqual(p3["campaign"]["id"], c["id"])
        self.assertEqual(sha(video), before)


if __name__ == "__main__":
    unittest.main()
