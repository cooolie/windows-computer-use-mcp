"""Inject keyboard and mouse input into the Windows desktop."""

from __future__ import annotations

import time

from . import win32
from .keys import parse_key_combo


class InputError(RuntimeError):
    """Raised when Windows rejects a synthetic input event."""


def _key_event(virtual_key: int, key_up: bool, extended: bool = False) -> win32.INPUT:
    """Build one keyboard ``INPUT`` event."""

    event = win32.INPUT()
    event.type = win32.INPUT_KEYBOARD
    flags = 0
    if key_up:
        flags |= win32.KEYEVENTF_KEYUP
    if extended:
        flags |= win32.KEYEVENTF_EXTENDEDKEY
    # Supplying the scan code makes the event look like real keyboard input to
    # applications that inspect lParam or ignore events with a zero scan code.
    scan_code = int(win32.user32.MapVirtualKeyW(virtual_key, 0)) & 0xFFFF
    event.ki = win32.KEYBDINPUT(
        wVk=virtual_key,
        wScan=scan_code,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return event


def _unicode_event(code_unit: int, key_up: bool) -> win32.INPUT:
    """Build one Unicode keyboard ``INPUT`` event."""

    event = win32.INPUT()
    event.type = win32.INPUT_KEYBOARD
    flags = win32.KEYEVENTF_UNICODE
    if key_up:
        flags |= win32.KEYEVENTF_KEYUP
    event.ki = win32.KEYBDINPUT(
        wVk=0,
        wScan=code_unit,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return event


def _mouse_event(flags: int, x: int = 0, y: int = 0, data: int = 0) -> win32.INPUT:
    """Build one mouse ``INPUT`` event."""

    event = win32.INPUT()
    event.type = win32.INPUT_MOUSE
    event.mi = win32.MOUSEINPUT(
        dx=x,
        dy=y,
        mouseData=data,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return event


def _send(events: list[win32.INPUT]) -> None:
    """Send events and translate Win32 failures into an actionable error."""

    try:
        win32.send_inputs(events)
    except OSError as exc:
        raise InputError(
            "Windows rejected the input event. The target may be elevated (UIPI), "
            f"the secure desktop may be active, or the session may be locked: {exc}"
        ) from exc


_EXTENDED_MODIFIERS = frozenset(
    {
        0x5B,  # Left Windows
        0x5C,  # Right Windows
        0x6F,  # Numpad divide
        0xA3,  # Right Control
        0xA5,  # Right Alt
    }
)


def _modifier_key_down(virtual_key: int) -> win32.INPUT:
    return _key_event(
        virtual_key, key_up=False, extended=virtual_key in _EXTENDED_MODIFIERS
    )


def _modifier_key_up(virtual_key: int) -> win32.INPUT:
    return _key_event(
        virtual_key, key_up=True, extended=virtual_key in _EXTENDED_MODIFIERS
    )


def _normalized_point(point: tuple[int, int]) -> tuple[int, int]:
    """Map physical screen coordinates to the virtual-desktop 0..65535 range."""

    virtual = win32.virtual_screen_rect()
    x, y = point
    if not (
        virtual.left <= x < virtual.right
        and virtual.top <= y < virtual.bottom
    ):
        raise InputError(
            f"Point ({x}, {y}) is outside the virtual desktop "
            f"({virtual.left},{virtual.top})-({virtual.right},{virtual.bottom}); "
            "coordinates must be absolute physical screen pixels."
        )
    width = max(1, virtual.width - 1)
    height = max(1, virtual.height - 1)
    normalized_x = int(round((x - virtual.left) * 65535 / width))
    normalized_y = int(round((y - virtual.top) * 65535 / height))
    return normalized_x, normalized_y


def verify_cursor(x: int, y: int, tolerance: int = 2) -> None:
    """Ensure the cursor actually reached a requested screen point."""

    deadline = time.monotonic() + 0.3
    actual_x, actual_y = win32.cursor_position()
    while time.monotonic() < deadline:
        if abs(actual_x - x) <= tolerance and abs(actual_y - y) <= tolerance:
            return
        time.sleep(0.01)
        actual_x, actual_y = win32.cursor_position()
    raise InputError(
        f"The cursor did not reach ({x}, {y}); it ended at ({actual_x}, {actual_y}). "
        "Another application may be capturing, clipping, or blocking the mouse."
    )


def move_mouse(x: int, y: int) -> None:
    """Move the cursor to an absolute physical screen coordinate and verify it."""

    normalized_x, normalized_y = _normalized_point((x, y))
    _send(
        [
            _mouse_event(
                win32.MOUSEEVENTF_MOVE
                | win32.MOUSEEVENTF_ABSOLUTE
                | win32.MOUSEEVENTF_VIRTUALDESK,
                normalized_x,
                normalized_y,
            )
        ]
    )
    verify_cursor(x, y)


def _button_flags(button: str) -> tuple[int, int]:
    """Return the (down, up) flags for a mouse button name."""

    flags = {
        "left": (win32.MOUSEEVENTF_LEFTDOWN, win32.MOUSEEVENTF_LEFTUP),
        "right": (win32.MOUSEEVENTF_RIGHTDOWN, win32.MOUSEEVENTF_RIGHTUP),
        "middle": (win32.MOUSEEVENTF_MIDDLEDOWN, win32.MOUSEEVENTF_MIDDLEUP),
    }
    try:
        return flags[button]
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

    down_flag, up_flag = _button_flags(button)
    move_mouse(x, y)
    pressed: list[int] = []
    try:
        for key in modifiers:
            pressed.append(key)
            _send([_modifier_key_down(key)])
        events: list[win32.INPUT] = []
        for _ in range(max(1, count)):
            events.append(_mouse_event(down_flag))
            events.append(_mouse_event(up_flag))
        _send(events)
    finally:
        for key in reversed(pressed):
            try:
                _send([_modifier_key_up(key)])
            except Exception:
                pass


def scroll(x: int, y: int, direction: str = "down", amount: int = 3) -> None:
    """Move to a coordinate and rotate the mouse wheel.

    Positive wheel movement scrolls up; Windows reports horizontal wheel
    movement with a separate flag.
    """

    move_mouse(x, y)
    events: list[win32.INPUT] = []
    steps = max(1, amount)
    if direction in {"up", "down"}:
        delta = win32.WHEEL_DELTA * steps
        if direction == "down":
            delta = -delta
        events.append(_mouse_event(win32.MOUSEEVENTF_WHEEL, data=delta & 0xFFFFFFFF))
    elif direction in {"left", "right"}:
        delta = win32.WHEEL_DELTA * steps
        if direction == "left":
            delta = -delta
        events.append(_mouse_event(win32.MOUSEEVENTF_HWHEEL, data=delta & 0xFFFFFFFF))
    else:
        raise InputError(f"Unsupported scroll direction: {direction!r}")
    _send(events)


def drag(
    from_point: tuple[int, int],
    to_point: tuple[int, int],
    duration_ms: int = 300,
) -> None:
    """Press the left button at one point, move, and release at another."""

    start_x, start_y = _normalized_point(from_point)
    end_x, end_y = _normalized_point(to_point)
    move = (
        win32.MOUSEEVENTF_MOVE
        | win32.MOUSEEVENTF_ABSOLUTE
        | win32.MOUSEEVENTF_VIRTUALDESK
    )
    steps = max(2, min(60, duration_ms // 15)) if duration_ms > 0 else 2
    try:
        move_mouse(*from_point)
        _send([_mouse_event(win32.MOUSEEVENTF_LEFTDOWN)])
        for step in range(1, steps + 1):
            fraction = step / steps
            x = int(round(start_x + (end_x - start_x) * fraction))
            y = int(round(start_y + (end_y - start_y) * fraction))
            _send([_mouse_event(move, x, y)])
            if duration_ms > 0:
                time.sleep(duration_ms / 1000 / steps)
        verify_cursor(*to_point)
    except Exception:
        # A partial first batch can still have inserted LEFTDOWN.
        try:
            _send([_mouse_event(win32.MOUSEEVENTF_LEFTUP)])
        except Exception:
            pass
        raise

    _send([_mouse_event(win32.MOUSEEVENTF_LEFTUP)])


def type_text(text: str, interval_ms: int = 0) -> None:
    """Type Unicode text into the focused control.

    Newlines and tabs are sent as virtual keys because ``KEYEVENTF_UNICODE``
    alone does not reliably produce them in every application.
    """

    if not text:
        return
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    batch: list[win32.INPUT] = []

    def flush() -> None:
        if batch:
            _send(list(batch))
            batch.clear()

    for character in normalized:
        if character == "\n":
            events = [
                _key_event(0x0D, key_up=False),
                _key_event(0x0D, key_up=True),
            ]
        elif character == "\t":
            events = [
                _key_event(0x09, key_up=False),
                _key_event(0x09, key_up=True),
            ]
        else:
            encoded = character.encode("utf-16-le", "surrogatepass")
            events = []
            for offset in range(0, len(encoded), 2):
                code_unit = int.from_bytes(encoded[offset : offset + 2], "little")
                events.append(_unicode_event(code_unit, key_up=False))
                events.append(_unicode_event(code_unit, key_up=True))

        if interval_ms > 0:
            flush()
            _send(events)
            time.sleep(interval_ms / 1000)
        else:
            batch.extend(events)
            if len(batch) >= 64:
                # Keep each SendInput batch small (about 32 code units) so a
                # long paste cannot overflow the input queue.
                flush()
    flush()


def press_key(combo: str, count: int = 1) -> None:
    """Press a key combination such as ``ctrl+shift+s`` or ``Return``."""

    stroke = parse_key_combo(combo)
    for index in range(max(1, count)):
        pressed: list[int] = []
        try:
            for key in stroke.modifiers:
                pressed.append(key)
                _send([_modifier_key_down(key)])
            _send(
                [
                    _key_event(
                        stroke.virtual_key, key_up=False, extended=stroke.extended
                    ),
                    _key_event(
                        stroke.virtual_key, key_up=True, extended=stroke.extended
                    ),
                ]
            )
        finally:
            # A short SendInput batch can have inserted a down event without
            # its matching up event; release both the main key and modifiers.
            try:
                _send(
                    [
                        _key_event(
                            stroke.virtual_key,
                            key_up=True,
                            extended=stroke.extended,
                        )
                    ]
                )
            except Exception:
                pass
            for key in reversed(pressed):
                try:
                    _send([_modifier_key_up(key)])
                except Exception:
                    pass
        if index + 1 < max(1, count):
            time.sleep(0.03)
