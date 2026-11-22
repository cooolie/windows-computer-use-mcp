"""Capture the Windows desktop or a window rectangle as a PNG image."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

from . import win32
from .geometry import Rect
from .png import encode_rgb_png


class CaptureError(RuntimeError):
    """Raised when Windows cannot provide a usable screen image."""


@dataclass(frozen=True)
class CapturedImage:
    """A PNG screenshot plus the coordinate mapping used to produce it."""

    png: bytes
    width: int
    height: int
    source_width: int
    source_height: int
    origin: tuple[int, int]
    scale: float


def _draw_cursor(device_context: int, region: Rect) -> None:
    """Draw the current cursor into a capture when it is inside the region."""

    info = win32.CURSORINFO()
    info.cbSize = ctypes.sizeof(win32.CURSORINFO)
    if not win32.user32.GetCursorInfo(ctypes.byref(info)):
        return
    if not (info.flags & win32.CURSOR_SHOWING):
        return
    hotspot_x = 0
    hotspot_y = 0
    icon_info = win32.ICONINFO()
    if win32.user32.GetIconInfo(info.hCursor, ctypes.byref(icon_info)):
        hotspot_x = int(icon_info.xHotspot)
        hotspot_y = int(icon_info.yHotspot)
        if icon_info.hbmMask:
            win32.gdi32.DeleteObject(icon_info.hbmMask)
        if icon_info.hbmColor:
            win32.gdi32.DeleteObject(icon_info.hbmColor)

    x = int(info.ptScreenPos.x) - region.left - hotspot_x
    y = int(info.ptScreenPos.y) - region.top - hotspot_y
    if 0 <= x < region.width and 0 <= y < region.height:
        win32.user32.DrawIconEx(
            device_context,
            x,
            y,
            info.hCursor,
            0,
            0,
            0,
            None,
            win32.DI_NORMAL,
        )


def bgra_to_rgb(bgra: bytes, width: int, height: int) -> bytes:
    """Convert a 32-bit BGRA DIB buffer to tightly packed RGB bytes."""

    expected = width * height * 4
    if len(bgra) != expected:
        raise ValueError(f"BGRA buffer has {len(bgra)} bytes; expected {expected}")
    rgb = bytearray(width * height * 3)
    for row in range(height):
        source = row * width * 4
        destination = row * width * 3
        # GetDIBits with BI_RGB returns B,G,R,0; PNG wants R,G,B.
        rgb[destination : destination + width * 3 : 3] = bgra[
            source + 2 : source + width * 4 : 4
        ]
        rgb[destination + 1 : destination + width * 3 : 3] = bgra[
            source + 1 : source + width * 4 : 4
        ]
        rgb[destination + 2 : destination + width * 3 : 3] = bgra[
            source : source + width * 4 : 4
        ]
    return bytes(rgb)


def _read_bitmap_rgb(device_context: int, bitmap: int, width: int, height: int) -> bytes:
    """Read a 32-bit top-down DIB and return tightly packed RGB bytes."""

    info = win32.BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(win32.BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -height  # Negative height requests top-down rows.
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = win32.BI_RGB

    buffer = ctypes.create_string_buffer(width * height * 4)
    copied = win32.gdi32.GetDIBits(
        device_context,
        bitmap,
        0,
        height,
        buffer,
        ctypes.byref(info),
        win32.DIB_RGB_COLORS,
    )
    if copied != height:
        win32.raise_last_error("GetDIBits")

    return bgra_to_rgb(buffer.raw, width, height)


def capture_rect(
    rect: Rect,
    max_width: int = 1600,
    max_height: int = 1200,
    include_cursor: bool = True,
) -> CapturedImage:
    """Capture a screen rectangle and encode it as PNG.

    The rectangle is clamped to the virtual desktop.  Large captures are
    scaled down with GDI's ``HALFTONE`` mode so a multi-monitor screenshot does
    not produce an unbounded MCP image payload.

    Raises:
        CaptureError: If the region is empty or GDI fails.
    """

    virtual = win32.virtual_screen_rect()
    region = rect.clamp(virtual)
    if region.is_empty():
        raise CaptureError(
            f"Capture rectangle {rect.as_tuple()} is outside the virtual desktop "
            f"{virtual.as_tuple()}."
        )

    width, height = region.width, region.height
    scale = min(1.0, max_width / width, max_height / height)
    target_width = max(1, int(round(width * scale)))
    target_height = max(1, int(round(height * scale)))

    screen_dc = win32.user32.GetDC(0)
    if not screen_dc:
        win32.raise_last_error("GetDC")

    source_dc = None
    source_bitmap = None
    source_old = None
    scaled_dc = None
    scaled_bitmap = None
    scaled_old = None
    try:
        source_dc = win32.gdi32.CreateCompatibleDC(screen_dc)
        if not source_dc:
            win32.raise_last_error("CreateCompatibleDC")
        source_bitmap = win32.gdi32.CreateCompatibleBitmap(screen_dc, width, height)
        if not source_bitmap:
            win32.raise_last_error("CreateCompatibleBitmap")
        source_old = win32.gdi32.SelectObject(source_dc, source_bitmap)
        if not win32.gdi32.BitBlt(
            source_dc,
            0,
            0,
            width,
            height,
            screen_dc,
            region.left,
            region.top,
            win32.SRCCOPY | win32.CAPTUREBLT,
        ):
            win32.raise_last_error("BitBlt")

        if include_cursor:
            _draw_cursor(source_dc, region)

        if scale < 1.0:
            scaled_dc = win32.gdi32.CreateCompatibleDC(screen_dc)
            if not scaled_dc:
                win32.raise_last_error("CreateCompatibleDC")
            scaled_bitmap = win32.gdi32.CreateCompatibleBitmap(
                screen_dc, target_width, target_height
            )
            if not scaled_bitmap:
                win32.raise_last_error("CreateCompatibleBitmap")
            scaled_old = win32.gdi32.SelectObject(scaled_dc, scaled_bitmap)
            win32.gdi32.SetStretchBltMode(scaled_dc, win32.HALFTONE)
            win32.gdi32.SetBrushOrgEx(scaled_dc, 0, 0, None)
            if not win32.gdi32.StretchBlt(
                scaled_dc,
                0,
                0,
                target_width,
                target_height,
                source_dc,
                0,
                0,
                width,
                height,
                win32.SRCCOPY,
            ):
                win32.raise_last_error("StretchBlt")

        if scale < 1.0:
            win32.gdi32.SelectObject(scaled_dc, scaled_old)
            scaled_old = None
            rgb = _read_bitmap_rgb(scaled_dc, scaled_bitmap, target_width, target_height)
        else:
            win32.gdi32.SelectObject(source_dc, source_old)
            source_old = None
            rgb = _read_bitmap_rgb(source_dc, source_bitmap, width, height)

        return CapturedImage(
            png=encode_rgb_png(target_width, target_height, rgb),
            width=target_width,
            height=target_height,
            source_width=width,
            source_height=height,
            origin=(region.left, region.top),
            scale=scale,
        )
    finally:
        if source_dc is not None:
            if source_old is not None:
                win32.gdi32.SelectObject(source_dc, source_old)
            if source_bitmap is not None:
                win32.gdi32.DeleteObject(source_bitmap)
            win32.gdi32.DeleteDC(source_dc)
        if scaled_dc is not None:
            if scaled_old is not None:
                win32.gdi32.SelectObject(scaled_dc, scaled_old)
            if scaled_bitmap is not None:
                win32.gdi32.DeleteObject(scaled_bitmap)
            win32.gdi32.DeleteDC(scaled_dc)
        win32.user32.ReleaseDC(0, screen_dc)


def capture_window(
    rect: Rect,
    max_width: int = 1600,
    max_height: int = 1200,
    include_cursor: bool = True,
) -> CapturedImage:
    """Capture the screen area occupied by a window rectangle."""

    return capture_rect(rect, max_width, max_height, include_cursor)
