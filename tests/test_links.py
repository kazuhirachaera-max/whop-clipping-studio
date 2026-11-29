"""Tests for pasted links: recognising them, safety checks, YouTube identify-only,
and server-side imports from direct / Dropbox / Google Drive links.

A local fake "internet" server stands in for the remote websites, so these tests
run offline and never contact YouTube, Google or Dropbox.
"""

import http.client
import json
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from clipper import remote
from clipper.config import Config
from clipper.remote import Fetcher, LinkError, ip_is_public, parse_link
from clipper.server import make_server

MB = 1024 * 1024


def fake_mp4(size: int, brand=b"isom") -> bytes:
    head = b"\x00\x00\x00\x20ftyp" + brand + b"\x00\x00\x02\x00isomiso2avc1mp41"
    return head + bytes((i * 13) % 251 for i in range(size - len(head)))


VIDEO = fake_mp4(3 * MB + 777)
MOV = fake_mp4(MB, brand=b"qt  ")
FLAKY_STATE = {"broken_once": False}
SEEN_HEADERS = []


class FakeInternet(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass  # the checker hangs up after reading the first 64 KB: expected

    def log_message(self, *a):
        pass

    def _send(self, status, body=b"", ctype="text/plain", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _file(self, data, ctype="video/mp4", ranges=True, headers=None):
        rng = self.headers.get("Range") if ranges else None
        hdrs = dict(headers or {})
        if ranges:
            hdrs["Accept-Ranges"] = "bytes"
        if rng:
            start, _, end = rng.replace("bytes=", "").partition("-")
            start = int(start)
            end = min(int(end) if end else len(data) - 1, len(data) - 1)
            hdrs["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            return self._send(206, data[start:end + 1], ctype, hdrs)
        self._send(200, data, ctype, hdrs)

    def do_GET(self):
        SEEN_HEADERS.append(dict(self.headers))
        url = urlsplit(self.path)
        q = parse_qs(url.query)
        p = url.path
        if p == "/video.mp4":
            return self._file(VIDEO)
        if p == "/download":  # no extension, name only in Content-Disposition
            return self._file(MOV, "application/octet-stream",
                              headers={"Content-Disposition": "attachment; filename=\"Stream VOD.mov\""})
        if p == "/noranges.mp4":
            return self._file(VIDEO, ranges=False)
        if p == "/flaky.mp4":
            if not self.headers.get("Range") and not FLAKY_STATE["broken_once"]:
                FLAKY_STATE["broken_once"] = True
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(VIDEO)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(VIDEO[:MB])
                self.wfile.flush()
                self.connection.shutdown(2)  # drop the connection half-way
                self.close_connection = True
                return
            return self._file(VIDEO)
        if p == "/slow.mp4":
            data = fake_mp4(20 * MB)
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                for i in range(0, len(data), 64 * 1024):
                    self.wfile.write(data[i:i + 64 * 1024])
                    time.sleep(0.02)
            except OSError:
                pass
            return
        if p == "/page":
            return self._send(200, b"<!doctype html><html><body>Watch here</body></html>", "text/html")
        if p == "/disguised.mp4":
            return self._send(200, b"<html><body>Sign in</body></html>", "video/mp4")
        if p == "/notvideo.mp4":
            return self._file(b"PK\x03\x04" + b"0" * 5000, "video/mp4")
        if p == "/clip.webm":
            return self._file(b"\x1aE\xdf\xa3" + b"0" * 500, "video/webm")
        if p == "/secret.mp4":
            return self._send(403, b"Forbidden")
        if p == "/gone.mp4":
            return self._send(404, b"Not found")
        if p == "/redirect":
            return self._send(302, b"", headers={"Location": "/video.mp4"})
        if p == "/loop":
            return self._send(302, b"", headers={"Location": "/loop"})
        if p == "/to-other-loopback":
            port = self.server.server_address[1]
            return self._send(302, b"", headers={"Location": f"http://127.0.0.2:{port}/video.mp4"})
        # ---- Google Drive imitation
        if p == "/drive/uc":
            fid = q.get("id", [""])[0]
            if fid == "BIGFILEid123":
                html = (b'<!DOCTYPE html><html><head><title>Google Drive - Virus scan warning</title></head>'
                        b'<body><p>Google Drive can\'t scan this file for viruses.</p>'
                        b'<span class="uc-name-size"><a href="/x">Big Stream.mp4</a> (2.1G)</span>'
                        b'<form id="download-form" action="/drive/download" method="get">'
                        b'<input type="submit" value="Download anyway">'
                        b'<input type="hidden" name="id" value="BIGFILEid123">'
                        b'<input type="hidden" name="export" value="download">'
                        b'<input type="hidden" name="confirm" value="t">'
                        b'<input type="hidden" name="uuid" value="abc-123"></form></body></html>')
                return self._send(200, html, "text/html; charset=utf-8")
            if fid == "SMALLid12345":
                return self._send(303, b"", headers={"Location": "/drive/download?id=SMALLid12345&export=download"})
            if fid == "PRIVATEid123":
                return self._send(302, b"", headers={"Location": f"http://localhost:{self.server.server_address[1]}/login"})
            if fid == "QUOTAid12345":
                return self._send(200, b"<html><body>Sorry, too many users have viewed or downloaded this file recently.</body></html>", "text/html")
            return self._send(404, b"no")
        if p == "/drive/download":
            if q.get("id") == ["BIGFILEid123"] and q.get("confirm") == ["t"] and q.get("uuid") == ["abc-123"]:
                return self._file(VIDEO, "video/mp4",
                                  headers={"Content-Disposition": "attachment; filename=\"Big Stream.mp4\""})
            if q.get("id") == ["SMALLid12345"]:
                return self._file(VIDEO, "video/mp4",
                                  headers={"Content-Disposition": "attachment; filename=\"small.mp4\""})
            return self._send(403, b"no")
        if p == "/login":
            return self._send(200, b"<html><body>Sign in - Google Accounts</body></html>", "text/html")
        # ---- YouTube oEmbed imitation
        if p == "/oembed":
            target = q.get("url", [""])[0]
            if "PRIVATEvid1" in target:
                return self._send(401, b"Unauthorized")
            if "MISSINGvid1" in target:
                return self._send(404, b"Not Found")
            body = json.dumps({
                "title": "Huge GTA 6 heist <live>", "author_name": "Some Channel",
                "author_url": "https://www.youtube.com/@somechannel",
                "thumbnail_url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            }).encode()
            return self._send(200, body, "application/json")
        self._send(404, b"unknown")


class LinkParsingTest(unittest.TestCase):
    def test_youtube_variants(self):
        vid = "dQw4w9WgXcQ"
        for url in [
            f"https://www.youtube.com/watch?v={vid}",
            f"https://youtube.com/watch?v={vid}&t=42s",
            f"https://m.youtube.com/watch?app=desktop&v={vid}",
            f"https://youtu.be/{vid}?si=abc",
            f"youtu.be/{vid}",
            f"https://www.youtube.com/shorts/{vid}",
            f"https://www.youtube.com/live/{vid}?feature=share",
            f"https://music.youtube.com/watch?v={vid}",
            f"https://gaming.youtube.com/watch?v={vid}",
            f"https://www.youtube-nocookie.com/embed/{vid}",
            f"https://www.youtube.com/watch?v={vid}#comments",
        ]:
            info = parse_link(url)
            self.assertEqual(info["kind"], "youtube", url)
            self.assertEqual(info["video_id"], vid, url)
            self.assertEqual(info["canonical_url"], f"https://www.youtube.com/watch?v={vid}")
        self.assertTrue(parse_link(f"https://youtube.com/live/{vid}")["is_live"])
        self.assertTrue(parse_link(f"https://youtube.com/shorts/{vid}")["is_short"])

    def test_youtube_bad_links(self):
        for url, words in [
            ("https://www.youtube.com/playlist?list=PL123", "playlist"),
            ("https://www.youtube.com/@somechannel", "channel"),
            ("https://www.youtube.com/watch?v=short", "valid video ID"),
            ("https://www.youtube.com/", "single YouTube video"),
        ]:
            with self.assertRaises(LinkError) as cm:
                parse_link(url)
            self.assertIn(words, cm.exception.message, url)

    def test_drive_and_dropbox(self):
        d = parse_link("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?usp=sharing")
        self.assertEqual((d["kind"], d["file_id"]), ("google_drive", "1AbCdEfGhIjKlMnOp"))
        d = parse_link("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOp")
        self.assertEqual(d["file_id"], "1AbCdEfGhIjKlMnOp")
        with self.assertRaises(LinkError) as cm:
            parse_link("https://drive.google.com/drive/folders/1AbCdEfGhIjKl")
        self.assertIn("folder", cm.exception.message)
        with self.assertRaises(LinkError):
            parse_link("https://docs.google.com/document/d/abcdefghijkl/edit")
        b = parse_link("https://www.dropbox.com/scl/fi/abc123/stream.mp4?rlkey=xyz&dl=0")
        self.assertEqual(b["kind"], "dropbox")
        self.assertIn("dl=1", b["fetch_url"])
        self.assertIn("rlkey=xyz", b["fetch_url"])
        self.assertNotIn("dl=0", b["fetch_url"])
        with self.assertRaises(LinkError):
            parse_link("https://www.dropbox.com/scl/fo/abc123/folder?rlkey=x")

    def test_other_platforms_and_garbage(self):
        for url, words in [
            ("https://www.twitch.tv/videos/123", "Twitch"),
            ("https://vimeo.com/12345", "Vimeo"),
            ("https://www.tiktok.com/@a/video/1", "TikTok"),
            ("", "Paste a link"),
            ("hello there", "single link"),
            ("not a link", "single link"),
            ("justtext", "web link"),
            ("ftp://example.com/a.mp4", "https://"),
            ("javascript:alert(1)", "web link"),
            ("https://user:pw@example.com/a.mp4", "password"),
            ("https://example.com:99999/a.mp4", "port"),
            ("https://" + "a" * 3000 + ".com", "too long"),
        ]:
            with self.assertRaises(LinkError, msg=url) as cm:
                parse_link(url)
            self.assertIn(words, cm.exception.message, url)
        d = parse_link("example.com/videos/clip.mp4")
        self.assertEqual((d["kind"], d["url"]), ("direct", "https://example.com/videos/clip.mp4"))

    def test_private_addresses(self):
        for ip in ["127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1", "169.254.169.254",
                   "100.64.0.1", "0.0.0.0", "::1", "fe80::1", "fd00::1", "::ffff:127.0.0.1",
                   "224.0.0.1", "not-an-ip"]:
            self.assertFalse(ip_is_public(ip), ip)
        for ip in ["8.8.8.8", "142.250.180.14", "2001:4860:4860::8888"]:
            self.assertTrue(ip_is_public(ip), ip)


class LinkServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = ThreadingHTTPServer(("127.0.0.1", 0), FakeInternet)
        cls.net.daemon_threads = True
        cls.net_port = cls.net.server_address[1]
        threading.Thread(target=cls.net.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.net_port}"

        cls.patches = [
            mock.patch.object(remote, "DRIVE_DOWNLOAD_URL", cls.base + "/drive/uc?id={id}"),
            mock.patch.object(remote, "DRIVE_CONFIRM_HOSTS", {"127.0.0.1"}),
            mock.patch.object(remote, "DRIVE_LOGIN_HOSTS", {"localhost"}),
            mock.patch.object(remote, "OEMBED_URL", cls.base + "/oembed?url={url}"),
        ]
        for p in cls.patches:
            p.start()

        cls.tmp = tempfile.mkdtemp(prefix="clipper-links-")
        cls.config = Config(data_dir=Path(cls.tmp), host="127.0.0.1", port=0,
                            max_video_bytes=50 * MB, disk_reserve_bytes=0,
                            allow_private_urls=True, net_timeout=5)
        cls.app = make_server(cls.config)
        cls.port = cls.app.server_address[1]
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for srv in (cls.app, cls.net):
            srv.shutdown()
            srv.server_close()
        for p in cls.patches:
            p.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = {}
        if body is not None:
            body = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=hdrs)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, (json.loads(data) if data else None)

    def project(self):
        status, p = self.req("POST", "/api/projects", {"name": "Links", "content_type": "gaming"})
        self.assertEqual(status, 201)
        return p["id"]

    def check(self, pid, url):
        return self.req("POST", f"/api/projects/{pid}/check-link", {"url": url})

    def run_import(self, pid, url, timeout=20, **extra):
        status, job = self.req("POST", f"/api/projects/{pid}/imports",
                               {"url": url, "permission_confirmed": True, **extra})
        self.assertEqual(status, 201, job)
        return self.wait(job["id"], timeout)

    def wait(self, iid, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, job = self.req("GET", f"/api/imports/{iid}")
            if job["status"] not in ("checking", "downloading"):
                return job
            time.sleep(0.05)
        self.fail("import did not finish")

    # ---------------------------------------------------------------- checks

    def test_check_direct_file(self):
        pid = self.project()
        status, res = self.check(pid, self.base + "/video.mp4")
        self.assertEqual(status, 200, res)
        f = res["file"]
        self.assertEqual((f["filename"], f["ext"], f["size"], f["resumable"]),
                         ("video.mp4", ".mp4", len(VIDEO), True))
        self.assertFalse(any(k.startswith("_") for k in f))
        # name from Content-Disposition, MOV detected
        status, res = self.check(pid, self.base + "/download")
        self.assertEqual((res["file"]["filename"], res["file"]["ext"]), ("Stream VOD.mov", ".mov"))
        # redirects are followed
        status, res = self.check(pid, self.base + "/redirect")
        self.assertEqual(res["file"]["size"], len(VIDEO))

    def test_check_errors_are_clear(self):
        pid = self.project()
        cases = [
            ("/page", 422, "web page"),
            ("/disguised.mp4", 422, "web page"),
            ("/notvideo.mp4", 415, "MP4 or MOV"),
            ("/clip.webm", 415, "Only MP4 and MOV"),
            ("/secret.mp4", 403, "login or permission"),
            ("/gone.mp4", 404, "Nothing was found"),
            ("/loop", 502, "too many times"),
        ]
        for path, code, words in cases:
            status, res = self.check(pid, self.base + path)
            self.assertEqual(status, code, (path, res))
            self.assertIn(words, res["error"], path)
        status, res = self.check(pid, "http://127.0.0.1:1/nothing.mp4")
        self.assertEqual(status, 502)
        self.assertIn("Couldn't connect", res["error"])

    def test_no_cookies_or_credentials_sent(self):
        pid = self.project()
        SEEN_HEADERS.clear()
        self.check(pid, self.base + "/video.mp4")
        sent = SEEN_HEADERS[-1]
        self.assertNotIn("Cookie", sent)
        self.assertNotIn("Authorization", sent)
        self.assertIn("WhopClippingStudio", sent["User-Agent"])

    # --------------------------------------------------------------- safety

    def test_private_addresses_blocked(self):
        strict = Fetcher(allow_private=False, timeout=5)
        for url in [self.base + "/video.mp4", f"http://localhost:{self.net_port}/video.mp4"]:
            with self.assertRaises(LinkError) as cm:
                strict.open(url)
            self.assertIn("private or local network", cm.exception.message)
        # A public-looking first hop must not be able to redirect to a private address.
        with mock.patch.object(remote, "ip_is_public", lambda ip: ip == "127.0.0.1"):
            with self.assertRaises(LinkError) as cm:
                strict.open(self.base + "/to-other-loopback")
            self.assertIn("private or local network", cm.exception.message)

    # -------------------------------------------------------------- YouTube

    def test_youtube_is_identified_and_saved_not_downloaded(self):
        pid = self.project()
        status, res = self.check(pid, "https://youtu.be/dQw4w9WgXcQ?si=share")
        self.assertEqual(status, 200, res)
        yt = res["youtube"]
        self.assertEqual((yt["status"], yt["title"], yt["channel"]),
                         ("ok", "Huge GTA 6 heist <live>", "Some Channel"))
        self.assertEqual(yt["url"], "https://youtu.be/dQw4w9WgXcQ?si=share")
        self.assertTrue(yt["thumbnail_url"].startswith("https://i.ytimg.com/"))
        project = self.req("GET", f"/api/projects/{pid}")[1]
        self.assertEqual(project["youtube_reference"]["video_id"], "dQw4w9WgXcQ")
        self.assertFalse(project["has_video"])
        # importing a YouTube link is refused with an explanation
        status, res = self.req("POST", f"/api/projects/{pid}/imports",
                               {"url": "https://youtu.be/dQw4w9WgXcQ", "permission_confirmed": True})
        self.assertEqual(status, 422)
        self.assertIn("YouTube's terms", res["error"])
        # reference can be removed
        status, project = self.req("DELETE", f"/api/projects/{pid}/youtube")
        self.assertIsNone(project["youtube_reference"])

    def test_youtube_private_missing_and_unreachable(self):
        pid = self.project()
        status, res = self.check(pid, "https://www.youtube.com/watch?v=PRIVATEvid1")
        self.assertEqual((status, res["youtube"]["status"]), (200, "restricted"))
        self.assertIn("private", res["youtube"]["message"])
        status, res = self.check(pid, "https://www.youtube.com/watch?v=MISSINGvid1")
        self.assertEqual(status, 404)
        self.assertIn("can't find this video", res["error"])
        self.assertEqual(res["details"], "YouTube oEmbed answered HTTP 404")
        with mock.patch.object(remote, "OEMBED_URL", "http://127.0.0.1:1/oembed?url={url}"):
            status, res = self.check(pid, "https://www.youtube.com/live/dQw4w9WgXcQ")
        self.assertEqual((status, res["youtube"]["status"]), (200, "unverified"))
        self.assertTrue(res["youtube"]["is_live"])

    # -------------------------------------------------------------- imports

    def test_import_requires_permission(self):
        pid = self.project()
        for body in ({"url": self.base + "/video.mp4"},
                     {"url": self.base + "/video.mp4", "permission_confirmed": False}):
            status, res = self.req("POST", f"/api/projects/{pid}/imports", body)
            self.assertEqual(status, 400)
            self.assertIn("permission", res["error"])

    def test_direct_import_end_to_end(self):
        pid = self.project()
        job = self.run_import(pid, self.base + "/video.mp4")
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["received"], len(VIDEO))
        project = self.req("GET", f"/api/projects/{pid}")[1]
        v = project["video"]
        self.assertEqual((v["original_name"], v["size"], v["source"]["type"]),
                         ("video.mp4", len(VIDEO), "direct"))
        self.assertIsInstance(v["source"]["permission_confirmed_at"], float)
        self.assertEqual(v["source_label"], "Imported from a direct link")
        self.assertIsNone(project["active_import"])
        self.assertEqual(project["last_import"]["status"], "done")
        self.assertEqual(Path(self.tmp, "projects", pid, "video.mp4").read_bytes(), VIDEO)
        self.assertEqual(list(Path(self.tmp, "imports").glob("*.part")), [])
        # the phone reports the length it read from the player
        status, p2 = self.req("PATCH", f"/api/projects/{pid}", {"video_duration_seconds": 1201.5})
        self.assertEqual(p2["video"]["duration_seconds"], 1201.5)
        status, _ = self.req("PATCH", f"/api/projects/{pid}", {"video_duration_seconds": -3})
        self.assertEqual(status, 400)

    def test_import_resumes_after_dropped_connection(self):
        FLAKY_STATE["broken_once"] = False
        pid = self.project()
        with mock.patch("clipper.imports.ImportManager._sleep", lambda *a: None):
            job = self.run_import(pid, self.base + "/flaky.mp4")
        self.assertEqual(job["status"], "done", job)
        self.assertTrue(FLAKY_STATE["broken_once"])
        self.assertEqual(Path(self.tmp, "projects", pid, "video.mp4").read_bytes(), VIDEO)

    def test_import_without_range_support(self):
        pid = self.project()
        job = self.run_import(pid, self.base + "/noranges.mp4")
        self.assertEqual(job["status"], "done", job)

    def test_import_errors_and_replacing_existing_video(self):
        pid = self.project()
        self.assertEqual(self.run_import(pid, self.base + "/video.mp4")["status"], "done")
        job = self.run_import(pid, self.base + "/secret.mp4")
        self.assertEqual(job["status"], "error")
        self.assertIn("login or permission", job["error"])
        # the earlier good video is untouched
        self.assertTrue(self.req("GET", f"/api/projects/{pid}")[1]["has_video"])
        # a new import replaces it (MOV this time)
        self.assertEqual(self.run_import(pid, self.base + "/download")["status"], "done")
        files = sorted(f.name for f in Path(self.tmp, "projects", pid).iterdir())
        self.assertEqual(files, ["project.json", "video.mov"])

    def test_cancel_import_and_one_at_a_time(self):
        pid = self.project()
        status, job = self.req("POST", f"/api/projects/{pid}/imports",
                               {"url": self.base + "/slow.mp4", "permission_confirmed": True})
        status, second = self.req("POST", f"/api/projects/{pid}/imports",
                                  {"url": self.base + "/video.mp4", "permission_confirmed": True})
        self.assertEqual(status, 409)
        deadline = time.time() + 10
        while self.req("GET", f"/api/imports/{job['id']}")[1]["received"] < MB:
            self.assertLess(time.time(), deadline)
            time.sleep(0.05)
        self.assertEqual(self.req("GET", f"/api/projects/{pid}")[1]["active_import"]["id"], job["id"])
        self.req("DELETE", f"/api/imports/{job['id']}")
        final = self.wait(job["id"])
        self.assertEqual(final["status"], "cancelled")
        self.assertFalse(self.req("GET", f"/api/projects/{pid}")[1]["has_video"])
        self.assertFalse(Path(self.tmp, "imports", f"{job['id']}.part").exists())

    def test_delete_project_during_import(self):
        pid = self.project()
        status, job = self.req("POST", f"/api/projects/{pid}/imports",
                               {"url": self.base + "/slow.mp4", "permission_confirmed": True})
        time.sleep(0.3)
        self.assertEqual(self.req("DELETE", f"/api/projects/{pid}")[0], 200)
        self.assertEqual(self.wait(job["id"])["status"], "cancelled")
        self.assertFalse(Path(self.tmp, "projects", pid).exists())

    # --------------------------------------------------------- Google Drive

    def test_drive_small_file(self):
        pid = self.project()
        url = "https://drive.google.com/file/d/SMALLid12345/view?usp=sharing"
        status, res = self.check(pid, url)
        self.assertEqual((status, res["kind"], res["file"]["filename"]), (200, "google_drive", "small.mp4"))
        job = self.run_import(pid, url)
        self.assertEqual(job["status"], "done", job)
        v = self.req("GET", f"/api/projects/{pid}")[1]["video"]
        self.assertEqual(v["source_label"], "Imported from Google Drive")

    def test_drive_large_file_needs_manual_confirmation(self):
        pid = self.project()
        url = "https://drive.google.com/file/d/BIGFILEid123/view"
        status, res = self.check(pid, url)
        self.assertEqual(status, 200, res)
        self.assertTrue(res["file"]["needs_confirmation"])
        self.assertIn("can't scan this file for viruses", res["file"]["confirmation_message"])
        self.assertIn("Big Stream.mp4 (2.1G)", res["file"]["confirmation_message"])
        self.assertNotIn("_confirm_url", res["file"])
        # without the user's "Download anyway", the import does not proceed
        job = self.run_import(pid, url)
        self.assertEqual(job["status"], "error")
        self.assertIn("Download anyway", job["error"])
        # with it, the file is imported
        job = self.run_import(pid, url, download_anyway=True)
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(self.req("GET", f"/api/projects/{pid}")[1]["video"]["original_name"],
                         "Big Stream.mp4")

    def test_drive_private_and_quota(self):
        pid = self.project()
        status, res = self.check(pid, "https://drive.google.com/file/d/PRIVATEid123/view")
        self.assertEqual(status, 403)
        self.assertIn("Anyone with the link", res["error"])
        status, res = self.check(pid, "https://drive.google.com/open?id=QUOTAid12345")
        self.assertEqual(status, 429)
        self.assertIn("too many people", res["error"])


if __name__ == "__main__":
    unittest.main()
