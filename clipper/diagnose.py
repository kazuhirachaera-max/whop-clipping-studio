"""Step-by-step link check for troubleshooting. Never downloads a video.

Run in the Codespaces terminal:
    python3 -m clipper.diagnose "https://youtu.be/VIDEO_ID"
    python3 -m clipper.diagnose "https://www.dropbox.com/scl/fi/.../video.mp4?rlkey=..."
"""

from __future__ import annotations

import json
import socket
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

from . import __version__, remote
from .config import Config


def step(n, text):
    print(f"\n{n}. {text}")


def ok(text):
    print(f"   ✓ {text}")


def bad(text):
    print(f"   ✗ {text}")


def check_running_server(port: int):
    step(1, f"Running app on port {port}")
    try:
        with urllib.request.urlopen(f"http://localhost:{port}/api/health", timeout=3) as r:
            data = json.loads(r.read().decode())
        running = data.get("version", "unknown")
        if running == __version__:
            ok(f"version {running} is running, same as the code on disk")
        else:
            bad(f"version {running} is running, but the code on disk is {__version__}. "
                "Restart it: Ctrl+C in its terminal, then: bash scripts/start.sh")
    except (urllib.error.URLError, OSError, ValueError):
        bad("not running (start it with: bash scripts/start.sh)")


def check_dns(host: str, port: int = 443):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        bad(f"DNS lookup for {host} failed: {e}")
        return []
    ips = remote.order_addresses([i[4][0] for i in infos])
    ok(f"{host} → {', '.join(ips[:6])}")
    for ip in ips[:4]:
        started = time.time()
        try:
            socket.create_connection((ip, port), 5).close()
            ok(f"connected to {ip} in {int((time.time() - started) * 1000)} ms")
        except OSError as e:
            bad(f"could not connect to {ip}: {e}")
    return ips


def diagnose_youtube(info: dict, config: Config):
    step(3, "Network path to YouTube's public lookup service (www.youtube.com)")
    check_dns(urlsplit(remote.OEMBED_URL).hostname or "www.youtube.com")

    step(4, "Raw answer from YouTube oEmbed (video details only, no video)")
    fetcher = remote.Fetcher(allow_private=config.allow_private_urls, timeout=config.youtube_timeout)
    url = remote.OEMBED_URL.format(url=quote(info["canonical_url"], safe=""))
    print(f"   request: {url}")
    try:
        resp = fetcher.open(url, max_redirects=3)
        try:
            body = resp.read(4096)
            print(f"   HTTP {resp.status}  {resp.getheader('Content-Type')}")
            print(f"   final address: {resp.final_url}")
            print(f"   body starts: {body[:300].decode('utf-8', 'replace')!r}")
        finally:
            remote.close_response(resp)
    except (remote.LinkError, remote.TransientError) as e:
        bad(getattr(e, "message", str(e)))

    step(5, "What the app will show")
    try:
        ref = remote.youtube_lookup(fetcher, info)
        print(f"   status:  {ref['status']}")
        print(f"   title:   {ref['title']}")
        print(f"   channel: {ref['channel']}")
        if ref["message"]:
            print(f"   message: {ref['message']}")
        print(f"   details: {ref['lookup']}")
    except remote.LinkError as e:
        bad(f"{e.message} ({e.extra.get('details', '')})")


def diagnose_file(info: dict, config: Config):
    step(3, "Network path to the website")
    check_dns(urlsplit(info["fetch_url"]).hostname or "")
    step(4, "Checking the file (reads at most 64 KB, nothing is saved)")
    fetcher = remote.Fetcher(allow_private=config.allow_private_urls, timeout=config.net_timeout)
    try:
        result = remote.public_probe(remote.probe_file(fetcher, info))
        for k, v in result.items():
            print(f"   {k}: {v}")
    except remote.LinkError as e:
        bad(e.message)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    config = Config.from_env()
    print(f"Clipping Studio {__version__} link diagnosis")
    check_running_server(config.port)
    step(2, "Reading the link")
    try:
        info = remote.parse_link(argv[0])
    except remote.LinkError as e:
        bad(e.message)
        return 1
    ok(f"kind: {info['kind']}" + (f", video ID: {info['video_id']}" if info["kind"] == "youtube" else ""))
    if info["kind"] == "youtube":
        diagnose_youtube(info, config)
    else:
        diagnose_file(info, config)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
