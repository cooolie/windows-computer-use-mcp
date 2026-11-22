"""Enumerate, resolve, format, and activate top-level Windows windows."""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass

from . import win32
from .geometry import Rect


class AppLookupError(RuntimeError):
    """Raised when a requested application window cannot be identified."""


@dataclass(frozen=True)
class WindowInfo:
    """A visible top-level window that can be targeted by the tools."""

    hwnd: int
    title: str
    class_name: str
    pid: int
    process_name: str
    process_path: str
    rect: Rect | None
    minimized: bool
    visible: bool
    tool_window: bool
    z_order: int


def _clip(text: str, limit: int = 300) -> str:
    """Bound provider-controlled window text in tool output."""

    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def foreground_hwnd() -> int:
    """Return the foreground HWND, or 0 when Windows has no foreground window."""

    hwnd = win32.user32.GetForegroundWindow()
    if not hwnd:
        return 0
    try:
        return int(hwnd)
    except (TypeError, ValueError):
        return 0


def list_windows() -> list[WindowInfo]:
    """Return visible, titled top-level windows in z-order.

    Cloaked DWM windows (for example suspended UWP applications) are excluded
    because they cannot be captured or interacted with meaningfully.
    """

    windows: list[WindowInfo] = []

    @win32.WNDENUMPROC
    def callback(hwnd: int, _lparam: int) -> bool:
        if not win32.user32.IsWindowVisible(hwnd):
            return True
        if hwnd == win32.user32.GetShellWindow():
            return True
        if win32.is_cloaked(hwnd):
            return True
        title = win32.get_window_title(hwnd)
        if not title:
            return True

        rect = win32.get_window_rect(hwnd)
        minimized = bool(win32.user32.IsIconic(hwnd))
        if rect is not None and rect.width == 0 and rect.height == 0 and not minimized:
            return True

        pid_value = wintypes.DWORD(0)
        win32.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_value))
        pid = int(pid_value.value)
        process_path = win32.get_process_image_path(pid) if pid else ""
        process_name = os.path.basename(process_path) if process_path else f"pid-{pid}"
        ex_style = win32.get_window_ex_style(hwnd)
        windows.append(
            WindowInfo(
                hwnd=int(hwnd),
                title=title,
                class_name=win32.get_window_class(hwnd),
                pid=pid,
                process_name=process_name,
                process_path=process_path,
                rect=rect,
                minimized=minimized,
                visible=True,
                tool_window=bool(ex_style & win32.WS_EX_TOOLWINDOW),
                z_order=len(windows),
            )
        )
        return True

    win32.user32.EnumWindows(callback, 0)
    return windows


def _score_window(query: str, window: WindowInfo, foreground: int) -> int:
    """Return a relevance score for one window; zero means no match."""

    lowered = query.lower()
    title = window.title.lower()
    process = window.process_name.lower()
    stem = process[:-4] if process.endswith(".exe") else process
    path = window.process_path.lower()

    query_hwnd: int | None = None
    try:
        if lowered.startswith("0x"):
            query_hwnd = int(lowered, 16)
        elif lowered.isdigit():
            query_hwnd = int(lowered, 10)
    except ValueError:
        query_hwnd = None

    if query_hwnd is not None and query_hwnd == window.hwnd:
        score = 1000
    elif lowered in {process, stem}:
        score = 900
    elif lowered == title:
        score = 850
    elif title.startswith(lowered):
        score = 750
    elif lowered in title:
        score = 650
    elif lowered in process:
        score = 600
    elif lowered in path:
        score = 500
    else:
        return 0

    if window.hwnd == foreground:
        score += 40
    score += max(0, 30 - window.z_order // 10)
    if window.tool_window:
        score -= 60
    if window.minimized:
        score -= 5
    return score


def resolve_window(query: str | int, windows: list[WindowInfo] | None = None) -> WindowInfo:
    """Resolve an app name, window title, or hwnd to one visible window.

    Matching is case-insensitive and prefers exact process names, then exact
    titles, then substrings.  The current foreground window breaks near ties.
    """

    query_text = str(query).strip()
    if not query_text:
        raise AppLookupError("An application name, window title, or hwnd is required.")

    candidates = windows if windows is not None else list_windows()
    if not candidates:
        raise AppLookupError("No visible top-level windows are available.")

    foreground = foreground_hwnd()
    scored = [
        (_score_window(query_text, window, foreground), window) for window in candidates
    ]
    matches = [(score, window) for score, window in scored if score > 0]
    if not matches:
        raise AppLookupError(
            f"No visible window matched {query_text!r}. "
            "Call list_apps to inspect process names and window titles."
        )

    matches.sort(key=lambda item: (-item[0], item[1].z_order))
    return matches[0][1]


def foreground_window() -> WindowInfo | None:
    """Return metadata for the current foreground window, when resolvable."""

    hwnd = foreground_hwnd()
    if not hwnd:
        return None
    for window in list_windows():
        if window.hwnd == hwnd:
            return window
    return None


def activate_window(window: WindowInfo) -> bool:
    """Bring a window to the foreground and wait briefly for it to settle.

    ``SetForegroundWindow`` is subject to the foreground lock.  The fallback
    temporarily attaches to the current foreground thread, which is the
    standard user-mode workaround.
    """

    hwnd = window.hwnd
    if win32.user32.IsHungAppWindow(hwnd):
        return False
    foreground_before = foreground_hwnd()
    if foreground_before and win32.user32.IsHungAppWindow(foreground_before):
        return False

    def show_async(command: int) -> None:
        # ShowWindow can block when the target thread is not pumping messages;
        # the async variant cannot.  Fall back for API hosters without it.
        try:
            win32.user32.ShowWindowAsync(hwnd, command)
        except (AttributeError, OSError):
            win32.user32.ShowWindow(hwnd, command)

    if win32.user32.IsIconic(hwnd):
        show_async(win32.SW_RESTORE)
    show_async(win32.SW_SHOW)

    restore_deadline = time.monotonic() + 0.6
    while win32.user32.IsIconic(hwnd) and time.monotonic() < restore_deadline:
        time.sleep(0.02)

    if win32.user32.SetForegroundWindow(hwnd):
        win32.user32.BringWindowToTop(hwnd)
        foreground_deadline = time.monotonic() + 0.6
        while (
            foreground_hwnd() != hwnd
            and time.monotonic() < foreground_deadline
        ):
            time.sleep(0.02)
        if foreground_hwnd() == hwnd:
            return True

    foreground = foreground_hwnd()
    current_thread = int(win32.kernel32.GetCurrentThreadId())
    foreground_thread = (
        int(win32.user32.GetWindowThreadProcessId(foreground, None)) if foreground else 0
    )
    target_thread = int(win32.user32.GetWindowThreadProcessId(hwnd, None))
    attached: list[int] = []

    for thread in (foreground_thread, target_thread):
        if thread and thread != current_thread:
            if win32.user32.AttachThreadInput(current_thread, thread, True):
                attached.append(thread)
    try:
        win32.user32.BringWindowToTop(hwnd)
        win32.user32.SetForegroundWindow(hwnd)
    finally:
        for thread in attached:
            win32.user32.AttachThreadInput(current_thread, thread, False)

    attach_deadline = time.monotonic() + 0.6
    while (
        foreground_hwnd() != hwnd
        and time.monotonic() < attach_deadline
    ):
        time.sleep(0.02)
    return foreground_hwnd() == hwnd


def format_window_list(
    windows: list[WindowInfo], filter_text: str = "", limit: int = 300
) -> str:
    """Format windows as a compact text table for an MCP tool result."""

    lowered = filter_text.strip().lower()
    if lowered:
        windows = [
            window
            for window in windows
            if lowered in window.title.lower()
            or lowered in window.process_name.lower()
            or lowered in window.class_name.lower()
        ]

    omitted = max(0, len(windows) - limit)
    if omitted:
        windows = windows[:limit]

    screen = win32.virtual_screen_rect()
    lines = [
        f"screen={screen.width}x{screen.height} virtual_origin=({screen.left},{screen.top}) "
        f"windows={len(windows)}"
    ]
    for window in windows:
        rect = window.rect
        rect_text = (
            f"({rect.left},{rect.top},{rect.width}x{rect.height})" if rect else "unknown"
        )
        lines.append(
            f"hwnd=0x{window.hwnd:X} pid={window.pid} process={_clip(window.process_name, 120)} "
            f"title={_clip(window.title)!r} class={_clip(window.class_name, 120)!r} rect={rect_text} "
            f"minimized={'yes' if window.minimized else 'no'} "
            f"tool={'yes' if window.tool_window else 'no'}"
        )
    if omitted:
        lines.append(f"... {omitted} more windows omitted; use filter to narrow the list.")
    return "\n".join(lines)


def format_window_brief(window: WindowInfo) -> str:
    """Format the identifying fields used at the top of an app state."""

    rect = window.rect
    rect_text = f"({rect.left},{rect.top},{rect.width}x{rect.height})" if rect else "unknown"
    return (
        f"app={_clip(window.process_name, 120)} pid={window.pid} hwnd=0x{window.hwnd:X} "
        f"title={_clip(window.title)!r} class={_clip(window.class_name, 120)!r} rect={rect_text} "
        f"minimized={'yes' if window.minimized else 'no'}"
    )
