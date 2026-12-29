"""Capture the macOS desktop or a window rectangle as a PNG image.

Uses the system ``/usr/sbin/screencapture`` utility (compatible with macOS 15+
where ``CGWindowListCreateImage`` was obsoleted) together with ImageIO /
CoreGraphics downscaling so Retina captures stay compact and coordinate mapping
remains exact.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass

from . import macos
from .geometry import Rect
from .png import parse_png_dimensions


class CaptureError(RuntimeError):
    """Raised when macOS cannot provide a usable screen image."""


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


def compute_target_size(
    source_width: int,
    source_height: int,
    max_width: int = 1600,
    max_height: int = 1200,
) -> tuple[int, int, float]:
    """Compute target image dimensions and scale (image pixels / screen points)."""

    if source_width <= 0 or source_height <= 0:
        raise CaptureError("Capture region has empty dimensions.")
    scale = min(1.0, max_width / source_width, max_height / source_height)
    target_width = max(1, int(round(source_width * scale)))
    target_height = max(1, int(round(source_height * scale)))
    actual_scale = target_width / source_width
    return target_width, target_height, actual_scale


def capture_rect(
    rect: Rect,
    max_width: int = 1600,
    max_height: int = 1200,
    include_cursor: bool = True,
) -> CapturedImage:
    """Capture a screen rectangle in Quartz logical points and encode it as PNG.

    Raises:
        CaptureError: If Screen Recording permission is missing, the session is
            locked, the region is empty, or capture fails.
    """

    if macos.is_screen_locked():
        raise CaptureError("The macOS screen is locked; cannot capture a screenshot.")
    if not macos.has_screen_capture_access():
        raise CaptureError(
            "macOS Screen Recording permission is not granted for this process. "
            "Enable it in System Settings > Privacy & Security > Screen & System Audio Recording."
        )

    virtual = macos.virtual_screen_rect()
    region = rect.clamp(virtual)
    if region.is_empty():
        raise CaptureError(
            f"Capture rectangle {rect.as_tuple()} is outside the virtual desktop "
            f"{virtual.as_tuple()}."
        )

    target_width, target_height, actual_scale = compute_target_size(
        region.width, region.height, max_width=max_width, max_height=max_height
    )

    fd, tmp_path = tempfile.mkstemp(prefix="computer-use-macos-", suffix=".png")
    os.close(fd)
    try:
        cmd = ["/usr/sbin/screencapture", "-x", "-t", "png"]
        if include_cursor:
            cmd.append("-C")
        cmd.extend(
            [
                "-R",
                f"{region.left},{region.top},{region.width},{region.height}",
                tmp_path,
            ]
        )
        proc = subprocess.run(cmd, capture_output=True, timeout=10, check=False)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", "replace").strip()
            raise CaptureError(
                f"screencapture exited with status {proc.returncode}: {stderr or 'no details'}"
            )
        with open(tmp_path, "rb") as handle:
            raw_png = handle.read()
    except subprocess.TimeoutExpired as exc:
        raise CaptureError("screencapture timed out after 10 seconds.") from exc
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    if not raw_png:
        raise CaptureError("screencapture produced an empty file.")

    raw_width, raw_height = parse_png_dimensions(raw_png)
    if raw_width != target_width or raw_height != target_height:
        png_bytes = macos.resize_png_bytes(raw_png, target_width, target_height)
    else:
        png_bytes = raw_png

    return CapturedImage(
        png=png_bytes,
        width=target_width,
        height=target_height,
        source_width=region.width,
        source_height=region.height,
        origin=(region.left, region.top),
        scale=actual_scale,
    )


def capture_window(
    rect: Rect,
    max_width: int = 1600,
    max_height: int = 1200,
    include_cursor: bool = True,
) -> CapturedImage:
    """Capture the screen area occupied by a window rectangle."""

    return capture_rect(rect, max_width, max_height, include_cursor)
