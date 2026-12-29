"""Tests for the macOS computer-use MCP server.

All unit tests are platform-neutral (mocking native macOS calls where needed)
so they run on macOS, Windows, and Linux.  The stdio integration tests run on
macOS without injecting mouse or keyboard input.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from computer_use_macos import apps as apps_module  # noqa: E402
from computer_use_macos import capture  # noqa: E402
from computer_use_macos import input as input_adapter  # noqa: E402
from computer_use_macos import keys, macos, png  # noqa: E402
from computer_use_macos import tools as tools_module  # noqa: E402
from computer_use_macos.apps import AppLookupError, WindowInfo, resolve_window  # noqa: E402
from computer_use_macos.ax import (  # noqa: E402
    AxError,
    AxSession,
    ElementRecord,
    Snapshot,
    ValueAttributeUnavailable,
)
from computer_use_macos.geometry import Rect  # noqa: E402
from computer_use_macos.server import (  # noqa: E402
    McpServer,
    encode_message,
    iter_messages,
)
from computer_use_macos.tools import ToolContext, ToolError, ToolResult  # noqa: E402

MACOS_ONLY = unittest.skipUnless(sys.platform == "darwin", "macOS-only test")


class PngTests(unittest.TestCase):
    def test_encode_and_parse_png_dimensions(self) -> None:
        pixels = b"\xff\x00\x00\x00\xff\x00\x00\x00\xff\xff\xff\xff"
        encoded = png.encode_rgb_png(2, 2, pixels)

        self.assertTrue(encoded.startswith(png.PNG_SIGNATURE))
        self.assertEqual(png.parse_png_dimensions(encoded), (2, 2))
        chunks = list(_iter_png_chunks(encoded))
        self.assertEqual([kind for kind, _ in chunks], [b"IHDR", b"IDAT", b"IEND"])
        raw = zlib.decompress(chunks[1][1])
        self.assertEqual(len(raw), 2 * (1 + 2 * 3))

    def test_rejects_invalid_png(self) -> None:
        with self.assertRaises(ValueError):
            png.encode_rgb_png(2, 2, b"\x00\x00\x00")
        with self.assertRaises(ValueError):
            png.parse_png_dimensions(b"not-a-png")


class KeyParserTests(unittest.TestCase):
    def test_named_modifiers_and_key(self) -> None:
        stroke = keys.parse_key_combo("cmd+shift+s")
        self.assertEqual(stroke.virtual_key, keys.ALNUM_KEYCODES["s"])
        self.assertEqual(stroke.modifiers, (keys.VK_SHIFT, keys.VK_COMMAND))
        self.assertEqual(stroke.flags, keys.FLAG_SHIFT | keys.FLAG_COMMAND)

    def test_uppercase_letter_does_not_imply_shift(self) -> None:
        stroke = keys.parse_key_combo("cmd+S")
        self.assertEqual(stroke.virtual_key, keys.ALNUM_KEYCODES["s"])
        self.assertEqual(stroke.modifiers, (keys.VK_COMMAND,))
        self.assertEqual(stroke.flags, keys.FLAG_COMMAND)
        self.assertEqual(keys.parse_key_combo("A").modifiers, ())
        self.assertEqual(keys.parse_key_combo("7").virtual_key, keys.ALNUM_KEYCODES["7"])

    def test_named_keys_and_aliases(self) -> None:
        self.assertEqual(keys.parse_key_combo("Return").virtual_key, 0x24)
        self.assertEqual(keys.parse_key_combo("backspace").virtual_key, 0x33)
        self.assertEqual(keys.parse_key_combo("delete").virtual_key, 0x75)
        opt_left = keys.parse_key_combo("opt+left")
        self.assertEqual(opt_left.virtual_key, 0x7B)
        self.assertEqual(opt_left.modifiers, (keys.VK_OPTION,))
        self.assertEqual(keys.parse_key_combo("alt+f4").virtual_key, keys.FUNCTION_KEYS[4])
        self.assertEqual(keys.parse_key_combo("alt+f4").modifiers, (keys.VK_OPTION,))

    def test_literal_plus_and_character_aliases(self) -> None:
        stroke = keys.parse_key_combo("cmd++")
        self.assertEqual(stroke.virtual_key, 0x18)  # kVK_ANSI_Equal
        self.assertEqual(stroke.modifiers, (keys.VK_SHIFT, keys.VK_COMMAND))

        stroke_alias = keys.parse_key_combo("cmd+plus")
        self.assertEqual(stroke_alias, stroke)

        custom = keys.parse_key_combo("ctrl+x", key_lookup=lambda _c: (0x99, True))
        self.assertEqual(custom.virtual_key, keys.ALNUM_KEYCODES["x"])

        custom_sym = keys.parse_key_combo("ctrl+@", key_lookup=lambda _c: (0x42, True))
        self.assertEqual(custom_sym.virtual_key, 0x42)
        self.assertEqual(custom_sym.modifiers, (keys.VK_CONTROL, keys.VK_SHIFT))

    def test_rejects_invalid_combos(self) -> None:
        for bad in ("", "cmd+a+b", "not-a-key", "f21", "cmd", "ctrl+"):
            with self.subTest(bad=bad):
                if bad == "ctrl+":
                    # Trailing '+' is literal '+', so test an actually empty modifier-only combo.
                    self.assertEqual(keys.parse_key_combo(bad).virtual_key, 0x18)
                else:
                    with self.assertRaises(ValueError):
                        keys.parse_key_combo(bad)


class CaptureTests(unittest.TestCase):
    def test_compute_target_size(self) -> None:
        self.assertEqual(capture.compute_target_size(1000, 800, 1600, 1200), (1000, 800, 1.0))
        w, h, scale = capture.compute_target_size(2560, 1440, 1600, 1200)
        self.assertEqual((w, h), (1600, 900))
        self.assertAlmostEqual(scale, 1600 / 2560, places=6)

    def test_capture_refuses_locked_screen_and_missing_permission(self) -> None:
        with mock.patch.object(macos, "is_screen_locked", return_value=True):
            with self.assertRaises(capture.CaptureError):
                capture.capture_rect(Rect(0, 0, 100, 100))

        with mock.patch.object(
            macos, "is_screen_locked", return_value=False
        ), mock.patch.object(macos, "has_screen_capture_access", return_value=False):
            with self.assertRaises(capture.CaptureError) as ctx:
                capture.capture_rect(Rect(0, 0, 100, 100))
            self.assertIn("Screen Recording", str(ctx.exception))


class InputSafetyTests(unittest.TestCase):
    def test_out_of_displays_point_is_rejected(self) -> None:
        with mock.patch.object(
            macos, "point_in_displays", return_value=False
        ), mock.patch.object(
            macos, "virtual_screen_rect", return_value=Rect(0, 0, 1920, 1080)
        ):
            with self.assertRaises(input_adapter.InputError):
                input_adapter._validate_point((2000, 100))

    def test_refuses_input_when_locked_or_untrusted(self) -> None:
        with mock.patch.object(macos, "is_screen_locked", return_value=True):
            with self.assertRaises(input_adapter.InputError):
                input_adapter._ensure_input_allowed()

        with mock.patch.object(
            macos, "is_screen_locked", return_value=False
        ), mock.patch.object(
            macos, "has_post_event_access", return_value=False
        ), mock.patch.object(macos, "is_accessibility_trusted", return_value=True):
            with self.assertRaises(input_adapter.InputError):
                input_adapter._ensure_input_allowed()

    def test_click_sends_click_state_and_releases_modifiers_on_failure(self) -> None:
        mouse_calls = []
        key_calls = []

        def fake_mouse(*args, **kwargs):
            mouse_calls.append((args, kwargs))
            if len(mouse_calls) == 2:
                raise OSError("simulated failure")

        with mock.patch.object(input_adapter, "move_mouse"), mock.patch.object(
            macos, "post_mouse_event", side_effect=fake_mouse
        ), mock.patch.object(
            macos, "post_key_event", side_effect=lambda *a, **kw: key_calls.append((a, kw))
        ):
            with self.assertRaises(input_adapter.InputError):
                input_adapter.click(
                    100, 200, button="left", count=2, modifiers=(keys.VK_COMMAND,)
                )

        # Modifier down then modifier up in finally
        self.assertEqual(key_calls[0][0][:2], (keys.VK_COMMAND, True))
        self.assertEqual(key_calls[-1][0][:2], (keys.VK_COMMAND, False))

    def test_scroll_directions(self) -> None:
        posted = []
        with mock.patch.object(input_adapter, "move_mouse"), mock.patch.object(
            macos, "post_scroll_event", side_effect=lambda dy, dx: posted.append((dy, dx))
        ):
            input_adapter.scroll(10, 20, direction="up", amount=3)
            input_adapter.scroll(10, 20, direction="down", amount=4)
            input_adapter.scroll(10, 20, direction="left", amount=2)
            input_adapter.scroll(10, 20, direction="right", amount=5)
        self.assertEqual(posted, [(3, 0), (-4, 0), (0, 2), (0, -5)])

    def test_drag_releases_left_button_when_move_fails(self) -> None:
        events = []

        def fake_mouse(event_type, x, y, **kwargs):
            events.append((event_type, x, y))
            if event_type == macos.kCGEventLeftMouseDragged:
                raise OSError("simulated failure")

        with mock.patch.object(input_adapter, "_ensure_input_allowed"), mock.patch.object(
            input_adapter, "_validate_point", side_effect=lambda pt: pt
        ), mock.patch.object(input_adapter, "move_mouse"), mock.patch.object(
            macos, "post_mouse_event", side_effect=fake_mouse
        ):
            with self.assertRaises(input_adapter.InputError):
                input_adapter.drag((100, 100), (200, 200), duration_ms=0)

        self.assertEqual(events[0][0], macos.kCGEventLeftMouseDown)
        self.assertEqual(events[-1][0], macos.kCGEventLeftMouseUp)

    def test_type_text_handles_newlines_tabs_and_non_bmp_unicode(self) -> None:
        unicode_calls = []
        key_calls = []
        with mock.patch.object(input_adapter, "_ensure_input_allowed"), mock.patch.object(
            macos,
            "post_unicode_event",
            side_effect=lambda units, down: unicode_calls.append((list(units), down)),
        ), mock.patch.object(
            macos,
            "post_key_event",
            side_effect=lambda vk, down, flags=0: key_calls.append((vk, down)),
        ):
            input_adapter.type_text("hi\t😀\r\n")

        # Tab then Return as virtual keys (each down + up)
        self.assertEqual(
            key_calls,
            [
                (keys.KEY_ALIASES["tab"], True),
                (keys.KEY_ALIASES["tab"], False),
                (keys.KEY_ALIASES["return"], True),
                (keys.KEY_ALIASES["return"], False),
            ],
        )
        # First chunk "hi", second chunk surrogate pair for 😀 (0xD83D, 0xDE00)
        self.assertEqual(unicode_calls[0], ([ord("h"), ord("i")], True))
        self.assertEqual(unicode_calls[1], ([ord("h"), ord("i")], False))
        self.assertEqual(unicode_calls[2], ([0xD83D, 0xDE00], True))
        self.assertEqual(unicode_calls[3], ([0xD83D, 0xDE00], False))

    def test_press_key_does_not_send_duplicate_keyup_on_success(self) -> None:
        calls = []
        with mock.patch.object(input_adapter, "_ensure_input_allowed"), mock.patch.object(
            macos,
            "post_key_event",
            side_effect=lambda vk, down, flags=0: calls.append((vk, down, flags)),
        ):
            input_adapter.press_key("cmd+c")
        self.assertEqual(
            calls,
            [
                (keys.VK_COMMAND, True, keys.FLAG_COMMAND),
                (keys.ALNUM_KEYCODES["c"], True, keys.FLAG_COMMAND),
                (keys.ALNUM_KEYCODES["c"], False, keys.FLAG_COMMAND),
                (keys.VK_COMMAND, False, 0),
            ],
        )

    def test_press_key_releases_key_and_modifiers_on_failure(self) -> None:
        calls = []

        def fake_post(vk, down, flags=0):
            calls.append((vk, down, flags))
            if vk == keys.ALNUM_KEYCODES["c"] and not down and flags:
                raise OSError("simulated failure")

        with mock.patch.object(input_adapter, "_ensure_input_allowed"), mock.patch.object(
            macos, "post_key_event", side_effect=fake_post
        ):
            with self.assertRaises(input_adapter.InputError):
                input_adapter.press_key("cmd+c")

        self.assertEqual(calls[-2], (keys.ALNUM_KEYCODES["c"], False, 0))
        self.assertEqual(calls[-1], (keys.VK_COMMAND, False, 0))


class WindowResolutionTests(unittest.TestCase):
    def _window(
        self,
        window_id: int,
        process: str,
        title: str,
        *,
        bundle: str = "",
        pid: int | None = None,
        z_order: int = 0,
        minimized: bool = False,
    ) -> WindowInfo:
        return WindowInfo(
            window_id=window_id,
            title=title,
            bundle_id=bundle or f"com.example.{process.lower()}",
            pid=pid if pid is not None else 1000 + window_id,
            process_name=process,
            process_path=f"/Applications/{process}.app/Contents/MacOS/{process}",
            rect=Rect(0, 0, 800, 600),
            minimized=minimized,
            visible=not minimized,
            tool_window=False,
            z_order=z_order,
        )

    def test_resolves_process_bundle_title_and_window_id(self) -> None:
        windows = [
            self._window(100, "Safari", "Apple", bundle="com.apple.Safari", z_order=0),
            self._window(200, "Notes", "Meeting Notes", bundle="com.apple.Notes", z_order=1),
        ]
        with mock.patch.object(apps_module, "frontmost_pid", return_value=0):
            self.assertEqual(resolve_window("Safari", windows).window_id, 100)
            self.assertEqual(resolve_window("safari.app", windows).window_id, 100)
            self.assertEqual(resolve_window("com.apple.Notes", windows).window_id, 200)
            self.assertEqual(resolve_window("Meeting Notes", windows).window_id, 200)
            self.assertEqual(resolve_window("200", windows).window_id, 200)
            self.assertEqual(resolve_window("0xC8", windows).window_id, 200)
            self.assertEqual(resolve_window(200, windows).window_id, 200)

    def test_prefers_exact_process_over_substring_title(self) -> None:
        windows = [
            self._window(10, "Safari", "notes web app", z_order=0),
            self._window(20, "Notes", "Untitled", z_order=1),
        ]
        with mock.patch.object(apps_module, "frontmost_pid", return_value=0):
            self.assertEqual(resolve_window("Notes", windows).window_id, 20)

    def test_prefers_non_minimized_window_on_tie(self) -> None:
        windows = [
            self._window(10, "Notes", "Work", z_order=0, minimized=True),
            self._window(20, "Notes", "Work", z_order=1, minimized=False),
        ]
        with mock.patch.object(apps_module, "frontmost_pid", return_value=0):
            self.assertEqual(resolve_window("Work", windows).window_id, 20)

    def test_reports_missing_window(self) -> None:
        with mock.patch.object(apps_module, "frontmost_pid", return_value=0):
            with self.assertRaises(AppLookupError):
                resolve_window("does-not-exist", [self._window(10, "Notes", "x")])

    def test_top_level_window_at_ignores_dock_layer_20(self) -> None:
        fake_windows = [
            {
                "window_id": 44,
                "pid": 1265,
                "owner": "Dock",
                "title": "Dock",
                "layer": 20,
                "alpha": 1.0,
                "onscreen": True,
                "rect": Rect(0, 0, 2560, 1440),
            },
            {
                "window_id": 9780,
                "pid": 64998,
                "owner": "TestApp",
                "title": "Test",
                "layer": 0,
                "alpha": 1.0,
                "onscreen": True,
                "rect": Rect(200, 200, 720, 650),
            },
        ]
        with mock.patch.object(macos, "list_cg_windows", return_value=fake_windows):
            self.assertEqual(macos.top_level_window_at(400, 400), (9780, 64998))

    def test_is_window_frontmost_ignores_tiny_helper_window(self) -> None:
        win = self._window(200, "Safari", "Apple", pid=500)
        fake_cg = [
            {
                "window_id": 199,
                "pid": 500,
                "owner": "Safari",
                "title": "",
                "layer": 0,
                "alpha": 1.0,
                "onscreen": True,
                "rect": Rect(0, 0, 1, 1),
            },
            {
                "window_id": 200,
                "pid": 500,
                "owner": "Safari",
                "title": "Apple",
                "layer": 0,
                "alpha": 1.0,
                "onscreen": True,
                "rect": Rect(0, 0, 800, 600),
            },
        ]
        with mock.patch.object(
            apps_module, "frontmost_pid", return_value=500
        ), mock.patch.object(macos, "list_cg_windows", return_value=fake_cg):
            self.assertTrue(apps_module.is_window_frontmost(win))


class FakeContext:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def dispatch(self, name: str, arguments: dict) -> ToolResult:
        self.calls.append((name, arguments))
        return ToolResult([{"type": "text", "text": f"ok:{name}"}])


class ProtocolTests(unittest.TestCase):
    def test_initialize_echoes_protocol_and_declares_tools(self) -> None:
        server = McpServer(FakeContext())
        response = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}},
            }
        )
        self.assertIsNotNone(response)
        result = response["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(result["serverInfo"]["name"], "computer-use-macos")

    def test_tools_list_contains_all_ten_tools(self) -> None:
        response = McpServer(FakeContext()).handle(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
        )
        self.assertIsNotNone(response)
        tools = response["result"]["tools"]
        names = [tool["name"] for tool in tools]
        self.assertEqual(
            names,
            [
                "list_apps",
                "get_app_state",
                "click",
                "set_value",
                "type_text",
                "press_key",
                "scroll",
                "drag",
                "select_text",
                "perform_secondary_action",
            ],
        )
        for tool in tools:
            self.assertTrue(tool["description"])
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_future_protocol_falls_back_and_unknown_method_rejected(self) -> None:
        server = McpServer(FakeContext())
        resp = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "initialize",
                "params": {"protocolVersion": "2026-07-28", "capabilities": {}},
            }
        )
        self.assertEqual(resp["result"]["protocolVersion"], "2025-11-25")

        unknown = server.handle({"jsonrpc": "2.0", "id": 7, "method": "server/discover"})
        self.assertEqual(unknown["error"]["code"], -32601)

    def test_encode_and_framing(self) -> None:
        encoded = encode_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "result": {"content": [{"type": "text", "text": "bad\ud800name"}]},
            }
        )
        self.assertIn(b"\\ud800", encoded)
        self.assertEqual(json.loads(encoded)["id"], 10)

        newline = io.BytesIO(b'{"a":1}\n{"b":2}\n')
        self.assertEqual(list(iter_messages(newline)), [b'{"a":1}', b'{"b":2}'])
        framed = io.BytesIO(b'Content-Length: 7\r\n\r\n{"a":1}')
        self.assertEqual(list(iter_messages(framed)), [b'{"a":1}'])


class ToolBehaviorTests(unittest.TestCase):
    def _window(self, wid: int = 123, pid: int = 456) -> WindowInfo:
        return WindowInfo(
            window_id=wid,
            title="Test",
            bundle_id="com.example.test",
            pid=pid,
            process_name="TestApp",
            process_path="/Applications/TestApp.app/Contents/MacOS/TestApp",
            rect=Rect(0, 0, 800, 600),
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )

    def test_read_only_hides_and_blocks_input_tools(self) -> None:
        response = McpServer(ToolContext(read_only=True)).handle(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/list"}
        )
        names = [tool["name"] for tool in response["result"]["tools"]]
        self.assertEqual(names, ["list_apps", "get_app_state"])

        result = ToolContext(read_only=True).dispatch("click", {"x": 1, "y": 2})
        self.assertTrue(result.is_error)
        self.assertIn("read-only", result.content[0]["text"])

    def test_read_only_state_does_not_activate_and_omits_screenshot(self) -> None:
        window = self._window()
        context = ToolContext(read_only=True)
        with mock.patch.object(
            tools_module.apps, "resolve_window", return_value=window
        ), mock.patch.object(
            tools_module.apps, "is_window_frontmost", return_value=False
        ), mock.patch.object(
            tools_module.apps, "activate_window"
        ) as activate, mock.patch.object(
            tools_module.apps, "refresh_window", return_value=window
        ), mock.patch.object(
            tools_module.capture, "capture_window"
        ) as capture_window:
            result = context.dispatch(
                "get_app_state", {"app": "TestApp", "include_accessibility": False}
            )
        self.assertFalse(result.is_error)
        activate.assert_not_called()
        capture_window.assert_not_called()
        self.assertIn("activated=no", result.content[0]["text"])
        self.assertIn("Screenshot omitted", result.content[-1]["text"])

    def test_state_id_and_hit_test_validation(self) -> None:
        window = self._window(wid=10, pid=100)
        context = ToolContext(read_only=False)
        context.ax._snapshot = Snapshot(window=window, generation=5, view="control")
        context._validate_snapshot_window(window, 5)
        with self.assertRaises(ToolError):
            context._validate_snapshot_window(window, 4)
        with self.assertRaises(ToolError):
            context._validate_snapshot_window(self._window(wid=99, pid=200), 5)

        with mock.patch.object(macos, "top_level_window_at", return_value=(10, 100)):
            self.assertEqual(context._hit_test(50, 50, window, strict=True), "")
        with mock.patch.object(macos, "top_level_window_at", return_value=(11, 100)):
            # Sheet/popover of same pid is allowed.
            self.assertEqual(context._hit_test(50, 50, window, strict=True), "")
        with mock.patch.object(macos, "top_level_window_at", return_value=(99, 200)):
            with self.assertRaises(ToolError):
                context._hit_test(50, 50, window, strict=True)
            self.assertIn("Warning:", context._hit_test(50, 50, window, strict=False))

    def test_set_value_fallback_uses_cmd_a(self) -> None:
        window = self._window()
        context = ToolContext(read_only=False)
        context.ax._snapshot = Snapshot(window=window, generation=1, view="control")
        with mock.patch.object(
            context, "_target_window", return_value=window
        ), mock.patch.object(
            context.ax, "set_value", side_effect=ValueAttributeUnavailable("no")
        ), mock.patch.object(context.ax, "focus"), mock.patch.object(
            context.ax, "select_all", return_value=False
        ), mock.patch.object(
            tools_module.input_adapter, "press_key"
        ) as press_key, mock.patch.object(
            tools_module.input_adapter, "type_text"
        ) as type_text:
            res = context.dispatch(
                "set_value", {"state_id": 1, "element_index": 0, "value": "hello"}
            )
            self.assertFalse(res.is_error)
            press_key.assert_called_once_with("cmd+a")
            type_text.assert_called_once_with("hello")

            press_key.reset_mock()
            type_text.reset_mock()
            res_clear = context.dispatch(
                "set_value", {"state_id": 1, "element_index": 0, "value": ""}
            )
            self.assertFalse(res_clear.is_error)
            self.assertEqual(
                [call.args[0] for call in press_key.call_args_list],
                ["cmd+a", "backspace"],
            )
            type_text.assert_not_called()

    def test_drag_dispatches_and_hit_tests_both_endpoints(self) -> None:
        window = self._window()
        context = ToolContext(read_only=False)
        with mock.patch.object(
            context, "_target_window", return_value=window
        ), mock.patch.object(
            macos, "top_level_window_at", return_value=(window.window_id, window.pid)
        ), mock.patch.object(tools_module.input_adapter, "drag") as drag:
            res = context.dispatch(
                "drag",
                {
                    "app": "TestApp",
                    "from_x": 10,
                    "from_y": 20,
                    "to_x": 30,
                    "to_y": 40,
                },
            )
        self.assertFalse(res.is_error)
        drag.assert_called_once_with((10, 20), (30, 40), duration_ms=300)

    def test_typing_budget_rejected_before_input(self) -> None:
        res = ToolContext(read_only=False).dispatch(
            "type_text", {"text": "x" * 100, "interval_ms": 1000}
        )
        self.assertTrue(res.is_error)
        self.assertIn("30 s", res.content[0]["text"])


class _FakeAxNode:
    def __init__(
        self,
        role: str = "AXButton",
        *,
        subrole: str = "",
        title: str = "",
        value: str = "",
        identifier: str = "",
        rect: tuple[int, int, int, int] | None = (10, 10, 110, 40),
        enabled: bool = True,
        hidden: bool = False,
        focused: bool = False,
        raw_actions: tuple[str, ...] = (),
        settable: set[str] | None = None,
        children: list["_FakeAxNode"] | None = None,
    ) -> None:
        self.role = role
        self.subrole = subrole
        self.title = title
        self.value = value
        self.identifier = identifier
        self.rect = rect
        self.enabled = enabled
        self.hidden = hidden
        self.focused = focused
        self.raw_actions = raw_actions
        self.settable = settable or set()
        self.children = children or []
        self.value_reads = 0

    def __int__(self) -> int:
        return id(self)


class _FakeAxSession(AxSession):
    def __init__(self, root: _FakeAxNode) -> None:
        super().__init__()
        self._fake_root = root
        self._seen_ids: set[int] = set()

    def _resolve_root(self, _window: WindowInfo):
        return self._fake_root

    def _copy_str(self, element, attr: str) -> str:
        mapping = {
            "AXRole": element.role,
            "AXSubrole": element.subrole,
            "AXTitle": element.title,
            "AXDescription": "",
            "AXPlaceholderValue": "",
            "AXIdentifier": element.identifier,
        }
        return mapping.get(attr, "")

    def _copy_bool(self, element, attr: str, default: bool) -> bool:
        mapping = {
            "AXEnabled": element.enabled,
            "AXHidden": element.hidden,
            "AXFocused": element.focused,
        }
        return mapping.get(attr, default)

    def _copy_value_text(self, element, max_chars: int | None = None) -> str:
        element.value_reads += 1
        if max_chars is not None:
            return element.value[:max_chars]
        return element.value

    def _live_window_rect(self, window: WindowInfo) -> Rect | None:
        return window.rect

    def _copy_rect(self, element):
        return element.rect

    def _copy_children(self, element):
        return list(element.children)

    def _raw_action_names(self, element):
        return element.raw_actions

    def _is_settable(self, element, attr: str) -> bool:
        return attr in element.settable

    def _element_seen(self, element, _buckets) -> bool:
        key = id(element)
        if key in self._seen_ids:
            return True
        self._seen_ids.add(key)
        return False

    def _release_seen(self, _buckets) -> None:
        self._seen_ids.clear()


class AxSessionTests(unittest.TestCase):
    def _window(self) -> WindowInfo:
        return WindowInfo(
            window_id=1,
            title="Win",
            bundle_id="com.example.app",
            pid=42,
            process_name="App",
            process_path="/Applications/App.app/Contents/MacOS/App",
            rect=Rect(0, 0, 800, 600),
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )

    def test_snapshot_redacts_password_filters_containers_and_handles_cycles(self) -> None:
        pwd = _FakeAxNode(role="AXSecureTextField", title="Password", value="secret123")
        btn = _FakeAxNode(role="AXButton", title="OK", raw_actions=("AXPress",))
        anon_group = _FakeAxNode(role="AXGroup", children=[pwd, btn])
        root = _FakeAxNode(role="AXWindow", title="Win", children=[anon_group])
        # Introduce a cycle back to anon_group.
        btn.children.append(anon_group)

        session = _FakeAxSession(root)
        with mock.patch.object(
            macos, "is_accessibility_trusted", return_value=True
        ), mock.patch.object(
            macos, "virtual_screen_rect", return_value=Rect(0, 0, 1920, 1080)
        ):
            snap = session.snapshot_window(self._window(), view="control", max_nodes=20)

        self.assertTrue(snap.nodes_truncated)
        # Anonymous AXGroup is skipped in control view; root, pwd, btn are kept.
        roles = [r.role for r in snap.records]
        self.assertEqual(roles, ["AXWindow", "AXSecureTextField", "AXButton"])
        self.assertEqual(snap.records[1].value, "(password)")
        self.assertEqual(pwd.value_reads, 0)
        self.assertIn("invoke", snap.records[2].actions)
        text = snap.format_text()
        self.assertIn("Accessibility state (macOS)", text)
        self.assertIn("state_id=1", text)
        self.assertIn("valid only for this state_id", text)

    def test_element_center_rereads_bounds_and_rejects_disabled_hidden_stale(self) -> None:
        node = _FakeAxNode(role="AXButton", title="Go", rect=(100, 200, 300, 400))
        session = _FakeAxSession(node)
        with mock.patch.object(
            macos, "is_accessibility_trusted", return_value=True
        ), mock.patch.object(
            macos, "virtual_screen_rect", return_value=Rect(0, 0, 1920, 1080)
        ):
            session.snapshot_window(self._window())
            node.rect = (400, 200, 600, 400)
            self.assertEqual(session.element_center(0), (500, 300))

            # Tall scrollable document view extending past window bottom (600)
            # must clamp into the visible window bounds (200..600 -> center 400).
            node.rect = (100, 200, 500, 1400)
            self.assertEqual(session.element_center(0), (300, 400))

            # Completely scrolled below window bottom (600) must be rejected.
            node.rect = (100, 700, 500, 900)
            with self.assertRaises(AxError):
                session.element_center(0)

            node.rect = (400, 200, 600, 400)

            node.enabled = False
            with self.assertRaises(AxError):
                session.element_center(0)

            node.enabled = True
            node.hidden = True
            with self.assertRaises(AxError):
                session.element_center(0)

            node.hidden = False
            node.rect = None
            with self.assertRaises(AxError):
                session.element_center(0)

    def test_select_text_computes_utf16_cfrange_with_emoji(self) -> None:
        node = _FakeAxNode(
            role="AXTextArea",
            value="hi 😀 target end",
            settable={"AXSelectedTextRange"},
        )
        session = _FakeAxSession(node)
        created_ranges = []

        def fake_create_range(loc: int, length: int) -> int:
            created_ranges.append((loc, length))
            return 999

        with mock.patch.object(
            macos, "is_accessibility_trusted", return_value=True
        ), mock.patch.object(
            macos, "virtual_screen_rect", return_value=Rect(0, 0, 1920, 1080)
        ), mock.patch.object(
            macos, "ax_value_create_range", side_effect=fake_create_range
        ), mock.patch.object(
            macos, "ax_set_attribute", return_value=macos.kAXErrorSuccess
        ), mock.patch.object(macos, "cf_release"):
            session.snapshot_window(self._window())
            session.select_text(0, "TARGET", case_sensitive=False)

        # "hi " (3) + "😀" (2 UTF-16 code units!) + " " (1) = 6; len("target") = 6
        self.assertEqual(created_ranges, [(6, 6)])

    def test_perform_dispatches_advertised_actions_and_rejects_unadvertised(self) -> None:
        node = _FakeAxNode(
            role="AXCheckBox",
            title="Enable",
            raw_actions=("AXPress", "AXScrollToVisible", "AXShowMenu"),
            settable={"AXSelected", "AXExpanded", "AXFocused"},
        )
        node.focused = True
        session = _FakeAxSession(node)
        performed: list[tuple[str, object]] = []

        with mock.patch.object(
            macos, "is_accessibility_trusted", return_value=True
        ), mock.patch.object(
            macos, "virtual_screen_rect", return_value=Rect(0, 0, 1920, 1080)
        ), mock.patch.object(
            macos,
            "ax_perform_action",
            side_effect=lambda _el, action: (performed.append(("action", action)) or 0),
        ), mock.patch.object(
            macos,
            "ax_set_bool_attribute",
            side_effect=lambda _el, attr, val: (performed.append((attr, val)) or 0),
        ):
            session.snapshot_window(self._window())
            session.perform(0, "invoke")
            session.perform(0, "toggle")
            session.perform(0, "select")
            session.perform(0, "expand")
            session.perform(0, "collapse")
            session.perform(0, "scroll_into_view")
            session.perform(0, "show_menu")
            session.perform(0, "focus")
            with self.assertRaises(AxError):
                session.perform(0, "not_an_action")

        self.assertEqual(
            performed,
            [
                ("action", "AXPress"),
                ("action", "AXPress"),
                ("AXSelected", True),
                ("AXExpanded", True),
                ("AXExpanded", False),
                ("action", "AXScrollToVisible"),
                ("action", "AXShowMenu"),
                ("AXFocused", True),
            ],
        )


class StdioIntegrationTests(unittest.TestCase):
    @MACOS_ONLY
    def test_server_handshake_and_list_apps(self) -> None:
        entry = PROJECT_ROOT / "bin" / "computer-use-mcp-server.py"
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}},
            },
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_apps", "arguments": {}},
            },
            {"jsonrpc": "2.0", "id": 4, "method": "ping"},
        ]
        payload = "\n".join(json.dumps(message) for message in messages) + "\n"
        proc = subprocess.run(
            [sys.executable, str(entry)],
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        responses = [
            json.loads(line)
            for line in proc.stdout.decode("utf-8").splitlines()
            if line
        ]
        by_id = {response["id"]: response for response in responses}
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "computer-use-macos")
        self.assertEqual(len(by_id[2]["result"]["tools"]), 10)
        self.assertFalse(by_id[3]["result"]["isError"])
        listing = by_id[3]["result"]["content"][0]["text"]
        self.assertTrue(
            "windows=" in listing or "No visible top-level windows" in listing
        )
        self.assertEqual(by_id[4]["result"], {})

    @MACOS_ONLY
    def test_read_only_mode_via_env(self) -> None:
        entry = PROJECT_ROOT / "bin" / "computer-use-mcp-server.py"
        env = dict(os.environ)
        env["COMPUTER_USE_MACOS_READ_ONLY"] = "1"
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
        proc = subprocess.run(
            [sys.executable, str(entry)],
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=30,
            check=False,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        response = json.loads(proc.stdout.decode("utf-8").strip())
        names = [tool["name"] for tool in response["result"]["tools"]]
        self.assertEqual(names, ["list_apps", "get_app_state"])


def _iter_png_chunks(data: bytes):
    position = 8
    while position < len(data):
        length = int.from_bytes(data[position : position + 4], "big")
        kind = data[position + 4 : position + 8]
        payload = data[position + 8 : position + 8 + length]
        yield kind, payload
        position += 12 + length


if __name__ == "__main__":
    unittest.main()
