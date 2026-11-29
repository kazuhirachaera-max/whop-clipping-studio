"""Campaign logos: image checks, storage, settings, isolation and safety (milestone 3)."""

import hashlib
import http.client
import json
import shutil
import struct
import tempfile
import threading
import unittest
import zlib
from pathlib import Path

from clipper.backup import create_backup
from clipper.campaigns import empty_logo_settings, logo_settings_problems
from clipper.config import Config
from clipper.images import ImageError, inspect_image
from clipper.server import make_server
from clipper.storage import StoreError

from helpers import DataTestCase


# ------------------------------------------------------------------ tiny test images

def png(width=4, height=2, color_type=6, trns=False) -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    raw = b"".join(b"\x00" + b"\x80" * (width * channels) for _ in range(height))
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
    if color_type == 3:
        out += chunk(b"PLTE", b"\x00\x00\x00\xff\xff\xff")
    if trns:
        out += chunk(b"tRNS", b"\x00" if color_type == 3 else b"\x00\x00\x00\x00\x00\x00")
    return out + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def jpeg(width=640, height=360) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, height, width, 3) + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8" + app0 + sof + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00" + b"\x00" * 20 + b"\xff\xd9"


def webp(kind="VP8X", width=300, height=100, alpha=True) -> bytes:
    if kind == "VP8X":
        body = bytes([0x10 if alpha else 0, 0, 0, 0]) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    elif kind == "VP8L":
        bits = (width - 1) | ((height - 1) << 14) | ((1 if alpha else 0) << 28)
        body = b"\x2f" + bits.to_bytes(4, "little") + b"\x00" * 8
    else:
        body = b"\x00\x00\x00\x9d\x01\x2a" + width.to_bytes(2, "little") + height.to_bytes(2, "little") + b"\x00" * 8
    chunk = kind.encode().ljust(4) + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


class InspectImageTest(unittest.TestCase):
    def test_png_transparency(self):
        self.assertEqual(inspect_image(png(4, 2, 6)), {"format": "png", "width": 4, "height": 2, "has_alpha": True})
        self.assertTrue(inspect_image(png(color_type=4))["has_alpha"])        # grey + alpha
        self.assertFalse(inspect_image(png(color_type=2))["has_alpha"])       # plain RGB
        self.assertTrue(inspect_image(png(color_type=2, trns=True))["has_alpha"])
        self.assertTrue(inspect_image(png(color_type=3, trns=True))["has_alpha"])  # palette + tRNS

    def test_jpeg_and_webp(self):
        self.assertEqual(inspect_image(jpeg(640, 360)), {"format": "jpeg", "width": 640, "height": 360, "has_alpha": False})
        self.assertEqual(inspect_image(webp("VP8X", 300, 100, True)), {"format": "webp", "width": 300, "height": 100, "has_alpha": True})
        self.assertFalse(inspect_image(webp("VP8X", alpha=False))["has_alpha"])
        self.assertEqual(inspect_image(webp("VP8L", 50, 40, True))["width"], 50)
        self.assertTrue(inspect_image(webp("VP8L", alpha=True))["has_alpha"])
        self.assertEqual(inspect_image(webp("VP8 ", 320, 180))["height"], 180)

    def test_bad_files(self):
        for data, words in [(b"<svg onload='alert(1)'></svg>", "SVG"), (b"<?xml version='1.0'?><svg/>", "SVG"),
                            (b"hello world", "isn't a PNG"), (png()[:20], "incomplete"),
                            (b"\xff\xd8\xff\xe0" + b"\x00" * 20, "JPEG"),
                            (png(20000, 1), "size"), (b"", "isn't a PNG")]:
            with self.assertRaises(ImageError, msg=words) as cm:
                inspect_image(data)
            self.assertIn(words, str(cm.exception))


class LogoStoreTest(DataTestCase):
    def upload(self, cid, name, data):
        import io
        return self.campaigns.add_logo(cid, name, io.BytesIO(data), len(data))

    def test_upload_selects_first_logo_and_keeps_details(self):
        cid = self.campaigns.create({"name": "A"})["id"]
        c = self.upload(cid, "brand.png", png(400, 120))
        logo = c["logos"][0]
        self.assertEqual((logo["width"], logo["height"], logo["has_alpha"], logo["mime"]), (400, 120, True, "image/png"))
        self.assertEqual(c["logo_settings"]["logo_id"], logo["id"])
        self.assertEqual(logo_settings_problems(c), [])
        c = self.upload(cid, "flat.jpg", jpeg())
        self.assertFalse(c["logos"][1]["has_alpha"])
        self.assertEqual(c["logo_settings"]["logo_id"], logo["id"])  # the first stays active
        self.assertTrue((self.tmp / "campaigns" / cid / "logos" / logo["stored_name"]).exists())

    def test_wrong_or_unsafe_files_are_refused(self):
        cid = self.campaigns.create({"name": "A"})["id"]
        for name, data, code, words in [
            ("logo.svg", b"<svg/>", 415, "SVG"), ("logo.gif", b"GIF89a", 415, "PNG, JPG or WEBP"),
            ("logo.png", b"not really a png", 422, "isn't a PNG"), ("logo.png", b"", 400, "empty"),
            ("logo.png", b"<svg onload=alert(1)>", 422, "SVG"),
        ]:
            with self.assertRaises(StoreError, msg=name) as cm:
                self.upload(cid, name, data)
            self.assertEqual(cm.exception.status, code, name)
            self.assertIn(words, cm.exception.message)
        big = png() + b"\x00" * (10 * 1024 * 1024)
        with self.assertRaises(StoreError) as cm:
            self.upload(cid, "huge.png", big)
        self.assertEqual(cm.exception.status, 413)
        self.assertEqual(self.campaigns.get(cid)["logos"], [])

    def test_renamed_file_gets_its_real_type_and_a_safe_stored_name(self):
        cid = self.campaigns.create({"name": "A"})["id"]
        c = self.upload(cid, "../../../etc/actually-a-webp.png", webp())
        logo = c["logos"][0]
        self.assertEqual((logo["mime"], logo["original_name"]), ("image/webp", "actually-a-webp.png"))
        self.assertRegex(logo["stored_name"], r"^[a-f0-9]{16}\.webp$")
        self.assertEqual(len(list((self.tmp / "campaigns" / cid / "logos").iterdir())), 1)

    def test_remove_logo_moves_selection(self):
        cid = self.campaigns.create({"name": "A"})["id"]
        first = self.upload(cid, "a.png", png())["logos"][0]["id"]
        second = self.upload(cid, "b.png", png())["logos"][1]["id"]
        c = self.campaigns.remove_logo(cid, first)
        self.assertEqual(c["logo_settings"]["logo_id"], second)
        c = self.campaigns.remove_logo(cid, second)
        self.assertIsNone(c["logo_settings"]["logo_id"])
        self.assertEqual(list((self.tmp / "campaigns" / cid / "logos").iterdir()), [])
        for bad in ["0000000000000000", "../campaign", ""]:
            with self.assertRaises(StoreError):
                self.campaigns.remove_logo(cid, bad)

    def test_settings_validation(self):
        cid = self.campaigns.create({"name": "A"})["id"]
        lid = self.upload(cid, "a.png", png())["logos"][0]["id"]
        good = {**empty_logo_settings(), "logo_id": lid, "position": "custom", "x_pct": 80, "y_pct": 10,
                "width_pct": 20, "opacity_pct": 70, "margin_pct": 4,
                "timing": {"mode": "range", "start_s": 1, "end_s": 6}}
        c = self.campaigns.update(cid, {"logo_settings": good})
        self.assertEqual(c["logo_settings"]["timing"], {"mode": "range", "seconds": None, "start_s": 1.0, "end_s": 6.0})
        for change, field in [
            ({"position": "middle"}, "position"), ({"x_pct": None}, "x_pct"), ({"x_pct": 140}, "x_pct"),
            ({"width_pct": 60}, "width_pct"), ({"width_pct": 2}, "width_pct"), ({"opacity_pct": 5}, "opacity_pct"),
            ({"margin_pct": 25}, "margin_pct"), ({"logo_id": "0000000000000000"}, "logo_id"),
            ({"timing": {"mode": "range", "start_s": 6, "end_s": 2}}, "timing.end_s"),
            ({"timing": {"mode": "first"}}, "timing.seconds"), ({"timing": {"mode": "sometimes"}}, "timing.mode"),
            ({"timing": {"mode": "always", "fade": 1}}, "timing.fade"), ({"glow": True}, "glow"),
            ({"width_pct": "big"}, "width_pct"),
        ]:
            with self.assertRaises(StoreError, msg=change) as cm:
                self.campaigns.update(cid, {"logo_settings": {**good, **change}})
            self.assertEqual(cm.exception.extra["field"], f"logo_settings.{field}", change)

    def test_settings_saved_by_milestone_2_still_work(self):
        cid = self.campaigns.create({"name": "A"})["id"]
        path = self.tmp / "campaigns" / cid / "campaign.json"
        raw = json.loads(path.read_text())
        raw["logo_settings"]["timing"] = {"mode": "always", "start_s": None, "end_s": None}  # old shape
        path.write_text(json.dumps(raw))
        lid = self.upload(cid, "a.png", png())["logos"][0]["id"]
        c = self.campaigns.get(cid)
        self.assertEqual(logo_settings_problems(c), [])
        c = self.campaigns.update(cid, {"logo_settings": c["logo_settings"]})
        self.assertEqual(c["logo_settings"]["timing"]["mode"], "always")
        self.assertEqual(c["logo_settings"]["logo_id"], lid)

    def test_completeness_check(self):
        cid = self.campaigns.create({"name": "A"})["id"]
        c = self.campaigns.get(cid)
        self.assertEqual(logo_settings_problems(c), ["No logo has been uploaded."])
        c = self.upload(cid, "a.png", png())
        lid = c["logos"][0]["id"]
        c = self.campaigns.update(cid, {"logo_settings": {**c["logo_settings"], "logo_id": None}})
        self.assertEqual(logo_settings_problems(c), ["No logo is selected for use in clips."])
        broken = {**c, "logo_settings": {**c["logo_settings"], "logo_id": lid, "position": "custom", "x_pct": None}}
        self.assertIn("incomplete", logo_settings_problems(broken)[0])
        missing = {**c, "logo_settings": {**c["logo_settings"], "logo_id": "ffffffffffffffff"}}
        self.assertIn("missing", logo_settings_problems(missing)[0])

    def test_logos_never_leak_between_campaigns(self):
        a = self.campaigns.create({"name": "A"})["id"]
        b = self.campaigns.create({"name": "B"})["id"]
        lid = self.upload(a, "a.png", png())["logos"][0]["id"]
        self.assertEqual(self.campaigns.get(b)["logos"], [])
        with self.assertRaises(StoreError):
            self.campaigns.logo_file(b, lid)            # A's logo can't be read through B
        with self.assertRaises(StoreError):
            self.campaigns.update(b, {"logo_settings": {**empty_logo_settings(), "logo_id": lid}})
        self.campaigns.remove_logo(a, lid)
        self.assertEqual(self.campaigns.get(b)["logos"], [])

    def test_duplicate_with_and_without_logos(self):
        a = self.campaigns.create({"name": "A"})["id"]
        c = self.upload(a, "a.png", png())
        lid = c["logos"][0]["id"]
        without = self.campaigns.duplicate(a)
        self.assertEqual((without["logos"], without["logo_settings"]["logo_id"]), ([], None))
        copied = self.campaigns.duplicate(a, copy_logos=True)
        self.assertEqual(copied["logo_settings"]["logo_id"], lid)
        path, _ = self.campaigns.logo_file(copied["id"], lid)
        self.assertEqual(path.read_bytes(), png())
        self.campaigns.remove_logo(copied["id"], lid)     # removing the copy's logo…
        self.assertTrue(self.campaigns.logo_file(a, lid)[0].exists())  # …keeps the original

    def test_logos_are_in_backups(self):
        a = self.campaigns.create({"name": "A"})["id"]
        stored = self.upload(a, "a.png", png())["logos"][0]["stored_name"]
        manifest = json.loads((create_backup(self.tmp) / "manifest.json").read_text())
        self.assertIn(f"campaigns/{a}/logos/{stored}", [e["path"] for e in manifest["files"]])


class LogoApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="clipper-logo-api-"))
        cls.app = make_server(Config(data_dir=cls.tmp, host="127.0.0.1", port=0, disk_reserve_bytes=0,
                                     logo_max_bytes=50 * 1024))
        cls.port = cls.app.server_address[1]
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else raw, headers=hdrs)
        res = conn.getresponse()
        out = res.read()
        conn.close()
        try:
            return res.status, json.loads(out), res
        except ValueError:
            return res.status, out, res

    def test_upload_serve_settings_delete(self):
        status, c, _ = self.req("POST", "/api/campaigns", {"name": "Logo test"})
        cid = c["id"]
        status, c, _ = self.req("PUT", f"/api/campaigns/{cid}/logos?filename=brand.png", raw=png(300, 100))
        self.assertEqual(status, 201, c)
        lid = c["logos"][0]["id"]
        status, body, res = self.req("GET", f"/api/campaigns/{cid}/logos/{lid}")
        self.assertEqual((status, body, res.getheader("Content-Type")), (200, png(300, 100), "image/png"))
        self.assertIn("default-src 'none'", res.getheader("Content-Security-Policy"))
        self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
        for path in [f"/api/campaigns/{cid}/logos/0000000000000000", f"/api/campaigns/{cid}/logos/..",
                     f"/api/campaigns/0000000000000000/logos/{lid}"]:
            self.assertEqual(self.req("GET", path)[0], 404, path)
        settings = {**c["logo_settings"], "position": "bottom_left", "width_pct": 25}
        status, c, _ = self.req("PATCH", f"/api/campaigns/{cid}", {"logo_settings": settings})
        self.assertEqual((status, c["logo_settings"]["position"]), (200, "bottom_left"))
        status, err, _ = self.req("PATCH", f"/api/campaigns/{cid}", {"logo_settings": {**settings, "width_pct": 99}})
        self.assertEqual((status, err["field"]), (400, "logo_settings.width_pct"))
        status, err, _ = self.req("PUT", f"/api/campaigns/{cid}/logos?filename=x.svg", raw=b"<svg/>")
        self.assertEqual(status, 415)
        status, err, _ = self.req("PUT", f"/api/campaigns/{cid}/logos?filename=big.png", raw=png() + b"\x00" * 60_000)
        self.assertEqual(status, 413)
        status, c, _ = self.req("DELETE", f"/api/campaigns/{cid}/logos/{lid}")
        self.assertEqual((c["logos"], c["logo_settings"]["logo_id"]), ([], None))


if __name__ == "__main__":
    unittest.main()
