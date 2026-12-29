"""Inject keyboard and mouse input into the macOS desktop via CoreGraphics CGEvents."""

from __future__ import annotations

import time

from . import macos
from .keys import (
    KEY_ALIASES,
    MODIFIER_FLAG_MAP,
    modifier_flags,
    parse_key_combo,
)


class InputError(RuntimeError):
    """Raised when macOS rejects or cannot deliver a synthetic input event."""


def _ensure_input_allowed() -> None:
    """Refuse input when the screen is locked or Accessibility/PostEvent access is missing."""

    if macos.is_screen_locked():
        raise InputError("The macOS screen is locked; refusing synthetic input.")
    if not macos.has_post_event_access() or not macos.is_accessibility_trusted():
        raise InputError(
            "macOS Accessibility / input-posting permission is not granted for this process. "
            "Enable it in System Settings > Privacy & Security > Accessibility."
        )


def _validate_point(point: tuple[int, int]) -> tuple[int, int]:
    """Validate that a Quartz screen point lies inside an active display."""

    x, y = int(point[0]), int(point[1])
    if not macos.point_in_displays(x, y):
        virtual = macos.virtual_screen_rect()
        raise InputError(
            f"Point ({x}, {y}) is outside the active displays "
            f"({virtual.left},{virtual.top})-({virtual.right},{virtual.bottom}); "
            "coordinates must be absolute Quartz screen points."
        )
    return x, y


def verify_cursor(x: int, y: int, tolerance: int = 2) -> None:
    """Ensure the cursor actually reached a requested screen point."""

    deadline = time.monotonic() + 0.3
    actual_x, actual_y = macos.cursor_position()
    while time.monotonic() < deadline:
        if abs(actual_x - x) <= tolerance and abs(actual_y - y) <= tolerance:
            return
        time.sleep(0.01)
        actual_x, actual_y = macos.cursor_position()
    raise InputError(
        f"The cursor did not reach ({x}, {y}); it ended at ({actual_x}, {actual_y}). "
        "Another application may be capturing or blocking the mouse, or Accessibility "
        "permission may be missing."
    )


def move_mouse(x: int, y: int) -> None:
    """Move the cursor to an absolute Quartz screen coordinate and verify it."""

    _ensure_input_allowed()
    px, py = _validate_point((x, y))
    try:
        macos.post_mouse_event(macos.kCGEventMouseMoved, px, py)
    except OSError as exc:
        raise InputError(f"Failed to move mouse to ({px}, {py}): {exc}") from exc
    verify_cursor(px, py)


def _button_events(button: str) -> tuple[int, int, int]:
    """Return ``(down_type, up_type, cg_button)`` for a mouse button name."""

    mapping = {
        "left": (
            macos.kCGEventLeftMouseDown,
            macos.kCGEventLeftMouseUp,
            macos.kCGMouseButtonLeft,
        ),
        "right": (
            macos.kCGEventRightMouseDown,
            macos.kCGEventRightMouseUp,
            macos.kCGMouseButtonRight,
        ),
        "middle": (
            macos.kCGEventOtherMouseDown,
            macos.kCGEventOtherMouseUp,
            macos.kCGMouseButtonCenter,
        ),
    }
    try:
        return mapping[button]
    except KeyError as exc:
        raise InputError(f"Unsupported mouse button: {button!r}") from exc


def click(
    x: int,
    y: int,
    button: str = "left",
    count: int = 1,
    modifiers: tuple[int, ...] = (),
) -> None:
    """Move to a coordinate and click, optionally holding modifier keys."""

    down_type, up_type, cg_button = _button_events(button)
    move_mouse(x, y)
    pressed: list[int] = []
    held_flags = 0
    try:
        for key in modifiers:
            held_flags |= MODIFIER_FLAG_MAP.get(key, 0)
            pressed.append(key)
            macos.post_key_event(key, True, flags=held_flags)
        for click_index in range(1, max(1, count) + 1):
            macos.post_mouse_event(
                down_type,
                x,
                y,
                button=cg_button,
                click_state=click_index,
                flags=held_flags,
            )
            macos.post_mouse_event(
                up_type,
                x,
                y,
                button=cg_button,
                click_state=click_index,
                flags=held_flags,
            )
            if click_index < count:
                time.sleep(0.03)
    except OSError as exc:
        raise InputError(f"Mouse click failed: {exc}") from exc
    finally:
        for key in reversed(pressed):
            held_flags &= ~MODIFIER_FLAG_MAP.get(key, 0)
            try:
                macos.post_key_event(key, False, flags=held_flags)
            except Exception:
                pass


def scroll(x: int, y: int, direction: str = "down", amount: int = 3) -> None:
    """Move to a coordinate and post line-unit scroll wheel events.

    In CoreGraphics ``kCGScrollEventUnitLine``, positive vertical delta scrolls
    toward the top (``up``) and negative scrolls toward the end (``down``);
    positive horizontal delta scrolls ``left`` and negative scrolls ``right``.
    """

    move_mouse(x, y)
    steps = max(1, amount)
    if direction == "up":
        dy, dx = steps, 0
    elif direction == "down":
        dy, dx = -steps, 0
    elif direction == "left":
        dy, dx = 0, steps
    elif direction == "right":
        dy, dx = 0, -steps
    else:
        raise InputError(f"Unsupported scroll direction: {direction!r}")
    try:
        macos.post_scroll_event(dy, dx)
    except OSError as exc:
        raise InputError(f"Scroll event failed: {exc}") from exc


def drag(
    from_point: tuple[int, int],
    to_point: tuple[int, int],
    duration_ms: int = 300,
) -> None:
    """Press the left mouse button at *from_point*, drag, and release at *to_point*."""

    _ensure_input_allowed()
    start_x, start_y = _validate_point(from_point)
    end_x, end_y = _validate_point(to_point)
    steps = max(2, min(60, duration_ms // 15)) if duration_ms > 0 else 2
    last_x, last_y = start_x, start_y
    button_down = False
    try:
        move_mouse(start_x, start_y)
        macos.post_mouse_event(
            macos.kCGEventLeftMouseDown,
            start_x,
            start_y,
            button=macos.kCGMouseButtonLeft,
        )
        button_down = True
        for step in range(1, steps + 1):
            fraction = step / steps
            cur_x = int(round(start_x + (end_x - start_x) * fraction))
            cur_y = int(round(start_y + (end_y - start_y) * fraction))
            last_x, last_y = cur_x, cur_y
            macos.post_mouse_event(
                macos.kCGEventLeftMouseDragged,
                cur_x,
                cur_y,
                button=macos.kCGMouseButtonLeft,
            )
            if duration_ms > 0:
                time.sleep(duration_ms / 1000 / steps)
        verify_cursor(end_x, end_y)
    except Exception as exc:
        if button_down:
            try:
                macos.post_mouse_event(
                    macos.kCGEventLeftMouseUp,
                    last_x,
                    last_y,
                    button=macos.kCGMouseButtonLeft,
                )
            except Exception:
                pass
        if isinstance(exc, InputError):
            raise
        raise InputError(f"Drag failed: {exc}") from exc

    try:
        macos.post_mouse_event(
            macos.kCGEventLeftMouseUp,
            end_x,
            end_y,
            button=macos.kCGMouseButtonLeft,
        )
    except OSError as exc:
        raise InputError(f"Failed to release mouse button after drag: {exc}") from exc


def type_text(text: str, interval_ms: int = 0) -> None:
    """Type Unicode text into the focused control.

    Newlines and tabs are sent as virtual keys (Return / Tab) because Unicode
    character injection alone is ignored by some controls for control keys.
    """

    if not text:
        return
    _ensure_input_allowed()
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return_vk = KEY_ALIASES["return"]
    tab_vk = KEY_ALIASES["tab"]

    chunk: list[int] = []

    def flush() -> None:
        if not chunk:
            return
        macos.post_unicode_event(chunk, True)
        macos.post_unicode_event(chunk, False)
        chunk.clear()
        if interval_ms == 0:
            time.sleep(0.002)

    try:
        for character in normalized:
            if character == "\n":
                flush()
                macos.post_key_event(return_vk, True, flags=0)
                macos.post_key_event(return_vk, False, flags=0)
                if interval_ms > 0:
                    time.sleep(interval_ms / 1000)
                continue
            if character == "\t":
                flush()
                macos.post_key_event(tab_vk, True, flags=0)
                macos.post_key_event(tab_vk, False, flags=0)
                if interval_ms > 0:
                    time.sleep(interval_ms / 1000)
                continue

            encoded = character.encode("utf-16-le", "surrogatepass")
            units = [
                int.from_bytes(encoded[offset : offset + 2], "little")
                for offset in range(0, len(encoded), 2)
            ]
            if interval_ms > 0:
                flush()
                macos.post_unicode_event(units, True)
                macos.post_unicode_event(units, False)
                time.sleep(interval_ms / 1000)
            else:
                # CGEventKeyboardSetUnicodeString caps reliably at ~20 UniChars
                # per event across Cocoa and Electron apps.
                if len(chunk) + len(units) > 16:
                    flush()
                chunk.extend(units)
        flush()
    except OSError as exc:
        raise InputError(f"Typing text failed: {exc}") from exc


def press_key(combo: str, count: int = 1) -> None:
    """Press a key combination such as ``cmd+shift+s`` or ``Return``."""

    _ensure_input_allowed()
    stroke = parse_key_combo(combo)
    repetitions = max(1, count)
    for index in range(repetitions):
        pressed: list[int] = []
        held_flags = 0
        main_down = False
        try:
            for key in stroke.modifiers:
                held_flags |= MODIFIER_FLAG_MAP.get(key, 0)
                pressed.append(key)
                macos.post_key_event(key, True, flags=held_flags)
            main_down = True
            macos.post_key_event(stroke.virtual_key, True, flags=stroke.flags)
            macos.post_key_event(stroke.virtual_key, False, flags=stroke.flags)
            main_down = False
        except OSError as exc:
            raise InputError(f"Key press {combo!r} failed: {exc}") from exc
        finally:
            if main_down:
                try:
                    macos.post_key_event(stroke.virtual_key, False, flags=0)
                except Exception:
                    pass
            for key in reversed(pressed):
                held_flags &= ~MODIFIER_FLAG_MAP.get(key, 0)
                try:
                    macos.post_key_event(key, False, flags=held_flags)
                except Exception:
                    pass
        if index + 1 < repetitions:
            time.sleep(0.03)
