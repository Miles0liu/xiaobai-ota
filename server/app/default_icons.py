"""Pure-Python fallback PNG icons (57x57 and 512x512) for Apple OTA manifests."""

from __future__ import annotations

import functools
import struct
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _generate_icon_png(size: int) -> bytes:
    """Generate a clean iOS-friendly solid-gradient PNG icon with a centered emblem."""
    raw_rows = bytearray()
    cx = size / 2.0
    cy = size / 2.0
    outer_r = size * 0.34
    inner_r = size * 0.14

    for y in range(size):
        raw_rows.append(0)  # PNG filter type 0 (None)
        ty = y / max(1, size - 1)
        bg_r = int(28 + ty * 20)
        bg_g = int(112 + ty * 48)
        bg_b = int(224 - ty * 28)
        for x in range(size):
            dx = x - cx
            dy = y - cy
            dist_sq = dx * dx + dy * dy
            if inner_r * inner_r <= dist_sq <= outer_r * outer_r:
                # White ring emblem
                raw_rows.extend((245, 249, 255))
            else:
                raw_rows.extend((bg_r, bg_g, bg_b))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit RGB
    idat = zlib.compress(bytes(raw_rows), level=6)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


@functools.lru_cache(maxsize=4)
def get_default_icon_png(size: int) -> bytes:
    if size not in (57, 512):
        raise ValueError(f"Unsupported icon size: {size}")
    return _generate_icon_png(size)


def is_valid_png(data: bytes) -> bool:
    return len(data) >= 24 and data.startswith(PNG_SIGNATURE)
