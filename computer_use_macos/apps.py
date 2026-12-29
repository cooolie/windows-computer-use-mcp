"""Enumerate, resolve, format, and activate top-level macOS windows."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

from . import macos
from .geometry import Rect


class AppLookupError(RuntimeError):
    """Raised when a requested application window cannot be identified."""


@dataclass(frozen=True)
class WindowInfo:
    """A visible or minimized top-level window that can be targeted by the tools."""

    window_id: int
    title: str
    bundle_id: str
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


def frontmost_pid() -> int:
    """Return the PID of the frontmost macOS application, or 0."""

    try:
        return macos.frontmost_pid()
    except OSError:
        return 0


def _ax_window_titles_and_minimized(
    pids: list[int],
) -> tuple[dict[int, str], list[dict[str, object]]]:
    """Read AX window titles and discover minimized windows for regular apps."""

    titles_by_wid: dict[int, str] = {}
    minimized_windows: list[dict[str, object]] = []
    if not macos.is_accessibility_trusted():
        return titles_by_wid, minimized_windows

    for pid in pids:
        try:
            app_ref = macos.ax_create_application(pid, timeout_seconds=0.5)
        except OSError:
            continue
        try:
            err, wins_ref = macos.ax_copy_attribute(app_ref, "AXWindows")
            if err != macos.kAXErrorSuccess or not wins_ref:
                continue
            try:
                for win_ref in macos.cf_array_elements(wins_ref):
                    wid = macos.ax_get_window_id(win_ref)
                    t_err, t_ref = macos.ax_copy_attribute(win_ref, "AXTitle")
                    title = ""
                    if t_err == macos.kAXErrorSuccess and t_ref:
                        try:
                            title = macos.cf_to_str(t_ref)
                        finally:
                            macos.cf_release(t_ref)
                    if wid and title:
                        titles_by_wid[wid] = title

                    m_err, m_ref = macos.ax_copy_attribute(win_ref, "AXMinimized")
                    is_min = False
                    if m_err == macos.kAXErrorSuccess and m_ref:
                        try:
                            is_min = macos.cf_to_bool(m_ref, False)
                        finally:
                            macos.cf_release(m_ref)
                    if is_min:
                        rect = _read_ax_window_rect(win_ref)
                        minimized_windows.append(
                            {
                                "window_id": wid,
                                "pid": pid,
                                "title": title,
                                "rect": rect,
                            }
                        )
            finally:
                macos.cf_release(wins_ref)
        finally:
            macos.cf_release(app_ref)
    return titles_by_wid, minimized_windows


def _read_ax_window_rect(win_ref: int) -> Rect | None:
    """Read ``AXPosition`` and ``AXSize`` for an AX window element."""

    p_err, p_ref = macos.ax_copy_attribute(win_ref, "AXPosition")
    s_err, s_ref = macos.ax_copy_attribute(win_ref, "AXSize")
    pos = None
    size = None
    try:
        if p_err == macos.kAXErrorSuccess and p_ref:
            pos = macos.ax_value_get_point(p_ref)
        if s_err == macos.kAXErrorSuccess and s_ref:
            size = macos.ax_value_get_size(s_ref)
    finally:
        macos.cf_release(p_ref)
        macos.cf_release(s_ref)
    if pos is None or size is None:
        return None
    left = int(round(pos[0]))
    top = int(round(pos[1]))
    right = int(round(pos[0] + size[0]))
    bottom = int(round(pos[1] + size[1]))
    return Rect(left, top, right, bottom)


def list_windows() -> list[WindowInfo]:
    """Return visible and minimized top-level macOS windows in z-order."""

    cg_windows = macos.list_cg_windows(on_screen_only=True)
    regular_pids = set(macos.regular_app_pids())

    pid_cache: dict[int, tuple[str, str, str]] = {}

    def app_meta(pid: int, fallback_owner: str) -> tuple[str, str, str]:
        cached = pid_cache.get(pid)
        if cached is not None:
            return cached
        loc_name, bundle_id = macos.running_app_info(pid)
        proc_path = macos.get_process_path(pid)
        proc_name = loc_name or fallback_owner or (
            os.path.basename(proc_path) if proc_path else f"pid-{pid}"
        )
        meta = (proc_name, bundle_id, proc_path)
        pid_cache[pid] = meta
        return meta

    # Identify PIDs that might need AX title fallback or minimized discovery.
    probe_pids = sorted(regular_pids)
    ax_titles, minimized_entries = _ax_window_titles_and_minimized(probe_pids)

    windows: list[WindowInfo] = []
    seen_wids: set[int] = set()

    for entry in cg_windows:
        layer = entry["layer"]
        if layer != 0:
            continue
        if entry["alpha"] <= 0.0:
            continue
        rect: Rect | None = entry["rect"]
        if rect is None or rect.width <= 1 or rect.height <= 1:
            continue

        pid = int(entry["pid"])
        wid = int(entry["window_id"])
        owner = str(entry["owner"] or "")
        if owner in {"Window Server", "WindowManager", "Dock"}:
            continue

        proc_name, bundle_id, proc_path = app_meta(pid, owner)
        title = str(entry["title"] or "") or ax_titles.get(wid, "")

        # Skip untitled tiny helper windows unless they belong to a regular app
        # with a reasonable surface size (e.g., when Screen Recording is off so
        # kCGWindowName is redacted).
        if not title:
            if pid not in regular_pids or rect.width < 50 or rect.height < 50:
                continue

        seen_wids.add(wid)
        windows.append(
            WindowInfo(
                window_id=wid,
                title=title,
                bundle_id=bundle_id,
                pid=pid,
                process_name=proc_name,
                process_path=proc_path,
                rect=rect,
                minimized=False,
                visible=True,
                tool_window=False,
                z_order=len(windows),
            )
        )

    for item in minimized_entries:
        wid = int(item["window_id"])  # type: ignore[arg-type]
        if wid and wid in seen_wids:
            continue
        pid = int(item["pid"])  # type: ignore[arg-type]
        proc_name, bundle_id, proc_path = app_meta(pid, "")
        title = str(item["title"] or "")
        rect = item["rect"]  # type: ignore[assignment]
        windows.append(
            WindowInfo(
                window_id=wid,
                title=title,
                bundle_id=bundle_id,
                pid=pid,
                process_name=proc_name,
                process_path=proc_path,
                rect=rect,
                minimized=True,
                visible=False,
                tool_window=False,
                z_order=len(windows),
            )
        )

    return windows


def _score_window(query: str, window: WindowInfo, active_pid: int) -> int:
    """Return a relevance score for one window; zero means no match."""

    lowered = query.lower()
    title = window.title.lower()
    process = window.process_name.lower()
    stem = process[:-4] if process.endswith(".app") else process
    bundle = window.bundle_id.lower()
    path = window.process_path.lower()

    query_wid: int | None = None
    try:
        if lowered.startswith("0x"):
            query_wid = int(lowered, 16)
        elif lowered.isdigit():
            query_wid = int(lowered, 10)
    except ValueError:
        query_wid = None

    if query_wid is not None and query_wid != 0 and query_wid == window.window_id:
        score = 1000
    elif lowered in {process, stem} or (bundle and lowered == bundle):
        score = 900
    elif title and lowered == title:
        score = 850
    elif title and title.startswith(lowered):
        score = 750
    elif title and lowered in title:
        score = 650
    elif lowered in process or (bundle and lowered in bundle):
        score = 600
    elif path and lowered in path:
        score = 500
    else:
        return 0

    if active_pid and window.pid == active_pid:
        score += 40
    score += max(0, 30 - window.z_order // 10)
    if window.tool_window:
        score -= 60
    if window.minimized:
        score -= 10
    return score


def resolve_window(
    query: str | int, windows: list[WindowInfo] | None = None
) -> WindowInfo:
    """Resolve an app name, bundle ID, window title, or window ID to one window.

    Matching is case-insensitive and prefers exact window IDs, then exact app
    or bundle names, then exact titles, then substrings.
    """

    query_text = str(query).strip()
    if not query_text:
        raise AppLookupError(
            "An application name, bundle ID, window title, or window ID is required."
        )

    candidates = windows if windows is not None else list_windows()
    if not candidates:
        raise AppLookupError("No visible top-level windows are available.")

    active_pid = frontmost_pid()
    scored = [
        (_score_window(query_text, window, active_pid), window)
        for window in candidates
    ]
    matches = [(score, window) for score, window in scored if score > 0]
    if not matches:
        raise AppLookupError(
            f"No visible window matched {query_text!r}. "
            "Call list_apps to inspect running applications and window titles."
        )

    matches.sort(key=lambda item: (-item[0], item[1].z_order))
    return matches[0][1]


def foreground_window() -> WindowInfo | None:
    """Return metadata for the frontmost window of the active application."""

    active_pid = frontmost_pid()
    if not active_pid:
        return None
    windows = list_windows()
    for window in windows:
        if window.pid == active_pid and not window.minimized:
            return window
    for window in windows:
        if window.pid == active_pid:
            return window
    return None


def _find_ax_window(window: WindowInfo) -> int:
    """Return a retained ``AXUIElementRef`` for *window*, or 0 if not found."""

    if not macos.is_accessibility_trusted():
        return 0
    try:
        app_ref = macos.ax_create_application(window.pid, timeout_seconds=1.5)
    except OSError:
        return 0
    try:
        err, wins_ref = macos.ax_copy_attribute(app_ref, "AXWindows")
        if err != macos.kAXErrorSuccess or not wins_ref:
            return 0
        fallback = 0
        try:
            for win_ref in macos.cf_array_elements(wins_ref):
                wid = macos.ax_get_window_id(win_ref)
                if window.window_id and wid == window.window_id:
                    return macos.cf_retain(win_ref)
                if not fallback and window.title:
                    t_err, t_ref = macos.ax_copy_attribute(win_ref, "AXTitle")
                    title = ""
                    if t_err == macos.kAXErrorSuccess and t_ref:
                        try:
                            title = macos.cf_to_str(t_ref)
                        finally:
                            macos.cf_release(t_ref)
                    if title == window.title:
                        fallback = win_ref
            if fallback:
                return macos.cf_retain(fallback)
        finally:
            macos.cf_release(wins_ref)
    finally:
        macos.cf_release(app_ref)
    return 0


def is_window_frontmost(window: WindowInfo) -> bool:
    """Return True if *window*'s application is frontmost and window is on top."""

    if frontmost_pid() != window.pid:
        return False
    if window.minimized:
        return False
    for entry in macos.list_cg_windows(on_screen_only=True):
        if entry["layer"] != 0 or entry["alpha"] <= 0.0:
            continue
        if entry["owner"] in {"Window Server", "WindowManager", "Dock"}:
            continue
        rect: Rect | None = entry["rect"]
        if rect is None or rect.width <= 1 or rect.height <= 1:
            continue
        if int(entry["pid"]) == window.pid:
            if not window.window_id or int(entry["window_id"]) == window.window_id:
                return True
            return False
    return True


def refresh_window(window: WindowInfo) -> WindowInfo:
    """Re-read the latest bounds and minimized state of *window*."""

    rect = window.rect
    minimized = window.minimized
    found_onscreen = False
    for entry in macos.list_cg_windows(on_screen_only=True):
        if window.window_id and int(entry["window_id"]) == window.window_id:
            rect = entry["rect"]
            minimized = False
            found_onscreen = True
            break

    if not found_onscreen:
        ax_win = _find_ax_window(window)
        if ax_win:
            try:
                m_err, m_ref = macos.ax_copy_attribute(ax_win, "AXMinimized")
                if m_err == macos.kAXErrorSuccess and m_ref:
                    try:
                        minimized = macos.cf_to_bool(m_ref, minimized)
                    finally:
                        macos.cf_release(m_ref)
                ax_rect = _read_ax_window_rect(ax_win)
                if ax_rect is not None:
                    rect = ax_rect
            finally:
                macos.cf_release(ax_win)

    return WindowInfo(
        window_id=window.window_id,
        title=window.title,
        bundle_id=window.bundle_id,
        pid=window.pid,
        process_name=window.process_name,
        process_path=window.process_path,
        rect=rect,
        minimized=minimized,
        visible=not minimized,
        tool_window=window.tool_window,
        z_order=window.z_order,
    )


def activate_window(window: WindowInfo) -> bool:
    """Restore (if minimized), raise, and activate *window*."""

    if macos.is_screen_locked():
        return False

    ax_win = _find_ax_window(window)
    try:
        if ax_win:
            m_err, m_ref = macos.ax_copy_attribute(ax_win, "AXMinimized")
            is_min = False
            if m_err == macos.kAXErrorSuccess and m_ref:
                try:
                    is_min = macos.cf_to_bool(m_ref, False)
                finally:
                    macos.cf_release(m_ref)
            if is_min:
                macos.ax_set_bool_attribute(ax_win, "AXMinimized", False)
                restore_deadline = time.monotonic() + 0.8
                while time.monotonic() < restore_deadline:
                    c_err, c_ref = macos.ax_copy_attribute(ax_win, "AXMinimized")
                    still_min = False
                    if c_err == macos.kAXErrorSuccess and c_ref:
                        try:
                            still_min = macos.cf_to_bool(c_ref, False)
                        finally:
                            macos.cf_release(c_ref)
                    if not still_min:
                        if not window.window_id or any(
                            int(e["window_id"]) == window.window_id
                            for e in macos.list_cg_windows(on_screen_only=True)
                        ):
                            break
                    macos.pump_run_loop(0.03)
            macos.ax_set_bool_attribute(ax_win, "AXMain", True)
            macos.ax_perform_action(ax_win, "AXRaise")
    finally:
        macos.cf_release(ax_win)

    macos.activate_pid(window.pid)
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        if frontmost_pid() == window.pid:
            # Give the WindowServer a brief moment to settle z-order after raise.
            if ax_win := _find_ax_window(window):
                try:
                    macos.ax_perform_action(ax_win, "AXRaise")
                finally:
                    macos.cf_release(ax_win)
            return True
        macos.pump_run_loop(0.02)
    return frontmost_pid() == window.pid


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
            or lowered in window.bundle_id.lower()
        ]

    omitted = max(0, len(windows) - limit)
    if omitted:
        windows = windows[:limit]

    screen = macos.virtual_screen_rect()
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
            f"wid={window.window_id} (0x{window.window_id:X}) pid={window.pid} "
            f"process={_clip(window.process_name, 120)!r} "
            f"bundle={_clip(window.bundle_id, 120)!r} "
            f"title={_clip(window.title)!r} rect={rect_text} "
            f"minimized={'yes' if window.minimized else 'no'}"
        )
    if omitted:
        lines.append(f"... {omitted} more windows omitted; use filter to narrow the list.")
    return "\n".join(lines)


def format_window_brief(window: WindowInfo) -> str:
    """Format the identifying fields used at the top of an app state."""

    rect = window.rect
    rect_text = f"({rect.left},{rect.top},{rect.width}x{rect.height})" if rect else "unknown"
    return (
        f"app={_clip(window.process_name, 120)!r} pid={window.pid} "
        f"wid={window.window_id} (0x{window.window_id:X}) "
        f"bundle={_clip(window.bundle_id, 120)!r} "
        f"title={_clip(window.title)!r} rect={rect_text} "
        f"minimized={'yes' if window.minimized else 'no'}"
    )
