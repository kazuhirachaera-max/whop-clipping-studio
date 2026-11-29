"""Read an image's real format, size and transparency from its bytes (standard library only).

Used to check uploaded campaign logos. The file's own header decides the format, so a
renamed file can't pass as an image. SVG is never accepted (it can contain scripts).
"""

from __future__ import annotations

import struct

MAX_SIDE = 10_000


class ImageError(ValueError):
    pass


def _check_size(width: int, height: int) -> None:
    if not (1 <= width <= MAX_SIDE and 1 <= height <= MAX_SIDE):
        raise ImageError("The image size isn't valid.")


def _png(data: bytes) -> dict:
    if len(data) < 33:
        raise ImageError("The PNG file is incomplete.")
    pos = 8
    width = height = None
    color_type = None
    has_trns = False
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if len(body) < length:
            raise ImageError("The PNG file is incomplete.")
        if pos == 8:
            if ctype != b"IHDR" or length < 13:
                raise ImageError("The PNG file is damaged.")
            width, height = struct.unpack(">II", body[:8])
            color_type = body[9]
        elif ctype == b"tRNS":
            has_trns = True
        elif ctype in (b"IDAT", b"IEND"):
            break
        pos += 12 + length
    if width is None:
        raise ImageError("The PNG file is damaged.")
    _check_size(width, height)
    # colour types 4 (grey + alpha) and 6 (RGBA) carry alpha; tRNS adds transparency to others
    return {"format": "png", "width": width, "height": height,
            "has_alpha": color_type in (4, 6) or has_trns}


_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _jpeg(data: bytes) -> dict:
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
            pos += 1 if marker == 0xFF else 2
            continue
        if marker == 0xD9:
            break
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if marker in _SOF:
            if pos + 9 > len(data):
                break
            height, width = struct.unpack(">HH", data[pos + 5:pos + 9])
            _check_size(width, height)
            return {"format": "jpeg", "width": width, "height": height, "has_alpha": False}
        if length < 2:
            break
        pos += 2 + length
    raise ImageError("The JPEG file is damaged or incomplete.")


def _webp(data: bytes) -> dict:
    if len(data) < 30:
        raise ImageError("The WEBP file is incomplete.")
    chunk = data[12:16]
    body = data[20:]
    if chunk == b"VP8X":
        alpha = bool(body[0] & 0x10)
        width = 1 + int.from_bytes(body[4:7], "little")
        height = 1 + int.from_bytes(body[7:10], "little")
    elif chunk == b"VP8L":
        if body[0] != 0x2F:
            raise ImageError("The WEBP file is damaged.")
        bits = int.from_bytes(body[1:5], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        alpha = bool((bits >> 28) & 1)
    elif chunk == b"VP8 ":
        if body[3:6] != b"\x9d\x01\x2a":
            raise ImageError("The WEBP file is damaged.")
        width = int.from_bytes(body[6:8], "little") & 0x3FFF
        height = int.from_bytes(body[8:10], "little") & 0x3FFF
        alpha = False
    else:
        raise ImageError("This WEBP variant isn't supported.")
    _check_size(width, height)
    return {"format": "webp", "width": width, "height": height, "has_alpha": alpha}


def inspect_image(data: bytes) -> dict:
    """Return {"format", "width", "height", "has_alpha"} or raise ImageError."""
    head = data[:16]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return _png(data)
    if head.startswith(b"\xff\xd8\xff"):
        return _jpeg(data)
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return _webp(data)
    text = data[:512].lstrip().lower()
    if text.startswith((b"<svg", b"<?xml", b"<!doctype", b"<html")):
        raise ImageError("SVG and web files can't be used as logos, for safety. Use a PNG "
                         "(ideally with a transparent background), JPG or WEBP.")
    raise ImageError("This file isn't a PNG, JPG or WEBP image.")
