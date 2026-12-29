"""MCP tool dispatch and Windows implementations."""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass, replace
from typing import Any

from . import apps, capture, input as input_adapter, win32
from .apps import AppLookupError, WindowInfo
from .capture import CaptureError
from .keys import MODIFIER_ALIASES
from .uia import UiaError, UiaSession, UiaUnavailable, ValuePatternUnavailable


class ToolError(RuntimeError):
    """A user-facing tool error that should be returned as ``isError``."""


# Keep the base64 image under Claude Code's ~5 MiB image budget and leave room
# for text blocks under the 16 MiB stdout line cap.  3 MiB raw expands to about
# 4 MiB base64.
MAX_PNG_BYTES = 3 * 1024 * 1024


@dataclass
class ToolResult:
    """The MCP content blocks and error flag for one tool call."""

    content: list[dict[str, Any]]
    is_error: bool = False


def _text(value: str) -> dict[str, str]:
    """Build a text content block."""

    return {"type": "text", "text": value}


def _require_str(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolError(f"Argument {key!r} must be a non-empty string.")
    return value.strip()


def _required_text(
    arguments: dict[str, Any], key: str, allow_empty: bool = False
) -> str:
    """Return an exact text argument without trimming meaningful whitespace."""

    value = arguments.get(key)
    if not isinstance(value, str):
        raise ToolError(f"Argument {key!r} must be a string.")
    if not allow_empty and not value:
        raise ToolError(f"Argument {key!r} must not be empty.")
    return value


def _optional_str(arguments: dict[str, Any], key: str, default: str = "") -> str:
    value = arguments.get(key, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ToolError(f"Argument {key!r} must be a string.")
    return value


def _optional_bool(arguments: dict[str, Any], key: str, default: bool) -> bool:
    value = arguments.get(key, default)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ToolError(f"Argument {key!r} must be a boolean.")
    return value


def _optional_int(
    arguments: dict[str, Any],
    key: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    value = arguments.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"Argument {key!r} must be an integer.")
    if not minimum <= value <= maximum:
        raise ToolError(f"Argument {key!r} must be between {minimum} and {maximum}.")
    return value


def _modifier_keys(arguments: dict[str, Any]) -> tuple[int, ...]:
    """Translate a modifier-name array into virtual-key codes."""

    values = arguments.get("modifiers") or []
    if not isinstance(values, list):
        raise ToolError("Argument 'modifiers' must be an array of key names.")
    keys: list[int] = []
    for value in values:
        if not isinstance(value, str):
            raise ToolError("Each modifier must be a string such as 'ctrl' or 'shift'.")
        key = MODIFIER_ALIASES.get(value.strip().lower())
        if key is None:
            raise ToolError(f"Unknown modifier: {value!r}")
        if key not in keys:
            keys.append(key)
    return tuple(keys)


class ToolContext:
    """Dispatch MCP tool calls against a Windows desktop session."""

    def __init__(self, uia: UiaSession | None = None, read_only: bool | None = None) -> None:
        self.uia = uia or UiaSession()
        if read_only is None:
            read_only = os.environ.get("COMPUTER_USE_WINDOWS_READ_ONLY", "") == "1"
        self.read_only = read_only
        self._self_integrity: int | None = None

    def dispatch(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run one tool call and convert expected failures into MCP errors."""

        handlers = {
            "list_apps": self._list_apps,
            "get_app_state": self._get_app_state,
            "click": self._click,
            "set_value": self._set_value,
            "type_text": self._type_text,
            "press_key": self._press_key,
            "scroll": self._scroll,
            "drag": self._drag,
            "select_text": self._select_text,
            "perform_secondary_action": self._perform_secondary_action,
        }
        handler = handlers.get(name)
        if handler is None:
            return ToolResult([_text(f"Computer Use (Windows) error: Unknown tool: {name}")], True)
        if self.read_only and name not in {"list_apps", "get_app_state"}:
            return ToolResult(
                [
                    _text(
                        "Computer Use (Windows) error: This server is in read-only mode "
                        "(COMPUTER_USE_WINDOWS_READ_ONLY=1); input actions are disabled."
                    )
                ],
                True,
            )
        try:
            return handler(arguments)
        except (
            ToolError,
            AppLookupError,
            CaptureError,
            UiaError,
            input_adapter.InputError,
            OSError,
            ValueError,
        ) as exc:
            return ToolResult([_text(f"Computer Use (Windows) error: {exc}")], is_error=True)

    def _list_apps(self, arguments: dict[str, Any]) -> ToolResult:
        filter_text = _optional_str(arguments, "filter")
        windows = apps.list_windows()
        if not windows:
            return ToolResult([_text("No visible top-level windows were found.")])
        return ToolResult([_text(apps.format_window_list(windows, filter_text))])

    def _check_target_integrity(self, window: WindowInfo) -> None:
        """Refuse input when UIPI would silently drop it.

        SendInput reports success even when the target process runs at a higher
        integrity level and Windows discards the events.  Comparing the token
        integrity RIDs avoids a misleading success result.
        """

        if self._self_integrity is None:
            self._self_integrity = win32.current_integrity_rid()
        target_integrity = win32.process_integrity_rid(window.pid)
        if self._self_integrity is None:
            raise ToolError(
                "Could not read this server's process integrity level; refusing "
                "input rather than risking a silent UIPI drop."
            )
        if target_integrity is None:
            raise ToolError(
                f"Could not read the integrity level of {window.process_name!r} "
                f"(pid {window.pid}); refusing input rather than risking a silent "
                "UIPI drop."
            )
        if target_integrity > self._self_integrity:
            raise ToolError(
                f"Target process {window.process_name!r} runs at a higher integrity "
                f"level (0x{target_integrity:X}) than this server "
                f"(0x{self._self_integrity:X}); Windows UIPI would drop the input. "
                "Run Claude Code at the same integrity level or target a "
                "non-elevated window."
            )

    def _target_window(self, arguments: dict[str, Any]) -> WindowInfo:
        """Resolve and activate the requested app, or return the foreground window."""

        app_name = _optional_str(arguments, "app")
        if app_name:
            window = apps.resolve_window(app_name)
            self._check_target_integrity(window)
            if not apps.activate_window(window):
                raise ToolError(
                    f"Could not bring {window.process_name!r} ({window.title!r}) to "
                    "the foreground; input was not sent. Call get_app_state to "
                    "inspect the desktop, then retry."
                )
            return window
        window = apps.foreground_window()
        if window is None:
            raise ToolError(
                "No target app was given and the foreground window could not be identified."
            )
        self._check_target_integrity(window)
        return window

    def _state_id(self, arguments: dict[str, Any], required: bool = True) -> int | None:
        """Read the snapshot generation supplied with an element action."""

        value = arguments.get("state_id")
        if value is None:
            if required:
                raise ToolError(
                    "state_id is required for element actions. Read it from the "
                    "latest get_app_state result."
                )
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ToolError(
                "state_id must be the non-negative integer from get_app_state."
            )
        return value

    def _hit_test(
        self, x: int, y: int, window: WindowInfo, strict: bool
    ) -> str:
        """Check that a point belongs to the target top-level window.

        When the caller named an app, a mismatch is a hard error before any
        input is injected.  Without an app, return a warning for the result.
        """

        hit = win32.top_level_window_at(x, y)
        if not hit or hit == window.hwnd:
            return ""
        message = (
            f"point ({x}, {y}) belongs to top-level window 0x{hit:X}, not the "
            f"target 0x{window.hwnd:X} ({window.process_name!r})"
        )
        if strict:
            raise ToolError(
                f"Refusing input: {message}. Bring the target forward or use "
                "element actions."
            )
        return f" Warning: {message}."

    def _validate_snapshot_window(
        self, window: WindowInfo, state_id: int | None
    ) -> None:
        """Ensure element indices belong to the window and snapshot generation."""

        snapshot = self.uia.snapshot
        if snapshot is None:
            raise ToolError(
                "No accessibility state is loaded. Call get_app_state before using "
                "element indices."
            )
        if snapshot.window.hwnd != window.hwnd:
            raise ToolError(
                "Element indices belong to window "
                f"0x{snapshot.window.hwnd:X} ({snapshot.window.process_name!r}), not "
                f"0x{window.hwnd:X} ({window.process_name!r}). Call get_app_state for "
                "the target app first."
            )
        if state_id is None:
            raise ToolError(
                "state_id is required for element actions. Read it from the latest "
                "get_app_state result."
            )
        if state_id != snapshot.generation:
            raise ToolError(
                f"state_id {state_id} is stale; the latest state_id is "
                f"{snapshot.generation}. Call get_app_state again and use its indices."
            )

    def _element_center(self, arguments: dict[str, Any], window: WindowInfo) -> tuple[int, int]:
        index = _optional_int(arguments, "element_index", -1, -1, 100000)
        if index < 0:
            raise ToolError("element_index is required for this action.")
        self._validate_snapshot_window(window, self._state_id(arguments, True))
        return self.uia.element_center(index)

    def _get_app_state(self, arguments: dict[str, Any]) -> ToolResult:
        app_name = _require_str(arguments, "app")
        include_screenshot = _optional_bool(arguments, "include_screenshot", True)
        include_accessibility = _optional_bool(arguments, "include_accessibility", True)
        view = _optional_str(arguments, "view", "control") or "control"
        max_depth = _optional_int(arguments, "max_depth", 8, 1, 20)
        max_nodes = _optional_int(arguments, "max_nodes", 600, 1, 3000)
        max_width = _optional_int(arguments, "max_width", 1600, 320, 2048)

        self.uia.clear()
        window = apps.resolve_window(app_name)
        if self.read_only:
            # Read-only mode must not change the user's foreground window.
            activated = apps.foreground_hwnd() == window.hwnd
        else:
            activated = apps.activate_window(window)
        window = replace(
            window,
            rect=win32.get_window_rect(window.hwnd),
            minimized=bool(win32.user32.IsIconic(window.hwnd)),
        )

        sections = [
            apps.format_window_brief(window),
            f"activated={'yes' if activated else 'no'}",
            "state_id=none",
        ]
        if self.read_only and not activated:
            sections.append(
                "read-only: the target was not activated, so no screenshot is captured."
            )
        elif not activated:
            sections.append(
                "warning: the window did not become foreground; the screenshot is "
                "omitted to avoid capturing an unrelated window."
            )
        if include_accessibility:
            try:
                snapshot = self.uia.snapshot_window(
                    window, view=view, max_depth=max_depth, max_nodes=max_nodes
                )
                sections[2] = f"state_id={snapshot.generation}"
                sections.append(snapshot.format_text())
            except UiaUnavailable as exc:
                sections.append(f"UI Automation unavailable: {exc}")
            except UiaError as exc:
                sections.append(f"UI Automation error: {exc}")

        content: list[dict[str, Any]] = [_text("\n\n".join(sections))]
        if include_screenshot:
            rect = window.rect
            if not activated:
                content.append(
                    _text(
                        "Screenshot omitted: the target did not become foreground. "
                        "Call get_app_state again after bringing it forward."
                    )
                )
            elif rect is None:
                content.append(_text("Screenshot unavailable: the window has no bounds."))
            elif window.minimized:
                content.append(_text("Screenshot unavailable: the window is minimized."))
            else:
                try:
                    image = capture.capture_window(rect, max_width=max_width)
                    if len(image.png) > MAX_PNG_BYTES:
                        # Retry smaller instead of risking the 16 MiB stdio cap.
                        image = capture.capture_window(
                            rect, max_width=max(320, int(max_width * 0.6))
                        )
                    if len(image.png) > MAX_PNG_BYTES:
                        content.append(
                            _text(
                                "Screenshot omitted: the PNG exceeds the safe "
                                "stdio payload size; retry with a smaller max_width."
                            )
                        )
                    else:
                        content.append(
                            _text(
                                f"screenshot origin=({image.origin[0]},{image.origin[1]}) "
                                f"source={image.source_width}x{image.source_height} "
                                f"image={image.width}x{image.height} "
                                f"scale={image.scale:.3f} (image pixels / screen pixels); "
                                "click coordinates are absolute screen pixels, not image pixels."
                            )
                        )
                        content.append(
                            {
                                "type": "image",
                                "data": base64.b64encode(image.png).decode("ascii"),
                                "mimeType": "image/png",
                            }
                        )
                except (CaptureError, OSError) as exc:
                    content.append(_text(f"Screenshot failed: {exc}"))
        return ToolResult(content)

    def _click(self, arguments: dict[str, Any]) -> ToolResult:
        window = self._target_window(arguments)
        index = _optional_int(arguments, "element_index", -1, -1, 100000)
        if index >= 0:
            self._validate_snapshot_window(window, self._state_id(arguments, True))
            x, y = self.uia.element_center(index)
            method = f"element {index} center"
        else:
            x = _optional_int(arguments, "x", 0, -1000000, 1000000)
            y = _optional_int(arguments, "y", 0, -1000000, 1000000)
            if "x" not in arguments or "y" not in arguments:
                raise ToolError("Provide either element_index or both x and y.")
            method = "coordinates"
        button = _optional_str(arguments, "button", "left") or "left"
        count = _optional_int(arguments, "count", 1, 1, 3)
        modifiers = _modifier_keys(arguments)
        warning = self._hit_test(x, y, window, bool(arguments.get("app")))
        input_adapter.click(x, y, button=button, count=count, modifiers=modifiers)
        return ToolResult(
            [_text(f"Clicked {button} x{count} at ({x}, {y}) via {method}.{warning}")]
        )

    def _set_value(self, arguments: dict[str, Any]) -> ToolResult:
        window = self._target_window(arguments)
        self._validate_snapshot_window(window, self._state_id(arguments, True))
        index = _optional_int(arguments, "element_index", -1, -1, 100000)
        if index < 0:
            raise ToolError("element_index is required.")
        value = _required_text(arguments, "value", allow_empty=True)
        try:
            self.uia.set_value(index, value)
            return ToolResult([_text(f"Set value of element {index} through ValuePattern.")])
        except ValuePatternUnavailable:
            self.uia.focus(index)
            selected = self.uia.select_all(index)
            if not selected:
                input_adapter.press_key("ctrl+a")
            if value:
                input_adapter.type_text(value)
            else:
                # Select-all followed by typing nothing would leave the
                # selection in place instead of clearing the control.
                input_adapter.press_key("backspace")
            method = "typing" if value else "Backspace"
            selection = "TextPattern" if selected else "Ctrl+A"
            return ToolResult(
                [
                    _text(
                        f"Set value of element {index} via focus, {selection}, "
                        f"and {method}."
                    )
                ]
            )

    def _type_text(self, arguments: dict[str, Any]) -> ToolResult:
        text = _required_text(arguments, "text")
        interval_ms = _optional_int(arguments, "interval_ms", 0, 0, 1000)
        if interval_ms and len(text) * interval_ms > 30000:
            raise ToolError(
                f"Typing {len(text)} characters at {interval_ms} ms would take "
                f"{len(text) * interval_ms / 1000:.0f} s, longer than the 30 s "
                "server budget. Reduce interval_ms or split the text."
            )
        window = self._target_window(arguments)
        input_adapter.type_text(text, interval_ms=interval_ms)
        return ToolResult(
            [_text(f"Typed {len(text)} characters into {window.process_name} ({window.title!r}).")]
        )

    def _press_key(self, arguments: dict[str, Any]) -> ToolResult:
        window = self._target_window(arguments)
        key = _require_str(arguments, "key")
        count = _optional_int(arguments, "count", 1, 1, 20)
        input_adapter.press_key(key, count=count)
        return ToolResult(
            [_text(f"Pressed {key!r} x{count} in {window.process_name} ({window.title!r}).")]
        )

    def _scroll(self, arguments: dict[str, Any]) -> ToolResult:
        window = self._target_window(arguments)
        index = _optional_int(arguments, "element_index", -1, -1, 100000)
        if index >= 0:
            self._validate_snapshot_window(window, self._state_id(arguments, True))
            x, y = self.uia.element_center(index)
            location = f"element {index}"
        else:
            if "x" not in arguments or "y" not in arguments:
                raise ToolError("Provide either element_index or both x and y.")
            x = _optional_int(arguments, "x", 0, -1000000, 1000000)
            y = _optional_int(arguments, "y", 0, -1000000, 1000000)
            location = f"({x}, {y})"
        direction = _optional_str(arguments, "direction", "down") or "down"
        amount = _optional_int(arguments, "amount", 3, 1, 50)
        warning = self._hit_test(x, y, window, bool(arguments.get("app")))
        input_adapter.scroll(x, y, direction=direction, amount=amount)
        return ToolResult(
            [_text(f"Scrolled {direction} x{amount} at {location}.{warning}")]
        )

    def _drag(self, arguments: dict[str, Any]) -> ToolResult:
        window = self._target_window(arguments)
        from_x = _optional_int(arguments, "from_x", 0, -1000000, 1000000)
        from_y = _optional_int(arguments, "from_y", 0, -1000000, 1000000)
        to_x = _optional_int(arguments, "to_x", 0, -1000000, 1000000)
        to_y = _optional_int(arguments, "to_y", 0, -1000000, 1000000)
        if not all(key in arguments for key in ("from_x", "from_y", "to_x", "to_y")):
            raise ToolError("from_x, from_y, to_x, and to_y are required.")
        duration_ms = _optional_int(arguments, "duration_ms", 300, 0, 5000)
        strict = bool(arguments.get("app"))
        warning = self._hit_test(from_x, from_y, window, strict)
        warning += self._hit_test(to_x, to_y, window, strict)
        input_adapter.drag((from_x, from_y), (to_x, to_y), duration_ms=duration_ms)
        return ToolResult(
            [_text(f"Dragged from ({from_x}, {from_y}) to ({to_x}, {to_y}).{warning}")]
        )

    def _select_text(self, arguments: dict[str, Any]) -> ToolResult:
        window = self._target_window(arguments)
        self._validate_snapshot_window(window, self._state_id(arguments, True))
        index = _optional_int(arguments, "element_index", -1, -1, 100000)
        if index < 0:
            raise ToolError("element_index is required.")
        text = _required_text(arguments, "text")
        case_sensitive = _optional_bool(arguments, "case_sensitive", False)
        self.uia.select_text(index, text, case_sensitive=case_sensitive)
        return ToolResult([_text(f"Selected {text!r} in element {index}.")])

    def _perform_secondary_action(self, arguments: dict[str, Any]) -> ToolResult:
        window = self._target_window(arguments)
        self._validate_snapshot_window(window, self._state_id(arguments, True))
        index = _optional_int(arguments, "element_index", -1, -1, 100000)
        if index < 0:
            raise ToolError("element_index is required.")
        action = _require_str(arguments, "action")
        self.uia.perform(index, action)
        return ToolResult([_text(f"Performed {action!r} on element {index}.")])
