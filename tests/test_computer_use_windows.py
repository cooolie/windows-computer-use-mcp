"""Tests for the Windows computer-use MCP server.

The tests cover the platform-neutral logic (PNG encoding, key parsing, window
scoring, protocol handling) and one stdio integration smoke test that does not
inject mouse or keyboard input.
"""

from __future__ import annotations

import ctypes
import io
import json
import subprocess
import sys
import types
import unittest
import zlib
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

if sys.platform != "win32":
    raise unittest.SkipTest("Windows-only test module")

from computer_use_windows import apps as apps_module  # noqa: E402
from computer_use_windows import capture  # noqa: E402
from computer_use_windows import input as input_adapter  # noqa: E402
from computer_use_windows import keys, png, win32  # noqa: E402
from computer_use_windows.apps import AppLookupError, WindowInfo, resolve_window  # noqa: E402
from computer_use_windows.geometry import Rect  # noqa: E402
from computer_use_windows import tools as tools_module  # noqa: E402
from computer_use_windows.server import (  # noqa: E402
    McpServer,
    encode_message,
    iter_messages,
)
from computer_use_windows.tools import ToolContext, ToolError, ToolResult  # noqa: E402
from computer_use_windows.uia import (  # noqa: E402
    ElementRecord,
    Snapshot,
    UiaError,
    UiaSession,
)

WINDOWS_ONLY = unittest.skipUnless(sys.platform == "win32", "Windows-only test")


class PngTests(unittest.TestCase):
    def test_encode_rgb_png_round_trip_pixels(self) -> None:
        pixels = b"\xff\x00\x00\x00\xff\x00\x00\x00\xff\xff\xff\xff"
        encoded = png.encode_rgb_png(2, 2, pixels)

        self.assertTrue(encoded.startswith(png.PNG_SIGNATURE))
        chunks = list(_iter_png_chunks(encoded))
        self.assertEqual([kind for kind, _payload in chunks], [b"IHDR", b"IDAT", b"IEND"])
        width, height, depth, color_type = _parse_ihdr(chunks[0][1])
        self.assertEqual((width, height, depth, color_type), (2, 2, 8, 2))

        raw = zlib.decompress(chunks[1][1])
        rows = [raw[offset : offset + 7] for offset in (0, 7)]
        self.assertEqual([row[0] for row in rows], [0, 0])
        self.assertEqual(b"".join(row[1:] for row in rows), pixels)

    def test_rejects_invalid_buffer_size(self) -> None:
        with self.assertRaises(ValueError):
            png.encode_rgb_png(2, 2, b"\x00\x00\x00")


class KeyParserTests(unittest.TestCase):
    @staticmethod
    def _scan(character: str) -> int:
        return ord(character.upper())

    def test_named_modifiers_and_key(self) -> None:
        stroke = keys.parse_key_combo("ctrl+shift+s", vk_scan=self._scan)
        self.assertEqual(stroke.virtual_key, 0x53)
        self.assertEqual(stroke.modifiers, (keys.VK_CONTROL, keys.VK_SHIFT))
        self.assertFalse(stroke.extended)

    def test_uppercase_letter_does_not_imply_shift(self) -> None:
        # Shortcut notation writes Ctrl+S for readability; it must not send
        # Ctrl+Shift+S.
        stroke = keys.parse_key_combo("ctrl+S", vk_scan=lambda _char: 0x99)
        self.assertEqual(stroke.virtual_key, 0x53)
        self.assertEqual(stroke.modifiers, (keys.VK_CONTROL,))
        self.assertEqual(keys.parse_key_combo("A").virtual_key, 0x41)
        self.assertEqual(keys.parse_key_combo("7").virtual_key, 0x37)
        self.assertEqual(keys.parse_key_combo("A").modifiers, ())

    def test_named_keys(self) -> None:
        self.assertEqual(keys.parse_key_combo("Return").virtual_key, 0x0D)
        self.assertEqual(keys.parse_key_combo("alt+f4").virtual_key, 0x73)
        self.assertEqual(keys.parse_key_combo("alt+f4").modifiers, (keys.VK_MENU,))

    def test_extended_key_flag(self) -> None:
        self.assertTrue(keys.parse_key_combo("delete").extended)
        self.assertTrue(keys.parse_key_combo("pageup").extended)
        self.assertFalse(keys.parse_key_combo("tab").extended)

    def test_literal_plus_and_implicit_shift(self) -> None:
        plus_scan = 0xBB | (1 << 8)
        stroke = keys.parse_key_combo("ctrl++", vk_scan=lambda _char: plus_scan)
        self.assertEqual(stroke.virtual_key, 0xBB)
        self.assertEqual(stroke.modifiers, (keys.VK_CONTROL, keys.VK_SHIFT))

    def test_character_aliases(self) -> None:
        plus_scan = 0xBB | (1 << 8)
        stroke = keys.parse_key_combo("ctrl+plus", vk_scan=lambda _char: plus_scan)
        self.assertEqual(stroke.virtual_key, 0xBB)
        self.assertEqual(stroke.modifiers, (keys.VK_CONTROL, keys.VK_SHIFT))

    def test_rejects_multiple_keys_and_unknown_names(self) -> None:
        with self.assertRaises(ValueError):
            keys.parse_key_combo("ctrl+a+b", vk_scan=self._scan)
        with self.assertRaises(ValueError):
            keys.parse_key_combo("not-a-key", vk_scan=self._scan)
        with self.assertRaises(ValueError):
            keys.parse_key_combo("f25", vk_scan=self._scan)
        with self.assertRaises(ValueError):
            keys.parse_key_combo("", vk_scan=self._scan)


class CaptureColorTests(unittest.TestCase):
    def test_bgra_to_rgb_preserves_channel_order(self) -> None:
        # One red, one green, one blue, one white pixel in BGRA order.
        bgra = bytes([0, 0, 255, 0, 0, 255, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0])
        rgb = capture.bgra_to_rgb(bgra, 4, 1)
        self.assertEqual(
            rgb,
            bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255]),
        )


class Win32LayoutTests(unittest.TestCase):
    def test_sendinput_struct_layout_matches_pointer_size(self) -> None:
        pointer_size = ctypes.sizeof(ctypes.c_void_p)
        expected = 40 if pointer_size == 8 else 28
        self.assertEqual(ctypes.sizeof(win32.INPUT), expected)
        self.assertEqual(ctypes.sizeof(win32.ULONG_PTR), pointer_size)


class InputSafetyTests(unittest.TestCase):
    def test_win_modifier_is_extended(self) -> None:
        event = input_adapter._modifier_key_down(keys.VK_LWIN)
        self.assertTrue(event.ki.dwFlags & win32.KEYEVENTF_EXTENDEDKEY)

    def test_out_of_desktop_point_is_rejected(self) -> None:
        virtual = win32.virtual_screen_rect()
        with self.assertRaises(input_adapter.InputError):
            input_adapter._normalized_point((virtual.left - 1, virtual.top))
        with self.assertRaises(input_adapter.InputError):
            input_adapter._normalized_point((virtual.left, virtual.bottom))

    def test_drag_releases_left_button_when_a_move_fails(self) -> None:
        calls = []

        def fake_send(events) -> None:
            calls.append(events)
            if len(calls) == 2:
                raise input_adapter.InputError("simulated failure")

        with mock.patch.object(
            input_adapter, "_send", side_effect=fake_send
        ), mock.patch.object(input_adapter, "move_mouse"):
            with self.assertRaises(input_adapter.InputError):
                input_adapter.drag((100, 100), (200, 200), duration_ms=0)

        self.assertGreaterEqual(len(calls), 3)
        self.assertTrue(calls[-1][0].mi.dwFlags & win32.MOUSEEVENTF_LEFTUP)


class WindowResolutionTests(unittest.TestCase):
    def _window(
        self,
        hwnd: int,
        process: str,
        title: str,
        *,
        z_order: int = 0,
        tool_window: bool = False,
    ) -> WindowInfo:
        return WindowInfo(
            hwnd=hwnd,
            title=title,
            class_name="TestClass",
            pid=1000 + hwnd,
            process_name=process,
            process_path=f"C:\\Apps\\{process}",
            rect=Rect(0, 0, 800, 600),
            minimized=False,
            visible=True,
            tool_window=tool_window,
            z_order=z_order,
        )

    def test_resolves_process_name_title_and_hwnd(self) -> None:
        windows = [
            self._window(0x10, "notepad.exe", "Untitled - Notepad", z_order=0),
            self._window(0x20, "explorer.exe", "Downloads", z_order=1),
        ]
        self.assertEqual(resolve_window("notepad", windows).hwnd, 0x10)
        self.assertEqual(resolve_window("Untitled - Notepad", windows).hwnd, 0x10)
        self.assertEqual(resolve_window("0x20", windows).hwnd, 0x20)
        self.assertEqual(resolve_window("0x00000020", windows).hwnd, 0x20)
        self.assertEqual(resolve_window(0x20, windows).hwnd, 0x20)
        self.assertEqual(resolve_window("32", windows).hwnd, 0x20)

    def test_prefers_process_match_over_substring_title(self) -> None:
        windows = [
            self._window(0x10, "chrome.exe", "notepad download", z_order=0),
            self._window(0x20, "notepad.exe", "Untitled - Notepad", z_order=1),
        ]
        self.assertEqual(resolve_window("notepad", windows).hwnd, 0x20)

    def test_prefers_non_tool_window(self) -> None:
        windows = [
            self._window(0x10, "python.exe", "Results", z_order=0, tool_window=True),
            self._window(0x20, "python.exe", "Results", z_order=1, tool_window=False),
        ]
        self.assertEqual(resolve_window("Results", windows).hwnd, 0x20)

    def test_reports_missing_window(self) -> None:
        with self.assertRaises(AppLookupError):
            resolve_window("does-not-exist", [self._window(0x10, "notepad.exe", "x")])

    def test_null_foreground_window_is_zero(self) -> None:
        with mock.patch.object(
            apps_module.win32.user32, "GetForegroundWindow", return_value=None
        ):
            self.assertEqual(apps_module.foreground_hwnd(), 0)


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
        self.assertEqual(result["serverInfo"]["name"], "computer-use-windows")

    def test_tools_list_contains_all_tools(self) -> None:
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

    def test_tools_call_dispatches_and_marks_errors(self) -> None:
        context = FakeContext()
        server = McpServer(context)
        response = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_apps", "arguments": {"filter": "x"}},
            }
        )
        self.assertIsNotNone(response)
        self.assertEqual(context.calls, [("list_apps", {"filter": "x"})])
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(response["result"]["content"][0]["text"], "ok:list_apps")

    def test_future_protocol_falls_back_to_legacy_version(self) -> None:
        response = McpServer(FakeContext()).handle(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "initialize",
                "params": {"protocolVersion": "2026-07-28", "capabilities": {}},
            }
        )
        self.assertIsNotNone(response)
        self.assertEqual(response["result"]["protocolVersion"], "2025-11-25")

    def test_server_discover_probe_is_rejected(self) -> None:
        response = McpServer(FakeContext()).handle(
            {
                "jsonrpc": "2.0",
                "id": "server-discover-probe-1",
                "method": "server/discover",
                "params": {},
            }
        )
        self.assertIsNotNone(response)
        self.assertEqual(response["error"]["code"], -32601)

    def test_ping_and_unknown_method(self) -> None:
        server = McpServer(FakeContext())
        self.assertEqual(
            server.handle({"jsonrpc": "2.0", "id": 4, "method": "ping"})["result"], {}
        )
        response = server.handle({"jsonrpc": "2.0", "id": 5, "method": "unknown"})
        self.assertIsNotNone(response)
        self.assertEqual(response["error"]["code"], -32601)

    def test_notifications_do_not_get_responses(self) -> None:
        server = McpServer(FakeContext())
        self.assertIsNone(
            server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        )
        self.assertIsNone(server.handle({"jsonrpc": "2.0", "method": "exit"}))
        self.assertTrue(server.stopping)

    def test_encode_message_survives_lone_surrogates(self) -> None:
        response = {
            "jsonrpc": "2.0",
            "id": 10,
            "result": {"content": [{"type": "text", "text": "bad\ud800name"}]},
        }
        encoded = encode_message(response)
        self.assertIn(b"\\ud800", encoded)
        self.assertEqual(json.loads(encoded)["id"], 10)

    def test_iter_messages_supports_both_framings(self) -> None:
        newline = io.BytesIO(b'{"a":1}\n{"b":2}\n')
        self.assertEqual(list(iter_messages(newline)), [b'{"a":1}', b'{"b":2}'])

        body = b'{"a":1}'
        framed = io.BytesIO(b"Content-Length: 7\r\n\r\n" + body)
        self.assertEqual(list(iter_messages(framed)), [body])


class ReadOnlyTests(unittest.TestCase):
    def test_tools_list_hides_input_tools_in_read_only_mode(self) -> None:
        response = McpServer(ToolContext(read_only=True)).handle(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/list"}
        )
        self.assertIsNotNone(response)
        names = [tool["name"] for tool in response["result"]["tools"]]
        self.assertEqual(names, ["list_apps", "get_app_state"])

    def test_input_tools_are_blocked_in_read_only_mode(self) -> None:
        context = ToolContext(read_only=True)
        result = context.dispatch("click", {"x": 1, "y": 2})
        self.assertTrue(result.is_error)
        self.assertIn("read-only", result.content[0]["text"])

    def test_unknown_tool_returns_error(self) -> None:
        context = ToolContext(read_only=False)
        result = context.dispatch("not_a_tool", {})
        self.assertTrue(result.is_error)

    def _window(self) -> WindowInfo:
        return WindowInfo(
            hwnd=123,
            title="x",
            class_name="c",
            pid=1,
            process_name="p.exe",
            process_path="C:\\p.exe",
            rect=Rect(0, 0, 100, 100),
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )

    def test_read_only_state_does_not_activate(self) -> None:
        window = self._window()
        context = ToolContext(read_only=True)
        with mock.patch.object(
            tools_module.apps, "resolve_window", return_value=window
        ), mock.patch.object(
            tools_module.apps, "foreground_hwnd", return_value=999
        ), mock.patch.object(
            tools_module.apps, "activate_window"
        ) as activate, mock.patch.object(
            tools_module.win32, "get_window_rect", return_value=window.rect
        ), mock.patch.object(
            tools_module.win32.user32, "IsIconic", return_value=False
        ):
            result = context.dispatch(
                "get_app_state",
                {
                    "app": "x",
                    "include_screenshot": False,
                    "include_accessibility": False,
                },
            )
        self.assertFalse(result.is_error)
        activate.assert_not_called()
        self.assertIn("activated=no", result.content[0]["text"])

    def test_failed_activation_omits_screenshot(self) -> None:
        window = self._window()
        context = ToolContext(read_only=False)
        with mock.patch.object(
            tools_module.apps, "resolve_window", return_value=window
        ), mock.patch.object(
            tools_module.apps, "activate_window", return_value=False
        ), mock.patch.object(
            tools_module.win32, "get_window_rect", return_value=window.rect
        ), mock.patch.object(
            tools_module.win32.user32, "IsIconic", return_value=False
        ), mock.patch.object(
            tools_module.capture, "capture_window"
        ) as capture_window:
            result = context.dispatch(
                "get_app_state", {"app": "x", "include_accessibility": False}
            )
        self.assertFalse(result.is_error)
        capture_window.assert_not_called()
        types_seen = [block["type"] for block in result.content]
        self.assertNotIn("image", types_seen)
        self.assertIn("Screenshot omitted", result.content[-1]["text"])


class StateIdTests(unittest.TestCase):
    def test_state_id_must_match_latest_snapshot(self) -> None:
        window = WindowInfo(
            hwnd=1,
            title="x",
            class_name="c",
            pid=1,
            process_name="p.exe",
            process_path="C:\\p.exe",
            rect=None,
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )
        context = ToolContext(read_only=False)
        context.uia._snapshot = Snapshot(
            window=window, generation=5, view="control"
        )
        context._validate_snapshot_window(window, 5)
        with self.assertRaises(ToolError):
            context._validate_snapshot_window(window, 4)
        with self.assertRaises(ToolError):
            context._validate_snapshot_window(window, None)
        with self.assertRaises(ToolError):
            context._state_id({}, required=True)


class TypingBudgetTests(unittest.TestCase):
    def test_long_interval_typing_is_rejected_before_input(self) -> None:
        context = ToolContext(read_only=False)
        result = context.dispatch(
            "type_text", {"text": "x" * 100, "interval_ms": 1000}
        )
        self.assertTrue(result.is_error)
        self.assertIn("30 s", result.content[0]["text"])


class IntegrityTests(unittest.TestCase):
    @staticmethod
    def _window() -> WindowInfo:
        return WindowInfo(
            hwnd=1,
            title="x",
            class_name="c",
            pid=123,
            process_name="target.exe",
            process_path="C:\\target.exe",
            rect=None,
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )

    def test_rejects_target_with_higher_integrity(self) -> None:
        context = ToolContext(read_only=False)
        with mock.patch.object(
            tools_module.win32, "current_integrity_rid", return_value=0x2000
        ), mock.patch.object(
            tools_module.win32, "process_integrity_rid", return_value=0x3000
        ):
            with self.assertRaises(ToolError):
                context._check_target_integrity(self._window())

    def test_allows_equal_integrity(self) -> None:
        context = ToolContext(read_only=False)
        with mock.patch.object(
            tools_module.win32, "current_integrity_rid", return_value=0x2000
        ), mock.patch.object(
            tools_module.win32, "process_integrity_rid", return_value=0x2000
        ):
            context._check_target_integrity(self._window())

    def test_refuses_when_self_integrity_is_unknown(self) -> None:
        context = ToolContext(read_only=False)
        with mock.patch.object(
            tools_module.win32, "current_integrity_rid", return_value=None
        ), mock.patch.object(
            tools_module.win32, "process_integrity_rid", return_value=0x2000
        ):
            with self.assertRaises(ToolError):
                context._check_target_integrity(self._window())

    def test_refuses_when_target_integrity_is_unknown(self) -> None:
        context = ToolContext(read_only=False)
        with mock.patch.object(
            tools_module.win32, "current_integrity_rid", return_value=0x2000
        ), mock.patch.object(
            tools_module.win32, "process_integrity_rid", return_value=None
        ):
            with self.assertRaises(ToolError):
                context._check_target_integrity(self._window())


class _FakeElement:
    """Minimal UIA element for traversal tests."""

    def __init__(self, name: str = "x") -> None:
        self.CurrentControlType = 50033
        self.CurrentName = name
        self.CurrentIsPassword = False
        self.CurrentBoundingRectangle = None
        self.CurrentAutomationId = ""
        self.CurrentClassName = ""
        self.CurrentIsEnabled = True
        self.CurrentIsOffscreen = False
        self.CurrentHasKeyboardFocus = False
        self.first_child = None
        self.next_sibling = None


class _FakeWalker:
    def GetFirstChildElement(self, element):
        return element.first_child

    def GetNextSiblingElement(self, element):
        return element.next_sibling


class _FakeAutomation:
    def __init__(self, root) -> None:
        self.root = root

    def ElementFromHandle(self, _hwnd):
        return self.root


class UiaTraversalTests(unittest.TestCase):
    def _session(self, root) -> UiaSession:
        session = UiaSession()
        session._automation = _FakeAutomation(root)
        session._walkers = {"control": _FakeWalker()}
        session._control_type_names = {}
        session._detect_actions = lambda _element: ()
        session._read_value = lambda _element, _password: ""
        session._pointer_is_null = staticmethod(lambda element: element is None)
        session._element_address = staticmethod(lambda element: id(element))
        return session

    def _window(self) -> WindowInfo:
        return WindowInfo(
            hwnd=1,
            title="x",
            class_name="c",
            pid=1,
            process_name="p.exe",
            process_path="C:\\p.exe",
            rect=Rect(0, 0, 100, 100),
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )

    def test_cyclic_sibling_chain_terminates(self) -> None:
        root = _FakeElement("root")
        a = _FakeElement("a")
        b = _FakeElement("b")
        root.first_child = a
        a.next_sibling = b
        b.next_sibling = a
        session = self._session(root)
        with mock.patch.object(tools_module.win32.user32, "IsWindow", return_value=True):
            snapshot = session.snapshot_window(self._window(), max_nodes=10, max_depth=5)
        self.assertTrue(snapshot.nodes_truncated)
        self.assertLess(len(snapshot.records), 10)

    def test_anonymous_sibling_chain_hits_traversal_budget(self) -> None:
        root = _FakeElement("root")
        first = _FakeElement("")
        first.CurrentControlType = 0
        root.first_child = first
        current = first
        for _ in range(300):
            sibling = _FakeElement("")
            sibling.CurrentControlType = 0
            current.next_sibling = sibling
            current = sibling
        session = self._session(root)
        with mock.patch.object(tools_module.win32.user32, "IsWindow", return_value=True):
            snapshot = session.snapshot_window(self._window(), max_nodes=10, max_depth=5)
        # max_nodes was never reached because the chain elements are skipped;
        # the independent traversal budget must report truncation.
        self.assertTrue(snapshot.nodes_truncated)


class SnapshotTests(unittest.TestCase):
    def test_index_validation_and_clear(self) -> None:
        window = WindowInfo(
            hwnd=1,
            title="x",
            class_name="c",
            pid=1,
            process_name="p.exe",
            process_path="C:\\p.exe",
            rect=None,
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )
        snapshot = Snapshot(window=window, generation=1, view="control")
        with self.assertRaises(UiaError):
            snapshot.record(0)

        session = UiaSession()
        session._snapshot = snapshot
        self.assertIs(session.snapshot, snapshot)
        session.clear()
        self.assertIsNone(session.snapshot)

    def test_offscreen_element_has_no_click_point(self) -> None:
        window = WindowInfo(
            hwnd=1,
            title="x",
            class_name="c",
            pid=1,
            process_name="p.exe",
            process_path="C:\\p.exe",
            rect=None,
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )
        record = ElementRecord(
            index=0,
            depth=0,
            element=object(),
            control_type=0,
            control_type_name="Button",
            name="x",
            automation_id="",
            class_name="",
            rect=(0, 0, 10, 10),
            enabled=True,
            offscreen=True,
            focused=False,
            value="",
            actions=("invoke",),
        )
        snapshot = Snapshot(window=window, generation=1, view="control", records=[record])
        session = UiaSession()
        session._snapshot = snapshot
        with self.assertRaises(UiaError):
            session.element_center(0)

    def _element_snapshot(
        self,
        element,
        *,
        rect=(0, 0, 10, 10),
        enabled=True,
        offscreen=False,
    ) -> UiaSession:
        """Build a one-element snapshot around an arbitrary fake element."""

        window = WindowInfo(
            hwnd=1,
            title="x",
            class_name="c",
            pid=1,
            process_name="p.exe",
            process_path="C:\\p.exe",
            rect=None,
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )
        record = ElementRecord(
            index=0,
            depth=0,
            element=element,
            control_type=0,
            control_type_name="Button",
            name="x",
            automation_id="",
            class_name="",
            rect=rect,
            enabled=enabled,
            offscreen=offscreen,
            focused=False,
            value="",
            actions=("invoke",),
        )
        session = UiaSession()
        session._snapshot = Snapshot(
            window=window, generation=1, view="control", records=[record]
        )
        return session

    def test_element_center_rereads_moved_bounds(self) -> None:
        element = types.SimpleNamespace(
            CurrentIsEnabled=True,
            CurrentIsOffscreen=False,
            CurrentBoundingRectangle=types.SimpleNamespace(
                left=100, top=200, right=300, bottom=400
            ),
        )
        session = self._element_snapshot(element)
        self.assertEqual(session.element_center(0), (200, 300))

    def test_element_center_rejects_stale_element(self) -> None:
        session = self._element_snapshot(object())
        with self.assertRaises(UiaError):
            session.element_center(0)

    def test_element_center_rereads_offscreen_and_disabled(self) -> None:
        offscreen = types.SimpleNamespace(
            CurrentIsEnabled=True,
            CurrentIsOffscreen=True,
            CurrentBoundingRectangle=types.SimpleNamespace(
                left=0, top=0, right=10, bottom=10
            ),
        )
        with self.assertRaises(UiaError):
            self._element_snapshot(offscreen).element_center(0)

        disabled = types.SimpleNamespace(
            CurrentIsEnabled=False,
            CurrentIsOffscreen=False,
            CurrentBoundingRectangle=types.SimpleNamespace(
                left=0, top=0, right=10, bottom=10
            ),
        )
        with self.assertRaises(UiaError):
            self._element_snapshot(disabled).element_center(0)

    def test_snapshot_text_mentions_generation_and_refresh_rule(self) -> None:
        window = WindowInfo(
            hwnd=1,
            title="x",
            class_name="c",
            pid=1,
            process_name="p.exe",
            process_path="C:\\p.exe",
            rect=None,
            minimized=False,
            visible=True,
            tool_window=False,
            z_order=0,
        )
        snapshot = Snapshot(window=window, generation=7, view="control")
        text = snapshot.format_text()
        self.assertIn("state_id=7", text)
        self.assertIn("generation=7", text)
        self.assertIn("valid only for this state_id", text)


class StdioIntegrationTests(unittest.TestCase):
    @WINDOWS_ONLY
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
            json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line
        ]
        by_id = {response["id"]: response for response in responses}
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "computer-use-windows")
        self.assertEqual(len(by_id[2]["result"]["tools"]), 10)
        self.assertFalse(by_id[3]["result"]["isError"])
        listing = by_id[3]["result"]["content"][0]["text"]
        # CI desktops may legitimately expose no visible top-level windows.
        self.assertTrue("windows=" in listing or "No visible top-level windows" in listing)
        self.assertEqual(by_id[4]["result"], {})


def _iter_png_chunks(data: bytes):
    position = 8
    while position < len(data):
        length = int.from_bytes(data[position : position + 4], "big")
        kind = data[position + 4 : position + 8]
        payload = data[position + 8 : position + 8 + length]
        yield kind, payload
        position += 12 + length


def _parse_ihdr(payload: bytes) -> tuple[int, int, int, int]:
    return (
        int.from_bytes(payload[0:4], "big"),
        int.from_bytes(payload[4:8], "big"),
        payload[8],
        payload[9],
    )


if __name__ == "__main__":
    unittest.main()
