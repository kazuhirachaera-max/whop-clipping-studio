"""Checking pasted links and fetching remote video files safely.

What this module does:
  * Recognises the kind of link: YouTube, Google Drive, Dropbox, a known video
    platform page, or a direct file link.
  * YouTube: identifies the video with YouTube's public oEmbed endpoint (title,
    channel, thumbnail). It NEVER downloads YouTube videos: YouTube's Terms of
    Service only allow downloads through YouTube's own features.
  * Direct / Dropbox / public Google Drive links: checks the file really is an
    MP4/MOV video before anything is imported.

Safety rules:
  * Only http(s). No logins, cookies or passwords are ever sent; the app
    identifies itself honestly and stops at any "login required" / "access
    denied" answer.
  * Every address (including each redirect) is resolved and must be a public
    internet address, and the connection is pinned to that checked address.
    This stops a pasted link from reaching the server's own private network.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

from . import __version__
from .storage import VIDEO_EXTENSIONS, StoreError, sniff_ok

USER_AGENT = f"WhopClippingStudio/{__version__} (self-hosted video importer)"
PROBE_BYTES = 64 * 1024
MAX_HTML_BYTES = 512 * 1024

# Overridable in tests.
OEMBED_URL = "https://www.youtube.com/oembed?format=json&url={url}"
DRIVE_DOWNLOAD_URL = "https://drive.google.com/uc?export=download&id={id}"
DRIVE_CONFIRM_HOSTS = {"drive.usercontent.google.com", "drive.google.com"}
DRIVE_LOGIN_HOSTS = {"accounts.google.com"}

YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "gaming.youtube.com", "youtube-nocookie.com", "www.youtube-nocookie.com",
}
YOUTUBE_SHORT_HOSTS = {"youtu.be", "www.youtu.be"}
YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
DRIVE_HOSTS = {"drive.google.com", "docs.google.com", "drive.usercontent.google.com"}
DROPBOX_HOSTS = {"dropbox.com", "www.dropbox.com"}
OTHER_VIDEO_EXTENSIONS = {".mkv", ".webm", ".avi", ".wmv", ".flv", ".mpg", ".mpeg",
                          ".3gp", ".ts", ".m3u8", ".mpd", ".f4v"}

YOUTUBE_IMPORT_MESSAGE = (
    "YouTube videos can't be imported automatically. YouTube's terms only allow "
    "downloads through YouTube's own features, so this app never downloads from "
    "YouTube. Upload the authorised MP4, or paste the campaign's source-file link.")

PRIVATE_ADDRESS_MESSAGE = (
    "This link points to a private or local network address, which isn't allowed "
    "for safety. Use a public link.")

# Video platform pages that are not files. The message says how to get the file legitimately.
PLATFORM_PAGES = {
    "vimeo.com": "Vimeo",
    "tiktok.com": "TikTok",
    "instagram.com": "Instagram",
    "facebook.com": "Facebook",
    "fb.watch": "Facebook",
    "x.com": "X (Twitter)",
    "twitter.com": "X (Twitter)",
    "kick.com": "Kick",
    "twitch.tv": "Twitch",
    "whop.com": "Whop",
}
PLATFORM_HINTS = {
    "Twitch": "If it's your stream, download the VOD from your Twitch Creator Dashboard "
              "(Content → Video Producer → ⋮ → Download), then upload it.",
    "Vimeo": "If it's your video, use Vimeo's Download option in your video's settings, "
             "or ask the owner for the file.",
    "Whop": "Open the campaign on Whop and look for the source-file link (often Google Drive "
            "or Dropbox), then paste that link instead.",
}


class LinkError(StoreError):
    """A problem with a pasted link, explained in plain language."""

    def __init__(self, message: str, status: int = 422, **extra):
        super().__init__(status, message, **extra)


class TransientError(Exception):
    """A network hiccup worth retrying (used during downloads)."""


# ---------------------------------------------------------------- recognising links

def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def parse_link(text) -> dict:
    """Validate a pasted link and work out what kind it is. Raises LinkError."""
    raw = str(text or "").strip()
    if not raw:
        raise LinkError("Paste a link first.", 400)
    if len(raw) > 2048:
        raise LinkError("That link is too long.", 400)
    if re.search(r"\s", raw):
        raise LinkError("Paste a single link, with no spaces in it.", 400)
    if "://" not in raw:
        if re.match(r"^[\w-]+(\.[\w-]+)+(:\d+)?(/|\?|$)", raw):
            raw = "https://" + raw
        else:
            raise LinkError("That doesn't look like a web link. It should start with https://", 400)
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise LinkError("Only links starting with https:// or http:// are supported.", 400)
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise LinkError("That link is missing the website address.", 400)
    if parts.username or parts.password:
        raise LinkError("Links with a username or password inside them aren't allowed.", 400)
    try:
        parts.port
    except ValueError:
        raise LinkError("That link has an invalid port number.", 400)
    raw = urlunsplit((scheme, parts.netloc, parts.path, parts.query, ""))  # drop #fragment
    parts = urlsplit(raw)
    query = parse_qs(parts.query)

    if host in YOUTUBE_HOSTS or host in YOUTUBE_SHORT_HOSTS:
        return _parse_youtube(raw, host, parts, query)
    if host in DRIVE_HOSTS:
        return _parse_drive(raw, host, parts, query)
    if host in DROPBOX_HOSTS:
        return _parse_dropbox(raw, parts, query)
    for domain, name in PLATFORM_PAGES.items():
        if _host_matches(host, domain):
            hint = PLATFORM_HINTS.get(
                name, "Download the video from your own account, or ask the owner for the "
                      "original file, then upload it or paste a direct file link.")
            raise LinkError(f"This is a {name} page, not a video file, so it can't be "
                            f"imported. {hint}")
    return {"kind": "direct", "url": raw, "fetch_url": raw}


def _parse_youtube(raw, host, parts, query) -> dict:
    path = parts.path
    video_id = None
    if host in YOUTUBE_SHORT_HOSTS:
        video_id = path.strip("/").split("/")[0] or None
    elif path.rstrip("/") == "/watch":
        video_id = (query.get("v") or [None])[0]
    else:
        m = re.match(r"^/(shorts|live|embed|v|e)/([^/]+)", path)
        if m:
            video_id = m.group(2)
    if not video_id:
        if path.startswith("/playlist") or "list" in query:
            raise LinkError("This is a YouTube playlist link. Paste the link to one video.", 400)
        if re.match(r"^/(@|channel/|c/|user/)", path):
            raise LinkError("This is a YouTube channel link. Paste the link to one video.", 400)
        raise LinkError("Paste a link to a single YouTube video.", 400)
    if not YOUTUBE_ID_RE.match(video_id):
        raise LinkError("That YouTube link doesn't contain a valid video ID. "
                        "Copy it again with YouTube's Share button.", 400)
    return {
        "kind": "youtube",
        "url": raw,
        "video_id": video_id,
        "canonical_url": f"https://www.youtube.com/watch?v={video_id}",
        "is_short": path.startswith("/shorts/"),
        "is_live": path.startswith("/live/"),
    }


def _parse_drive(raw, host, parts, query) -> dict:
    path = parts.path
    if "/folders/" in path or path.startswith("/drive/folders"):
        raise LinkError("This is a Google Drive folder link. Open the folder, then share "
                        "and copy the link of the single video file.", 400)
    if host == "docs.google.com" and re.match(r"^/(document|spreadsheets|presentation|forms)/", path):
        raise LinkError("This is a Google Docs file, not a video. If it's the campaign brief, "
                        "add it in Step 2 instead.", 400)
    file_id = None
    m = re.match(r"^/file/d/([A-Za-z0-9_-]+)", path)
    if m:
        file_id = m.group(1)
    elif path.rstrip("/") in ("/open", "/uc", "/download") and query.get("id"):
        file_id = query["id"][0]
    if not file_id or not re.match(r"^[A-Za-z0-9_-]{10,}$", file_id):
        raise LinkError("That Google Drive link doesn't point to a single file. In Drive, "
                        "tap ⋮ on the video → Share → Copy link.", 400)
    return {"kind": "google_drive", "url": raw, "file_id": file_id,
            "fetch_url": DRIVE_DOWNLOAD_URL.format(id=file_id)}


def _parse_dropbox(raw, parts, query) -> dict:
    path = parts.path
    if path.startswith(("/scl/fo/", "/sh/")):
        raise LinkError("This is a Dropbox folder link. Open the folder and copy the link "
                        "of the single video file.", 400)
    if not path.startswith(("/s/", "/scl/fi/")):
        raise LinkError("That Dropbox link doesn't point to a shared file. In Dropbox, "
                        "tap Share → Copy link on the video.", 400)
    # Dropbox's documented way to get the file itself: set dl=1.
    q = [(k, v) for k, vs in query.items() for v in vs if k not in ("dl", "raw")]
    q.append(("dl", "1"))
    fetch = urlunsplit(("https", "www.dropbox.com", path, urlencode(q), ""))
    return {"kind": "dropbox", "url": raw, "fetch_url": fetch}


# ---------------------------------------------------------------- safe fetching

def ip_is_public(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


CONNECT_TIMEOUT = 8.0  # per address; a dead address must not eat the whole wait


def order_addresses(ips: list[str]) -> list[str]:
    """IPv4 first: many cloud machines (including Codespaces) have no IPv6 route."""
    return sorted(dict.fromkeys(ips), key=lambda ip: ":" in ip)


def _connect(ip, port, timeout):
    sock = socket.create_connection((ip, port), min(timeout, CONNECT_TIMEOUT))
    sock.settimeout(timeout)
    return sock


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = _connect(self._ip, self.port, self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._ip = ip

    def connect(self):
        sock = _connect(self._ip, self.port, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class Fetcher:
    """GET requests with checked redirects, no cookies and no credentials."""

    def __init__(self, allow_private: bool = False, timeout: float = 30.0):
        self.allow_private = allow_private
        self.timeout = timeout
        self.ssl_context = ssl.create_default_context()

    def _resolve(self, host: str, port: int) -> list[str]:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError):
            raise LinkError("Couldn't find that website. Check the link is complete and "
                            "typed correctly.", 502)
        ips = order_addresses([info[4][0] for info in infos])
        if not ips:
            raise LinkError("Couldn't find that website.", 502)
        if not self.allow_private and not all(ip_is_public(ip) for ip in ips):
            raise LinkError(PRIVATE_ADDRESS_MESSAGE, 400)
        return ips

    def open(self, url: str, headers: dict | None = None, max_redirects: int = 8):
        """Return an open HTTPResponse (caller must close it) with `.final_url` set."""
        for _ in range(max_redirects + 1):
            parts = urlsplit(url)
            scheme = parts.scheme.lower()
            if scheme not in ("http", "https"):
                raise LinkError("The link redirected to an unsupported address.", 400)
            if parts.username or parts.password:
                raise LinkError("The link redirected to an address with a password in it.", 400)
            host = parts.hostname or ""
            port = parts.port or (443 if scheme == "https" else 80)
            ips = self._resolve(host, port)
            conn, last_error = None, None
            for ip in ips[:8]:
                try:
                    if scheme == "https":
                        conn = _PinnedHTTPSConnection(host, port, ip, self.timeout, self.ssl_context)
                    else:
                        conn = _PinnedHTTPConnection(host, port, ip, self.timeout)
                    conn.connect()
                    break
                except ssl.SSLError:
                    raise LinkError("This website's security certificate isn't valid, so the "
                                    "link wasn't opened.", 502)
                except OSError as e:
                    last_error, conn = e, None
            if conn is None:
                kind = "timed out" if isinstance(last_error, TimeoutError) else str(last_error)
                raise TransientError(f"Couldn't connect to {host} ({kind})")
            target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                target += "?" + quote(parts.query, safe="/%:@!$&'()*+,;=-._~?")
            hdrs = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity",
                    **(headers or {})}
            try:
                conn.request("GET", target, headers=hdrs)
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException) as e:
                conn.close()
                raise TransientError(f"{host} stopped responding: {e}")
            location = resp.getheader("Location")
            if resp.status in (301, 302, 303, 307, 308) and location:
                resp.close()
                conn.close()
                url = urljoin(url, location.strip())
                continue
            resp.final_url = url
            resp._clipper_conn = conn
            return resp
        raise LinkError("The link redirects too many times.", 502)


def close_response(resp) -> None:
    try:
        resp.close()
    finally:
        conn = getattr(resp, "_clipper_conn", None)
        if conn is not None:
            conn.close()


# ---------------------------------------------------------------- inspecting files

def status_error(status: int, kind: str) -> LinkError:
    if status in (401, 403):
        if kind == "google_drive":
            return LinkError("This Google Drive file isn't shared publicly. In Drive, set "
                             "sharing to “Anyone with the link”, or download it and upload it "
                             "from Files.", 403)
        return LinkError("This file needs a login or permission to download. The app never "
                         "uses logins, so download it yourself and upload it from Files.", 403)
    if status == 404:
        return LinkError("Nothing was found at this link. It may be wrong, deleted or expired.", 404)
    if status == 410:
        return LinkError("This link has expired. Ask for a new one.", 410)
    if status == 416:
        return LinkError("The file at this link is empty.", 422)
    if status == 429:
        return LinkError("The website is limiting downloads right now. Try again later.", 429)
    if status >= 500:
        return LinkError(f"The website had a problem (error {status}). Try again later.", 502)
    return LinkError(f"The website answered with an unexpected error ({status}).", 502)


def _content_range_total(value: str | None):
    m = re.match(r"^bytes \d+-\d+/(\d+)$", (value or "").strip())
    return int(m.group(1)) if m else None


def total_size(resp):
    if resp.status == 206:
        return _content_range_total(resp.getheader("Content-Range"))
    length = resp.getheader("Content-Length")
    return int(length) if length and length.isdigit() else None


def _filename_from_disposition(value: str | None):
    if not value:
        return None
    m = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", value, re.I)
    if m:
        return unquote(m.group(1).strip().strip('"'))
    m = re.search(r'filename\s*=\s*"([^"]+)"', value, re.I) or \
        re.search(r"filename\s*=\s*([^;]+)", value, re.I)
    return m.group(1).strip() if m else None


def _clean_filename(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name).strip(" .")
    return name[:150] or "video"


class _HTMLScan(HTMLParser):
    """Finds forms (Google Drive's 'Download anyway' form) and visible text."""

    def __init__(self):
        super().__init__()
        self.forms, self._form, self.text = [], None, []
        self._in_name, self.name_size = 0, ""

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "form":
            self._form = {"action": a.get("action", ""), "method": a.get("method", "get").lower(),
                          "inputs": {}}
            self.forms.append(self._form)
        elif tag == "input" and self._form is not None and a.get("name"):
            self._form["inputs"][a["name"]] = a.get("value", "")
        elif tag == "span" and "uc-name-size" in a.get("class", ""):
            self._in_name = 1
        elif tag == "span" and self._in_name:
            self._in_name += 1

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None
        elif tag == "span" and self._in_name:
            self._in_name -= 1

    def handle_data(self, data):
        self.text.append(data)
        if self._in_name:
            self.name_size += data


def _drive_html(resp, html: str, after_confirm: bool) -> dict:
    final_host = (urlsplit(resp.final_url).hostname or "").lower()
    if final_host in DRIVE_LOGIN_HOSTS:
        raise status_error(403, "google_drive")
    scan = _HTMLScan()
    try:
        scan.feed(html)
    except Exception:
        pass
    text = " ".join(" ".join(scan.text).split()).lower()
    if "too many users" in text or "quota" in text:
        raise LinkError("Google Drive says too many people downloaded this file recently. "
                        "Try again later, or ask the owner for a fresh copy.", 429)
    if not after_confirm:
        for form in scan.forms:
            action = urljoin(resp.final_url, form["action"] or resp.final_url)
            host = (urlsplit(action).hostname or "").lower()
            if form["method"] == "get" and host in DRIVE_CONFIRM_HOSTS \
                    and "id" in form["inputs"] and "confirm" in form["inputs"]:
                name_size = " ".join(scan.name_size.split())
                return {
                    "needs_confirmation": True,
                    "confirmation_message": (
                        "Google Drive can't scan this file for viruses, usually because it's "
                        "large" + (f" ({name_size})" if name_size else "") + ". Only continue "
                        "if you trust where this link came from."),
                    "_confirm_url": urlunsplit(urlsplit(action)._replace(
                        query=urlencode(form["inputs"]), fragment="")),
                }
    if after_confirm:
        raise LinkError("Google Drive didn't release the file after confirmation. Open the link "
                        "in Safari, download it, and upload it from Files.", 422)
    raise LinkError("Google Drive didn't provide the file. Check it's shared as “Anyone with "
                    "the link”, or download it and upload it from Files.", 422)


def _inspect(resp, info: dict, after_confirm: bool = False) -> dict:
    kind = info["kind"]
    if resp.status not in (200, 206):
        raise status_error(resp.status, kind)
    ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
    head = resp.read(PROBE_BYTES)
    looks_html = head.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html"))
    if ctype in ("text/html", "application/xhtml+xml") or looks_html:
        if kind == "google_drive":
            html = (head + resp.read(MAX_HTML_BYTES)).decode("utf-8", "replace")
            return _drive_html(resp, html, after_confirm)
        raise LinkError("This link opens a web page, not a video file. Look for a direct "
                        "download link (it usually ends in .mp4), or download the video and "
                        "upload it from Files.", 422)

    name = _filename_from_disposition(resp.getheader("Content-Disposition"))
    if not name:
        name = unquote(urlsplit(resp.final_url).path.rsplit("/", 1)[-1])
    name = _clean_filename(name)
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext in OTHER_VIDEO_EXTENSIONS:
        raise LinkError(f"This is a {ext.lstrip('.').upper()} file. Only MP4 and MOV videos "
                        "are supported.", 415)
    if ext not in VIDEO_EXTENSIONS:
        # No usable extension: decide from the file's own header.
        ext = ".mov" if head[8:12] == b"qt  " else ".mp4"
        name = f"{name}{ext}" if name != "video" else f"video{ext}"
    if not sniff_ok("video", ext, head):
        raise LinkError("This link doesn't lead to an MP4 or MOV video file.", 415)

    size = total_size(resp)
    resumable = resp.status == 206 or \
        (resp.getheader("Accept-Ranges") or "").lower().strip() == "bytes"
    return {
        "needs_confirmation": False,
        "filename": name,
        "ext": ext,
        "size": size,
        "resumable": resumable,
        "content_type": ctype or None,
    }


def probe_file(fetcher: Fetcher, info: dict, download_anyway: bool = False) -> dict:
    """Check a non-YouTube link leads to an MP4/MOV. Reads at most ~64 KB of the file."""
    url = info["fetch_url"]
    for attempt in range(2):
        try:
            resp = fetcher.open(url, {"Range": f"bytes=0-{PROBE_BYTES - 1}"})
        except TransientError:
            raise LinkError("Couldn't connect to that website. It may be down; try again later.", 502)
        try:
            result = _inspect(resp, info, after_confirm=attempt == 1)
        except (OSError, http.client.HTTPException):
            raise LinkError("The website stopped responding while it was being checked.", 502)
        finally:
            close_response(resp)
        if not result["needs_confirmation"]:
            result["_fetch_url"] = url
            return result
        if not download_anyway:
            return result
        url = result["_confirm_url"]
    raise LinkError("Google Drive didn't release the file.", 422)  # pragma: no cover


def public_probe(result: dict) -> dict:
    return {k: v for k, v in result.items() if not k.startswith("_")}


# ---------------------------------------------------------------- YouTube (identify only)

def youtube_lookup(fetcher: Fetcher, info: dict) -> dict:
    """Identify a YouTube video with the public oEmbed endpoint. Never downloads video.

    Only a clear "not found" answer from YouTube is reported as not found. Network
    problems, timeouts, blocks, rate limits and unexpected answers keep the link saved
    as "unverified", with `lookup` explaining exactly what happened.
    """
    ref = {
        "url": info["url"],
        "canonical_url": info["canonical_url"],
        "video_id": info["video_id"],
        "is_short": info["is_short"],
        "is_live": info["is_live"],
        "title": None,
        "channel": None,
        "channel_url": None,
        "thumbnail_url": f"https://i.ytimg.com/vi/{info['video_id']}/hqdefault.jpg",
        "status": "unverified",
        "message": None,
        "lookup": None,
        "checked_at": time.time(),
    }

    def unverified(message: str, lookup: str) -> dict:
        ref.update(status="unverified", lookup=lookup,
                   message=message + " The link is saved; tap “Check again” later.")
        return ref

    try:
        resp = fetcher.open(OEMBED_URL.format(url=quote(info["canonical_url"], safe="")),
                            max_redirects=3)
    except LinkError as e:
        return unverified("Couldn't reach YouTube to check this video.", f"Network: {e.message}")
    except TransientError as e:
        text = str(e)
        if "timed out" in text:
            return unverified("YouTube didn't answer in time.", f"Network: {text}")
        return unverified("Couldn't reach YouTube to check this video.", f"Network: {text}")
    try:
        status = resp.status
        ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
        final_host = (urlsplit(resp.final_url).hostname or "").lower()
        body = resp.read(64 * 1024)
    except (TimeoutError, socket.timeout):
        return unverified("YouTube didn't answer in time.", "Network: timed out reading the answer")
    except (OSError, http.client.HTTPException) as e:
        return unverified("The connection to YouTube broke.", f"Network: {e}")
    finally:
        close_response(resp)

    where = f"YouTube oEmbed answered HTTP {status}"
    if status == 200:
        try:
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError
        except (UnicodeDecodeError, ValueError):
            hint = " from a cookie-consent page" if "consent" in final_host else ""
            return unverified(
                "YouTube sent a web page instead of the video details (in some regions this "
                "is its cookie-consent page).",
                f"{where} with {ctype or 'unknown content'}{hint}, not JSON")
        ref["title"] = str(data.get("title") or "")[:300] or None
        ref["channel"] = str(data.get("author_name") or "")[:200] or None
        channel_url = str(data.get("author_url") or "")
        if re.match(r"^https://(www\.)?youtube\.com/", channel_url):
            ref["channel_url"] = channel_url
        thumb = str(data.get("thumbnail_url") or "")
        if re.match(r"^https://i\d?\.ytimg\.com/", thumb):
            ref["thumbnail_url"] = thumb
        ref.update(status="ok", message=None, lookup=f"{where} with the video details")
        return ref
    if status in (400, 404):
        raise LinkError(
            "YouTube says it can't find this video. It may be private or deleted, or the link "
            "may be incomplete. Copy it again with YouTube's Share → Copy link.", 404,
            details=where)
    if status == 401:
        ref.update(status="restricted", lookup=where,
                   message="YouTube won't share details for this video: its owner has turned "
                           "off embedding, or the video is private.")
        return ref
    if status == 403:
        return unverified("YouTube refused the lookup. The video may not be public, or YouTube "
                          "blocked this server's request.", where)
    if status == 429:
        return unverified("YouTube is limiting requests from this server right now. Try again "
                          "in a few minutes.", where)
    if status >= 500:
        return unverified("YouTube had a temporary problem.", where)
    return unverified("YouTube gave an unexpected answer.", where)


# ---------------------------------------------------------------- campaign sources

YOUTUBE_CHANNEL_RE = re.compile(
    r"^/(?:(@[A-Za-z0-9._-]{1,100})|channel/(UC[A-Za-z0-9_-]{10,40})|(?:c|user)/([A-Za-z0-9._-]{1,100}))"
    r"(?:/(?:videos|streams|shorts|featured|live|playlists|about|community))?/?$")


def parse_source_link(text) -> dict:
    """Read a link to an approved campaign content source.

    Unlike parse_link (which is for one video to import), this also accepts YouTube
    channel links and pages on other platforms, because those can be authorised sources.
    Returns {"type", "url", "handle", "label", "video_info"}; nothing is downloaded.
    """
    raw = str(text or "").strip()
    if raw and "://" not in raw and re.match(r"^[\w-]+(\.[\w-]+)+(/|$)", raw):
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower().rstrip(".")
    if host in YOUTUBE_HOSTS and parts.scheme in ("http", "https"):
        m = YOUTUBE_CHANNEL_RE.match(parts.path)
        if m:
            handle, channel_id, legacy = m.groups()
            if handle:
                url = f"https://www.youtube.com/{handle}"
            elif channel_id:
                url = f"https://www.youtube.com/channel/{channel_id}"
            else:
                url = f"https://www.youtube.com{parts.path.rstrip('/')}"
                url = re.sub(r"/(videos|streams|shorts|featured|live|playlists|about|community)$",
                             "", url)
            return {"type": "youtube_channel", "url": url, "handle": handle,
                    "label": handle or (f"YouTube channel {channel_id}" if channel_id
                                        else f"YouTube channel {legacy}"),
                    "video_info": None}
    try:
        info = parse_link(raw)
    except LinkError:
        for domain, name in PLATFORM_PAGES.items():
            if _host_matches(host, domain) and parts.scheme in ("http", "https"):
                return {"type": "other", "url": urlunsplit(parts._replace(fragment="")),
                        "handle": None, "label": f"{name} page", "video_info": None}
        raise
    if info["kind"] == "youtube":
        return {"type": "youtube_video", "url": info["canonical_url"], "handle": None,
                "label": "YouTube video", "video_info": info}
    kind = {"google_drive": "drive", "dropbox": "dropbox"}.get(info["kind"], "website")
    label = {"drive": "Google Drive", "dropbox": "Dropbox"}.get(kind, host)
    return {"type": kind, "url": info["url"], "handle": None, "label": label, "video_info": None}


def handle_from_channel_url(url: str | None):
    """'https://www.youtube.com/@Name' → '@Name' (None if the URL has no handle)."""
    m = re.match(r"^https://(?:www\.)?youtube\.com/(@[A-Za-z0-9._-]{1,100})/?$", url or "")
    return m.group(1) if m else None
