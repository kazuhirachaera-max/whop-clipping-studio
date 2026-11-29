"""Shared helpers for the data-layer tests (no network, temporary folders only)."""

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from clipper.campaigns import CampaignStore
from clipper.config import Config
from clipper.guidelines import GuidelineStore
from clipper.storage import Store


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fake_video(size: int = 300_000) -> bytes:
    head = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41"
    return head + bytes((i * 7) % 251 for i in range(size - len(head)))


def write_v1_project(data_dir: Path, pid: str = "0123456789abcdef", with_video: bool = True,
                     extra: dict | None = None) -> Path:
    """Write a project exactly as versions 0.1–0.2.1 stored it (no schema_version)."""
    pdir = Path(data_dir) / "projects" / pid
    pdir.mkdir(parents=True, exist_ok=True)
    project = {
        "id": pid,
        "created_at": 1795900000.0,
        "updated_at": 1795900100.0,
        "video": None,
        "brief_file": {"original_name": "rules.pdf", "stored_name": "brief.pdf", "size": 9,
                       "uploaded_at": 1795900050.0},
        "name": "Old project",
        "content_type": "gta6",
        "brief_text": "Use #ad. Tag @someone.",
        "youtube_reference": {"url": "https://youtu.be/AXjk2qZ8_7Y", "video_id": "AXjk2qZ8_7Y",
                              "title": "POOR To RICH In GTA 6..", "channel": "FoltynGaming3",
                              "status": "ok"},
    }
    (pdir / "brief.pdf").write_bytes(b"%PDF-1.4\n")
    if with_video:
        (pdir / "video.mp4").write_bytes(fake_video())
        project["video"] = {"original_name": "stream.mp4", "stored_name": "video.mp4",
                            "size": len(fake_video()), "uploaded_at": 1795900060.0,
                            "duration_seconds": 1174.0,
                            "source": {"type": "upload", "permission_confirmed_at": 1795900060.0}}
    project.update(extra or {})
    (pdir / "project.json").write_text(json.dumps(project, indent=2), encoding="utf-8")
    return pdir


class DataTestCase(unittest.TestCase):
    """A fresh, empty data folder with the stores wired up (no server, no seeding)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="clipper-data-"))
        self.config = Config(data_dir=self.tmp, host="127.0.0.1", port=0, disk_reserve_bytes=0)
        self.store = Store(self.config)
        self.campaigns = CampaignStore(self.config, self.store)
        self.guidelines = GuidelineStore(self.config)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_project(self, name="P", campaign_id=None, video=False):
        p = self.store.create_project({"name": name})
        if video:
            pdir = self.tmp / "projects" / p["id"]
            (pdir / "video.mp4").write_bytes(fake_video())
            raw = json.loads((pdir / "project.json").read_text())
            raw["video"] = {"original_name": "v.mp4", "stored_name": "video.mp4",
                            "size": len(fake_video()), "uploaded_at": 1.0}
            (pdir / "project.json").write_text(json.dumps(raw))
        if campaign_id:
            self.store.assign_campaign(p["id"], campaign_id)
        return self.store.get_project(p["id"])
