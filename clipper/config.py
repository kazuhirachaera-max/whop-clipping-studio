"""Settings, read from environment variables so nothing needs editing in code."""

import os
from dataclasses import dataclass
from pathlib import Path

GB = 1024 ** 3
MB = 1024 ** 2


@dataclass(frozen=True)
class Config:
    data_dir: Path
    host: str = "0.0.0.0"
    port: int = 8000
    max_video_bytes: int = 8 * GB
    max_brief_bytes: int = 50 * MB
    chunk_bytes: int = 4 * MB          # size the phone sends per request
    max_chunk_bytes: int = 16 * MB     # hard cap the server accepts per request
    disk_reserve_bytes: int = 500 * MB  # always leave this much disk free
    stale_upload_hours: int = 48
    net_timeout: float = 30.0          # seconds to wait on a remote website
    youtube_timeout: float = 10.0      # the YouTube lookup is small; don't make the phone wait long
    logo_max_bytes: int = 10 * MB
    campaign_brief_max_bytes: int = 50 * MB
    trash_days: int = 30               # "Recently deleted" campaigns are kept this long
    # Only for local testing: lets link imports reach this computer / private networks.
    allow_private_urls: bool = False

    @classmethod
    def from_env(cls) -> "Config":
        root = Path(__file__).resolve().parent.parent
        return cls(
            data_dir=Path(os.environ.get("CLIPPER_DATA_DIR", root / "data")).resolve(),
            host=os.environ.get("CLIPPER_HOST", "0.0.0.0"),
            port=int(os.environ.get("PORT", "8000")),
            max_video_bytes=int(float(os.environ.get("CLIPPER_MAX_VIDEO_GB", "8")) * GB),
            allow_private_urls=os.environ.get("CLIPPER_ALLOW_PRIVATE_URLS") == "1",
        )
