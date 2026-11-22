"""Minimal RGB PNG encoder used by the Windows screen-capture adapter.

The encoder is deliberately dependency-free so the MCP server can start with
only the Python standard library and the optional ``comtypes`` package.
"""

from __future__ import annotations

import struct
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(kind: bytes, payload: bytes) -> bytes:
    """Build one PNG chunk with its length and CRC."""

    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def encode_rgb_png(width: int, height: int, rgb: bytes) -> bytes:
    """Encode tightly packed 8-bit RGB pixels as a PNG byte string.

    Args:
        width: Image width in pixels; must be positive.
        height: Image height in pixels; must be positive.
        rgb: ``width * height * 3`` bytes in row-major RGB order.

    Returns:
        A complete 8-bit truecolor PNG file as bytes.

    Raises:
        ValueError: If the dimensions are invalid or the buffer size differs.
    """

    if width <= 0 or height <= 0:
        raise ValueError("PNG dimensions must be positive")
    expected = width * height * 3
    if len(rgb) != expected:
        raise ValueError(f"RGB buffer has {len(rgb)} bytes; expected {expected}")

    stride = width * 3
    raw = bytearray()
    for row in range(height):
        raw.append(0)  # PNG filter type 0 (None) for every scanline.
        start = row * stride
        raw.extend(rgb[start : start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _chunk(b"IEND", b"")
    )
