"""Campaign API over HTTP (milestone 2). Offline: YouTube is simulated."""

import hashlib
import http.client
import json
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from clipper import remote
from clipper.campaigns import empty_rules
from clipper.config import Config
from clipper.remote import parse_source_link
from clipper.server import make_server
from clipper.storage import StoreError

from test_youtube_lookup import FakeYouTube

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200


class SourceLinkTest(unittest.TestCase):
    def test_channel_and_other_source_links(self):
        cases = {
            "https://www.youtube.com/@Some.Host/videos": ("youtube_channel", "https://www.youtube.com/@Some.Host", "@Some.Host"),
            "youtube.com/@host": ("youtube_channel", "https://www.youtube.com/@host", "@host"),
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv": ("youtube_channel", "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv", None),
            "https://youtube.com/c/OldName/featured": ("youtube_channel", "https://www.youtube.com/c/OldName", None),
            "https://youtu.be/AXjk2qZ8_7Y?si=x": ("youtube_video", "https://www.youtube.com/watch?v=AXjk2qZ8_7Y", None),
            "https://www.twitch.tv/someone": ("other", "https://www.twitch.tv/someone", None),
            "https://drive.google.com/file/d/1AbCdEfGhIjKl/view": ("drive", "https://drive.google.com/file/d/1AbCdEfGhIjKl/view", None),
            "https://www.dropbox.com/scl/fi/abc/v.mp4?rlkey=1&dl=0": ("dropbox", "https://www.dropbox.com/scl/fi/abc/v.mp4?rlkey=1&dl=0", None),
            "https://example.com/media": ("website", "https://example.com/media", None),
        }
        for url, (kind, canonical, handle) in cases.items():
            r = parse_source_link(url)
            self.assertEqual((r["type"], r["url"], r["handle"]), (kind, canonical, handle), url)
        for bad in ["", "hello", "ftp://x.com/a", "https://www.youtube.com/playlist?list=PL1"]:
            with self.assertRaises(StoreError, msg=bad):
                parse_source_link(bad)


class CampaignApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.yt = ThreadingHTTPServer(("127.0.0.1", 0), FakeYouTube)
        cls.yt.daemon_threads = True
        threading.Thread(target=cls.yt.serve_forever, daemon=True).start()
        cls.patch = mock.patch.object(
            remote, "OEMBED_URL", f"http://127.0.0.1:{cls.yt.server_address[1]}/oembed?format=json&url={{url}}")
        cls.patch.start()
        cls.tmp = Path(tempfile.mkdtemp(prefix="clipper-capi-"))
        cls.app = make_server(Config(data_dir=cls.tmp, host="127.0.0.1", port=0, disk_reserve_bytes=0,
                                     allow_private_urls=True, youtube_timeout=2,
                                     campaign_brief_max_bytes=64 * 1024))
        cls.port = cls.app.server_address[1]
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.app, cls.yt):
            s.shutdown()
            s.server_close()
        cls.patch.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, raw=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = dict(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hdrs)
        res = conn.getresponse()
        out = res.read()
        conn.close()
        try:
            parsed = json.loads(out) if out else None
        except ValueError:
            parsed = out
        return res.status, parsed, res

    def create(self, **fields):
        status, c, _ = self.req("POST", "/api/campaigns", {"name": "Test", **fields})
        self.assertEqual(status, 201, c)
        return c

    def campaign_file_hash(self, cid):
        return hashlib.sha256((self.tmp / "campaigns" / cid / "campaign.json").read_bytes()).hexdigest()

    # ------------------------------------------------------------------ basics

    def test_list_has_seeded_example_and_metadata(self):
        status, data, _ = self.req("GET", "/api/campaigns")
        self.assertEqual(status, 200)
        self.assertIn("podcast", data["categories"])
        self.assertIn("tiktok", data["platforms"])
        self.assertTrue(any(c["is_example"] for c in data["campaigns"]))

    def test_new_campaign_has_no_rules_even_with_the_example_present(self):
        c = self.create(category="podcast")
        self.assertEqual(c["rules"], empty_rules())
        self.assertEqual({g["mode"] for g in c["effective_guidelines"]}, {"recommended"})
        status, err, _ = self.req("PATCH", f"/api/campaigns/{c['id']}", {"rules": {"clip": {"lenght": 5}}})
        self.assertEqual(status, 400)
        self.assertEqual(err["field"], "rules.clip.lenght")
        status, err, _ = self.req("PATCH", f"/api/campaigns/{c['id']}", {"id": "x"})
        self.assertEqual(status, 400)

    def test_edit_guidelines_and_rules(self):
        c = self.create()
        status, c, _ = self.req("PATCH", f"/api/campaigns/{c['id']}", {
            "guidelines": {"no-stealing": "required"},
            "rules": {"caption": {"required_hashtags": ["#ad"]}}})
        self.assertEqual(status, 200)
        eff = {g["id"]: g["mode"] for g in c["effective_guidelines"]}
        self.assertEqual(eff["no-stealing"], "required")
        self.assertEqual(c["rules"]["caption"]["required_hashtags"], ["#ad"])

    # ----------------------------------------------------------------- sources

    def test_sources(self):
        c = self.create()
        cid = c["id"]
        status, c, _ = self.req("POST", f"/api/campaigns/{cid}/sources", {"url": "youtube.com/@Host/videos"})
        self.assertEqual(status, 201, c)
        self.assertEqual((c["sources"][0]["type"], c["sources"][0]["handle"]), ("youtube_channel", "@Host"))
        status, err, _ = self.req("POST", f"/api/campaigns/{cid}/sources", {"url": "https://www.youtube.com/@Host"})
        self.assertEqual(status, 409)
        status, c, _ = self.req("POST", f"/api/campaigns/{cid}/sources",
                                {"url": "https://youtu.be/AXjk2qZ8_7Y?si=abc"})
        video = c["sources"][1]
        self.assertEqual((video["type"], video["title"], video["handle"]),
                         ("youtube_video", "POOR To RICH In GTA 6..", "@FoltynGaming3"))
        self.assertEqual(video["check"]["status"], "ok")
        status, err, _ = self.req("POST", f"/api/campaigns/{cid}/sources", {"url": "not a link"})
        self.assertEqual(status, 400)
        status, c, _ = self.req("DELETE", f"/api/campaigns/{cid}/sources/{video['id']}")
        self.assertEqual(len(c["sources"]), 1)
        self.assertEqual(self.req("DELETE", f"/api/campaigns/{cid}/sources/0000000000000000")[0], 404)

    # -------------------------------------------------------------- brief file

    def put_brief(self, cid, filename, data):
        return self.req("PUT", f"/api/campaigns/{cid}/brief-file?filename={filename}", raw=data,
                        headers={"Content-Type": "application/octet-stream"})

    def test_brief_file_upload_serving_and_checks(self):
        cid = self.create()["id"]
        status, c, _ = self.put_brief(cid, "rules.txt", "Use #ad in every caption.".encode())
        self.assertEqual(status, 200, c)
        self.assertEqual(c["brief"]["file"]["original_name"], "rules.txt")
        status, body, res = self.req("GET", f"/api/campaigns/{cid}/brief-file")
        self.assertEqual(body, b"Use #ad in every caption.")
        self.assertIn("default-src 'none'", res.getheader("Content-Security-Policy"))
        self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
        status, c, _ = self.put_brief(cid, "brief.pdf", b"%PDF-1.4\n%%EOF")
        status, body, res = self.req("GET", f"/api/campaigns/{cid}/brief-file")
        self.assertEqual(res.getheader("Content-Type"), "application/pdf")
        self.assertIsNone(res.getheader("Content-Security-Policy"))  # would stop browsers showing PDFs
        self.assertEqual(sorted(p.name for p in (self.tmp / "campaigns" / cid).iterdir()),
                         ["brief.pdf", "campaign.json"])  # old file replaced, no temp files left
        for name, data, code in [("fake.pdf", b"just text", 422), ("virus.exe", b"MZ..", 415),
                                 ("logo.svg", b"<svg onload=alert(1)>", 415), ("empty.txt", b"", 400),
                                 ("big.txt", b"x" * (65 * 1024), 413)]:
            status, err, _ = self.put_brief(cid, name, data)
            self.assertEqual(status, code, (name, err))
        status, c, _ = self.put_brief(cid, "..%2F..%2Fevil.png", PNG)
        self.assertEqual(status, 200, c)
        self.assertEqual(c["brief"]["file"]["stored_name"], "brief.png")
        self.assertFalse((self.tmp / "evil.png").exists())
        status, c, _ = self.req("DELETE", f"/api/campaigns/{cid}/brief-file")
        self.assertIsNone(c["brief"]["file"])

    # ------------------------------------------------------------- suggestions

    def test_suggestions_change_nothing_until_accepted(self):
        cid = self.create()["id"]
        self.req("PATCH", f"/api/campaigns/{cid}", {"brief": {"text":
            "TikTok first line: @brand\nClips 10-30 seconds.\nNo external logos such as Acme."}})
        before = self.campaign_file_hash(cid)
        status, res, _ = self.req("POST", f"/api/campaigns/{cid}/brief/suggestions", {})
        self.assertEqual(status, 200)
        self.assertEqual(self.campaign_file_hash(cid), before)  # nothing applied
        s = next(x for x in res["suggestions"] if x["field"] == "first_line.tiktok")
        status, c, _ = self.req("POST", f"/api/campaigns/{cid}/rules/apply",
                                {k: s[k] for k in ("section", "field", "op", "value")})
        self.assertEqual(c["rules"]["caption"]["first_line"]["tiktok"], "@brand")
        self.assertEqual(c["rules"]["branding"]["prohibited_logos"], [])  # only the accepted one
        status, res, _ = self.req("POST", f"/api/campaigns/{cid}/brief/suggestions", {})
        self.assertTrue(next(x for x in res["suggestions"] if x["field"] == "first_line.tiktok")["already"])
        status, c, _ = self.req("POST", f"/api/campaigns/{cid}/rules/apply",
                                {"section": "unclear", "field": "", "op": "add", "value": "Which length?"})
        self.assertEqual(c["open_unclear"], 1)
        for bad in [{"section": "clip", "field": "nope", "op": "set", "value": 1},
                    {"section": "clip", "field": "min_seconds", "op": "delete", "value": 1},
                    {"section": "clip", "field": "min_seconds", "op": "set", "value": "abc"},
                    {"section": "secret", "field": "x", "op": "set", "value": 1}]:
            self.assertEqual(self.req("POST", f"/api/campaigns/{cid}/rules/apply", bad)[0], 400, bad)

    def test_suggestions_read_text_files_but_explain_pdfs(self):
        cid = self.create()["id"]
        self.put_brief(cid, "brief.txt", b"Use #sponsored.")
        status, res, _ = self.req("POST", f"/api/campaigns/{cid}/brief/suggestions", {})
        self.assertIn("#sponsored", [s["value"] for s in res["suggestions"]])
        self.assertIsNone(res["note"])
        self.put_brief(cid, "brief.pdf", b"%PDF-1.4\n")
        status, res, _ = self.req("POST", f"/api/campaigns/{cid}/brief/suggestions", {})
        self.assertIn("can't be read yet", res["note"])

    # ---------------------------------------------------- guidelines / trash

    def test_global_guidelines_api(self):
        status, data, _ = self.req("GET", "/api/guidelines")
        items = data["items"]
        items[0]["enabled"] = False
        status, data, _ = self.req("PUT", "/api/guidelines", {"items": items})
        self.assertEqual(status, 200)
        self.assertFalse(data["items"][0]["enabled"])
        c = self.create()
        eff = {g["id"]: g["mode"] for g in c["effective_guidelines"]}
        self.assertEqual(eff[items[0]["id"]], "off")
        items[0]["enabled"] = True
        self.req("PUT", "/api/guidelines", {"items": items})
        self.assertEqual(self.req("PUT", "/api/guidelines", {"items": "x"})[0], 400)

    def test_delete_restore_duplicate_example(self):
        c = self.create(name="Temporary")
        status, r, _ = self.req("DELETE", f"/api/campaigns/{c['id']}")
        self.assertTrue(r["deleted"])
        self.assertEqual(self.req("GET", f"/api/campaigns/{c['id']}")[0], 404)
        status, trash, _ = self.req("GET", "/api/campaigns-trash")
        self.assertIn(c["id"], [t["id"] for t in trash["campaigns"]])
        self.assertEqual(trash["days"], 30)
        status, restored, _ = self.req("POST", f"/api/campaigns-trash/{c['id']}/restore")
        self.assertEqual((status, restored["name"]), (200, "Temporary"))
        status, copy, _ = self.req("POST", f"/api/campaigns/{c['id']}/duplicate", {})
        self.assertEqual((status, copy["name"]), (201, "Copy of Temporary"))
        status, ex, _ = self.req("POST", "/api/campaigns/example")
        self.assertEqual((status, ex["is_example"]), (201, True))

    def test_project_brief_file_still_served_with_safe_headers(self):
        status, p, _ = self.req("POST", "/api/projects", {"name": "p"})
        status, st, _ = self.req("POST", f"/api/projects/{p['id']}/uploads",
                                 {"kind": "brief", "filename": "n.png", "size": len(PNG)})
        self.req("PUT", f"/api/uploads/{st['upload_id']}?offset=0", raw=PNG)
        status, body, res = self.req("GET", f"/api/projects/{p['id']}/brief-file")
        self.assertEqual((status, body), (200, PNG))
        self.assertIn("default-src 'none'", res.getheader("Content-Security-Policy"))


if __name__ == "__main__":
    unittest.main()
