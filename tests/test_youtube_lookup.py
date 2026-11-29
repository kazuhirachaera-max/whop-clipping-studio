"""Regression tests for "YouTube link shows 'Not found'" (reported with video AXjk2qZ8_7Y).

Actual cause: after `git pull`, the codespace kept running the old server process. The new
page asked it for /check-link, a route the old server didn't have, and the page displayed
the server's generic "Not found." These tests cover that, plus every way the YouTube
lookup can fail, so only a real "not found" answer from YouTube is ever shown as one.
Runs offline against a fake YouTube; never downloads anything.
"""

import http.client
import json
import re
import shutil
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from clipper import __version__, remote
from clipper.config import Config
from clipper.remote import Fetcher, order_addresses, parse_link
from clipper.server import make_server

REPORTED_ID = "AXjk2qZ8_7Y"  # "POOR To RICH In GTA 6.." by @FoltynGaming3 (19:34)


class FakeYouTube(BaseHTTPRequestHandler):
    """Answers like youtube.com/oembed would, chosen by the video ID in the request."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass

    def _send(self, status, body=b"", ctype="text/plain", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/consent":
            return self._send(200, b"<!doctype html><html><body>Before you continue to YouTube"
                                   b"</body></html>", "text/html; charset=utf-8")
        target = parse_qs(url.query).get("url", [""])[0]
        vid = parse_qs(urlsplit(target).query).get("v", [""])[0]
        if vid == REPORTED_ID:
            body = json.dumps({
                "title": "POOR To RICH In GTA 6..", "author_name": "FoltynGaming3",
                "author_url": "https://www.youtube.com/@FoltynGaming3", "type": "video",
                "thumbnail_url": f"https://i.ytimg.com/vi/{REPORTED_ID}/hqdefault.jpg",
            }).encode()
            return self._send(200, body, "application/json")
        answers = {
            "Unauthoriz1": (401, b"Unauthorized"),
            "Forbidden03": (403, b"Forbidden"),
            "NotFound404": (404, b"Not Found"),
            "BadRequest4": (400, b"Bad Request"),
            "RateLimit29": (429, b"Too Many Requests"),
            "ServerErr50": (503, b"Service Unavailable"),
        }
        if vid in answers:
            return self._send(*answers[vid])
        if vid == "ConsentPage":
            return self._send(302, b"", headers={"Location": "/consent"})
        if vid == "BrokenJSON1":
            return self._send(200, b"{not json", "application/json")
        if vid == "SlowAnswer1":
            time.sleep(3)
            return self._send(200, b"{}", "application/json")
        self._send(404, b"Not Found")


class ParsingTest(unittest.TestCase):
    def test_reported_link_forms(self):
        for url in [
            f"https://youtu.be/{REPORTED_ID}",
            f"https://youtu.be/{REPORTED_ID}?si=Ab_12-Cd34Ef56Gh",      # iPhone Share → Copy link
            f"youtu.be/{REPORTED_ID}",
            f"https://www.youtube.com/watch?v={REPORTED_ID}",
            f"https://m.youtube.com/watch?v={REPORTED_ID}&pp=ygUJZ3RhIDY%3D",
            f"https://youtube.com/watch?v={REPORTED_ID}&feature=shared",
            f" https://youtu.be/{REPORTED_ID} ",                        # pasted with spaces
        ]:
            info = parse_link(url)
            self.assertEqual((info["kind"], info["video_id"]), ("youtube", REPORTED_ID), url)
            self.assertEqual(info["canonical_url"], f"https://www.youtube.com/watch?v={REPORTED_ID}")

    def test_ipv4_tried_first(self):
        self.assertEqual(order_addresses(["2a00:1450::1", "142.250.1.1", "2a00:1450::1", "142.250.1.2"]),
                         ["142.250.1.1", "142.250.1.2", "2a00:1450::1"])

    def test_page_version_matches_server_version(self):
        js = Path(__file__).resolve().parent.parent.joinpath("clipper/web/app.js").read_text()
        m = re.search(r'const APP_VERSION = "([^"]+)"', js)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), __version__,
                         "Update APP_VERSION in app.js when bumping clipper.__version__")


class LookupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.yt = ThreadingHTTPServer(("127.0.0.1", 0), FakeYouTube)
        cls.yt.daemon_threads = True
        threading.Thread(target=cls.yt.serve_forever, daemon=True).start()
        cls.oembed = f"http://127.0.0.1:{cls.yt.server_address[1]}/oembed?format=json&url={{url}}"
        cls.patch = mock.patch.object(remote, "OEMBED_URL", cls.oembed)
        cls.patch.start()
        cls.tmp = tempfile.mkdtemp(prefix="clipper-yt-")
        cls.app = make_server(Config(data_dir=Path(cls.tmp), host="127.0.0.1", port=0,
                                     disk_reserve_bytes=0, allow_private_urls=True,
                                     youtube_timeout=1.0))
        cls.port = cls.app.server_address[1]
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.app, cls.yt):
            s.shutdown()
            s.server_close()
        cls.patch.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                     headers={"Content-Type": "application/json"} if body is not None else {})
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, (json.loads(data) if data else None)

    def check(self, video_id_or_url):
        status, p = self.req("POST", "/api/projects", {"name": "yt"})
        url = video_id_or_url if "/" in video_id_or_url else f"https://youtu.be/{video_id_or_url}"
        status, res = self.req("POST", f"/api/projects/{p['id']}/check-link", {"url": url})
        return status, res, p["id"]

    # -------------------------------------------------- the reported failure

    def test_old_server_route_gives_restart_advice_not_not_found(self):
        """A route the running server doesn't know must explain the restart, not say 'Not found.'"""
        status, res = self.req("POST", "/api/projects/0123456789abcdef/some-future-feature", {})
        self.assertEqual(status, 404)
        self.assertEqual(res["code"], "unknown_route")
        self.assertNotEqual(res["error"], "Not found.")
        self.assertIn("older version", res["error"])
        self.assertIn("bash scripts/start.sh", res["error"])
        self.assertEqual(res["server_version"], __version__)

    def test_health_reports_version_and_pid(self):
        status, h = self.req("GET", "/api/health")
        self.assertEqual(h["version"], __version__)
        self.assertIsInstance(h["pid"], int)

    def test_reported_video_is_identified(self):
        status, res, pid = self.check(f"https://youtu.be/{REPORTED_ID}?si=Ab_12-Cd34Ef56Gh")
        self.assertEqual(status, 200, res)
        y = res["youtube"]
        self.assertEqual((y["status"], y["title"], y["channel"], y["video_id"]),
                         ("ok", "POOR To RICH In GTA 6..", "FoltynGaming3", REPORTED_ID))
        self.assertEqual(y["channel_url"], "https://www.youtube.com/@FoltynGaming3")
        self.assertIn("HTTP 200", y["lookup"])
        saved = self.req("GET", f"/api/projects/{pid}")[1]["youtube_reference"]
        self.assertEqual(saved["title"], "POOR To RICH In GTA 6..")
        self.assertFalse(self.req("GET", f"/api/projects/{pid}")[1]["has_video"])  # never downloaded

    # ------------------- failures must not be reported as "not found"

    def assert_saved_unverified(self, vid_or_url, detail_words, status_expected="unverified"):
        status, res, pid = self.check(vid_or_url)
        self.assertEqual(status, 200, res)  # not a 404 error
        y = res["youtube"]
        self.assertEqual(y["status"], status_expected, y)
        text = (y["message"] or "") + " " + (y["lookup"] or "")
        self.assertNotIn("can't find", text.lower())
        self.assertNotIn("not found", text.lower())
        for w in detail_words:
            self.assertIn(w, text, (vid_or_url, text))
        self.assertIsNotNone(self.req("GET", f"/api/projects/{pid}")[1]["youtube_reference"])
        return y

    def test_blocked_403_is_not_not_found(self):
        self.assert_saved_unverified("Forbidden03", ["HTTP 403", "blocked"])

    def test_rate_limited_429(self):
        self.assert_saved_unverified("RateLimit29", ["HTTP 429", "limiting"])

    def test_youtube_server_error(self):
        self.assert_saved_unverified("ServerErr50", ["HTTP 503", "temporary"])

    def test_consent_page_redirect(self):
        self.assert_saved_unverified("ConsentPage", ["web page instead", "text/html"])

    def test_broken_json(self):
        self.assert_saved_unverified("BrokenJSON1", ["not JSON"])

    def test_timeout(self):
        started = time.time()
        self.assert_saved_unverified("SlowAnswer1", ["didn't answer in time", "timed out"])
        self.assertLess(time.time() - started, 2.9, "the phone must not wait for slow lookups")

    def test_connection_refused(self):
        with mock.patch.object(remote, "OEMBED_URL", "http://127.0.0.1:1/oembed?url={url}"):
            self.assert_saved_unverified(REPORTED_ID, ["Couldn't reach YouTube", "Network:"])

    def test_dns_failure(self):
        real = socket.getaddrinfo

        def no_dns(host, *a, **k):
            if host == "www.youtube.test":
                raise socket.gaierror(-2, "Name or service not known")
            return real(host, *a, **k)
        with mock.patch.object(remote, "OEMBED_URL", "https://www.youtube.test/oembed?url={url}"), \
                mock.patch("clipper.remote.socket.getaddrinfo", no_dns):
            self.assert_saved_unverified(REPORTED_ID, ["Couldn't reach YouTube", "Network:"])

    def test_embedding_disabled_401(self):
        y = self.assert_saved_unverified("Unauthoriz1", ["HTTP 401", "embedding"], "restricted")
        self.assertIsNone(y["title"])

    def test_only_youtubes_own_404_says_not_found(self):
        for vid in ("NotFound404", "BadRequest4"):
            status, res, pid = self.check(vid)
            self.assertEqual(status, 404, res)
            self.assertIn("can't find this video", res["error"])
            self.assertIn("YouTube oEmbed answered HTTP", res["details"])
            self.assertIsNone(self.req("GET", f"/api/projects/{pid}")[1]["youtube_reference"])

    def test_recheck_replaces_unverified_reference(self):
        status, res, pid = self.check("https://youtu.be/RateLimit29")
        self.assertEqual(res["youtube"]["status"], "unverified")
        status, res = self.req("POST", f"/api/projects/{pid}/check-link",
                               {"url": f"https://youtu.be/{REPORTED_ID}"})
        self.assertEqual(res["project"]["youtube_reference"]["status"], "ok")

    # ------------------------------------------------- address fallback

    def test_falls_back_to_next_address(self):
        """If the first address can't be reached (e.g. no IPv6 route), the next one is tried."""
        port = self.yt.server_address[1]
        real_getaddrinfo, real_connect = socket.getaddrinfo, remote._connect
        attempts = []

        def two_addresses(host, p, *a, **k):
            if host == "fake-youtube.test":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", p)),
                        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p))]
            return real_getaddrinfo(host, p, *a, **k)

        def connect(ip, p, timeout):
            attempts.append(ip)
            if ip == "127.0.0.2":
                raise OSError("Network is unreachable")
            return real_connect(ip, p, timeout)

        with mock.patch("clipper.remote.socket.getaddrinfo", two_addresses), \
                mock.patch("clipper.remote._connect", connect):
            resp = Fetcher(allow_private=True, timeout=2).open(
                f"http://fake-youtube.test:{port}/oembed?url="
                f"https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D{REPORTED_ID}")
            try:
                self.assertEqual(resp.status, 200)
            finally:
                remote.close_response(resp)
        self.assertEqual(attempts, ["127.0.0.2", "127.0.0.1"])

if __name__ == "__main__":
    unittest.main()
