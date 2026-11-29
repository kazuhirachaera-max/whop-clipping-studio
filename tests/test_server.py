"""End-to-end tests: start the real server on a free port and talk to it over HTTP.

Run with:  python3 -m unittest discover -s tests -v
"""

import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from clipper.config import Config
from clipper.server import make_server

MB = 1024 * 1024


def fake_mp4(size: int) -> bytes:
    head = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41"
    body = bytes((i * 7) % 251 for i in range(size - len(head)))
    return head + body


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="clipper-test-")
        cls.config = Config(data_dir=Path(cls.tmp), host="127.0.0.1", port=0,
                            chunk_bytes=1 * MB, max_video_bytes=50 * MB,
                            disk_reserve_bytes=0)
        cls.server = make_server(cls.config)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -------------------------------------------------------------- helpers

    def req(self, method, path, body=None, headers=None, raw=False, conn=None):
        own = conn is None
        conn = conn or http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        if body is not None and not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=hdrs)
        res = conn.getresponse()
        data = res.read()
        if own:
            conn.close()
        if raw:
            return res.status, data, res
        return res.status, (json.loads(data) if data else None)

    def new_project(self, **kw):
        fields = {"name": "Test project", "content_type": "podcast", **kw}
        status, p = self.req("POST", "/api/projects", fields)
        self.assertEqual(status, 201, p)
        return p

    def upload(self, pid, kind, filename, data, chunk=1 * MB, conn=None):
        status, st = self.req("POST", f"/api/projects/{pid}/uploads",
                              {"kind": kind, "filename": filename, "size": len(data),
                               "duration_seconds": 1200, "permission_confirmed": True}, conn=conn)
        self.assertEqual(status, 201, st)
        uid, off = st["upload_id"], 0
        result = None
        while off < len(data):
            status, result = self.req("PUT", f"/api/uploads/{uid}?offset={off}",
                                      data[off:off + chunk], conn=conn)
            self.assertEqual(status, 200, result)
            off = result["offset"]
        return uid, result

    # ---------------------------------------------------------------- tests

    def test_health_and_static(self):
        self.assertEqual(self.req("GET", "/api/health")[1]["ok"], True)
        status, body, res = self.req("GET", "/", raw=True)
        self.assertEqual(status, 200)
        self.assertIn(b"Clipping Studio", body)
        status, body, res = self.req("GET", "/app.js", raw=True)
        self.assertIn("javascript", res.getheader("Content-Type"))
        # path traversal falls back to the app page, never a file outside web/
        status, body, res = self.req("GET", "/../../clipper/config.py", raw=True)
        self.assertNotIn(b"import os", body)

    def test_project_crud_and_validation(self):
        self.assertEqual(self.req("POST", "/api/projects", {"name": ""})[0], 400)
        self.assertEqual(self.req("POST", "/api/projects",
                                  {"name": "x", "content_type": "nope"})[0], 400)
        p = self.new_project(brief_text="Use #ad")
        self.assertTrue(p["has_brief"])
        self.assertFalse(p["has_video"])
        self.assertFalse(p["ready"])
        status, p2 = self.req("PATCH", f"/api/projects/{p['id']}",
                              {"name": "Renamed", "content_type": "gta6"})
        self.assertEqual((status, p2["name"], p2["content_type_label"]), (200, "Renamed", "GTA 6"))
        ids = [x["id"] for x in self.req("GET", "/api/projects")[1]["projects"]]
        self.assertIn(p["id"], ids)
        self.assertEqual(self.req("DELETE", f"/api/projects/{p['id']}")[0], 200)
        self.assertEqual(self.req("GET", f"/api/projects/{p['id']}")[0], 404)
        self.assertEqual(self.req("GET", "/api/projects/../../etc")[0], 404)

    def test_chunked_video_upload_and_range_playback(self):
        p = self.new_project(brief_text="rules")
        data = fake_mp4(3 * MB + 12345)
        _, result = self.upload(p["id"], "video", "My Clip.MP4", data)
        self.assertTrue(result["complete"])
        self.assertTrue(result["project"]["ready"])
        self.assertEqual(result["project"]["video"]["duration_seconds"], 1200)
        stored = Path(self.tmp, "projects", p["id"], "video.mp4").read_bytes()
        self.assertEqual(stored, data)
        # Safari plays video with Range requests
        status, body, res = self.req("GET", f"/api/projects/{p['id']}/video", raw=True,
                                     headers={"Range": "bytes=0-1"})
        self.assertEqual(status, 206)
        self.assertEqual(body, data[:2])
        self.assertEqual(res.getheader("Content-Range"), f"bytes 0-1/{len(data)}")
        status, body, _ = self.req("GET", f"/api/projects/{p['id']}/video", raw=True,
                                   headers={"Range": "bytes=-10"})
        self.assertEqual(body, data[-10:])
        status, _, _ = self.req("GET", f"/api/projects/{p['id']}/video", raw=True,
                                headers={"Range": f"bytes={len(data)}-"})
        self.assertEqual(status, 416)
        # no unfinished upload files left behind
        self.assertEqual(list(Path(self.tmp, "uploads").glob(f"*")), [])

    def test_resume_after_interruption(self):
        p = self.new_project()
        data = fake_mp4(2 * MB + 500)
        status, st = self.req("POST", f"/api/projects/{p['id']}/uploads",
                              {"kind": "video", "permission_confirmed": True, "filename": "a.mov", "size": len(data)})
        uid = st["upload_id"]
        self.req("PUT", f"/api/uploads/{uid}?offset=0", data[:MB])
        # phone "forgets" and asks where to continue
        status, st = self.req("GET", f"/api/uploads/{uid}")
        self.assertEqual(st["offset"], MB)
        # a stale retry of the first chunk is rejected with the right offset
        status, res = self.req("PUT", f"/api/uploads/{uid}?offset=0", data[:MB])
        self.assertEqual((status, res["offset"]), (409, MB))
        status, res = self.req("PUT", f"/api/uploads/{uid}?offset={MB}", data[MB:])
        self.assertTrue(res["complete"])
        self.assertEqual(Path(self.tmp, "projects", p["id"], "video.mov").read_bytes(), data)

    def test_keepalive_connection_survives_errors(self):
        # Safari reuses connections; a rejected chunk must not desync the next request.
        p = self.new_project()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = fake_mp4(MB + 10)
        status, st = self.req("POST", f"/api/projects/{p['id']}/uploads",
                              {"kind": "video", "permission_confirmed": True, "filename": "a.mp4", "size": len(data)}, conn=conn)
        uid = st["upload_id"]
        status, _ = self.req("PUT", f"/api/uploads/{uid}?offset=999", data[:MB], conn=conn)
        self.assertEqual(status, 409)
        status, _ = self.req("PUT", "/api/uploads/0000000000000000?offset=0", b"x" * 1000, conn=conn)
        self.assertEqual(status, 404)
        status, res = self.req("PUT", f"/api/uploads/{uid}?offset=0", data[:MB], conn=conn)
        self.assertEqual((status, res["offset"]), (200, MB))
        status, res = self.req("PUT", f"/api/uploads/{uid}?offset={MB}", data[MB:], conn=conn)
        self.assertTrue(res["complete"])
        conn.close()

    def test_rejects_bad_files(self):
        p = self.new_project()
        pid = p["id"]
        self.assertEqual(self.req("POST", f"/api/projects/{pid}/uploads",
                                  {"kind": "video", "permission_confirmed": True, "filename": "x.avi", "size": 10})[0], 415)
        self.assertEqual(self.req("POST", f"/api/projects/{pid}/uploads",
                                  {"kind": "video", "permission_confirmed": True, "filename": "x.mp4", "size": 51 * MB})[0], 413)
        self.assertEqual(self.req("POST", f"/api/projects/{pid}/uploads",
                                  {"kind": "video", "permission_confirmed": True, "filename": "x.mp4", "size": 0})[0], 400)
        # right extension, wrong contents
        status, st = self.req("POST", f"/api/projects/{pid}/uploads",
                              {"kind": "video", "permission_confirmed": True, "filename": "x.mp4", "size": 100})
        status, res = self.req("PUT", f"/api/uploads/{st['upload_id']}?offset=0", b"A" * 100)
        self.assertEqual(status, 422)
        self.assertFalse(self.req("GET", f"/api/projects/{pid}")[1]["has_video"])

    def test_brief_file_upload_replace_and_remove(self):
        p = self.new_project()
        pid = p["id"]
        pdf = b"%PDF-1.4\n" + b"0" * 5000
        _, res = self.upload(pid, "brief", "brief.pdf", pdf)
        self.assertTrue(res["project"]["has_brief"])
        status, body, r = self.req("GET", f"/api/projects/{pid}/brief-file", raw=True)
        self.assertEqual((status, body, r.getheader("Content-Type")), (200, pdf, "application/pdf"))
        # replacing with a screenshot removes the old PDF
        png = b"\x89PNG\r\n\x1a\n" + b"1" * 300
        _, res = self.upload(pid, "brief", "shot.png", png)
        files = sorted(f.name for f in Path(self.tmp, "projects", pid).iterdir())
        self.assertEqual(files, ["brief.png", "project.json"])
        status, p2 = self.req("DELETE", f"/api/projects/{pid}/brief-file")
        self.assertFalse(p2["has_brief"])
        _, res = self.upload(pid, "brief", "rules.txt", "Use #ad — no swearing".encode())
        self.assertTrue(res["project"]["has_brief"])

    def test_delete_project_removes_unfinished_upload(self):
        p = self.new_project()
        status, st = self.req("POST", f"/api/projects/{p['id']}/uploads",
                              {"kind": "video", "permission_confirmed": True, "filename": "a.mp4", "size": 2 * MB})
        self.req("PUT", f"/api/uploads/{st['upload_id']}?offset=0", fake_mp4(MB))
        self.req("DELETE", f"/api/projects/{p['id']}")
        self.assertEqual(self.req("GET", f"/api/uploads/{st['upload_id']}")[0], 404)
        self.assertFalse(Path(self.tmp, "projects", p["id"]).exists())

    def test_video_upload_requires_permission(self):
        p = self.new_project()
        for perm in (None, False, "yes"):
            body = {"kind": "video", "filename": "a.mp4", "size": 100}
            if perm is not None:
                body["permission_confirmed"] = perm
            status, res = self.req("POST", f"/api/projects/{p['id']}/uploads", body)
            self.assertEqual(status, 400)
            self.assertIn("permission", res["error"])
        # brief files are not videos, so they don't need it
        status, _ = self.req("POST", f"/api/projects/{p['id']}/uploads",
                             {"kind": "brief", "filename": "b.txt", "size": 10})
        self.assertEqual(status, 201)

    def test_upload_records_source_and_permission(self):
        p = self.new_project()
        _, res = self.upload(p["id"], "video", "a.mp4", fake_mp4(MB))
        src = res["project"]["video"]["source"]
        self.assertEqual(src["type"], "upload")
        self.assertIsInstance(src["permission_confirmed_at"], float)
        self.assertEqual(res["project"]["video"]["source_label"], "Uploaded from your device")

    def test_storage_info(self):
        status, info = self.req("GET", "/api/storage")
        self.assertEqual(status, 200)
        self.assertGreater(info["disk_free"], 0)


if __name__ == "__main__":
    unittest.main()
