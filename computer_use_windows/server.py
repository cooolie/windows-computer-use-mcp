"""Minimal MCP stdio server for Windows desktop automation.

The server speaks newline-delimited JSON-RPC (and also accepts Content-Length
framing for clients that use it) and exposes the tools in ``tools.py``.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from typing import Any, BinaryIO, Iterator

from . import __version__, win32
from .schemas import TOOLS
from .tools import ToolContext, ToolError

SERVER_NAME = "computer-use-windows"
DEFAULT_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {"2024-10-07", "2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
)
SERVER_INSTRUCTIONS = (
    "Windows desktop computer use. Call get_app_state for the target app before "
    "acting, read the accessibility tree first, and use element_index from the "
    "latest state. Element indices expire on the next get_app_state call. "
    "Coordinates are absolute physical screen pixels; screenshots may be scaled."
)
DEBUG = os.environ.get("COMPUTER_USE_WINDOWS_DEBUG", "") == "1"
# Claude Code closes a stdio connection when one stdout line exceeds 16 MiB;
# keep a 12 MiB safety margin for the JSON envelope.
MAX_STDOUT_BYTES = 12 * 1024 * 1024


def encode_message(response: dict[str, Any]) -> bytes:
    """Encode one JSON-RPC response as a newline-delimited UTF-8 line.

    ``ensure_ascii=True`` escapes unpaired surrogates (for example in a process
    name read from NTFS), which would otherwise make UTF-8 encoding raise and
    terminate the server.  Oversized responses are replaced by a short error.
    """

    encoded = (
        json.dumps(response, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        + b"\n"
    )
    if len(encoded) <= MAX_STDOUT_BYTES:
        return encoded

    fallback = {
        "jsonrpc": "2.0",
        "id": response.get("id"),
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Computer Use (Windows) error: response exceeded the safe "
                        "stdio size; retry with a smaller screenshot or tree."
                    ),
                }
            ],
            "isError": True,
        },
    }
    return (
        json.dumps(fallback, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        + b"\n"
    )


def _log(message: str) -> None:
    """Write a debug line to stderr without touching the MCP stdout stream."""

    if DEBUG:
        sys.stderr.write(f"[computer-use-windows] {message}\n")
        sys.stderr.flush()


def iter_messages(stream: BinaryIO) -> Iterator[bytes]:
    """Yield JSON-RPC messages using newline or Content-Length framing."""

    while True:
        line = stream.readline()
        if not line:
            return
        if not line.strip():
            continue
        if line.lower().startswith(b"content-length:"):
            try:
                length = int(line.split(b":", 1)[1].strip())
            except ValueError:
                continue
            while True:
                header = stream.readline()
                if header in (b"", b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            if body:
                yield body
            continue
        yield line.rstrip(b"\r\n")


class McpServer:
    """Handle MCP requests and own the stdio loop."""

    def __init__(self, context: ToolContext) -> None:
        self.context = context
        self.stopping = False

    def _error(self, request_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }

    def _tool_error(self, request_id: Any, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [{"type": "text", "text": message}],
                "isError": True,
            },
        }

    def handle(self, request: dict[str, Any]) -> dict[str, Any] | None:
        """Handle one JSON-RPC request; return None for notifications."""

        if not isinstance(request, dict):
            return self._error(None, -32600, "Invalid request")
        method = request.get("method")
        request_id = request.get("id")
        if request_id is None:
            if method == "exit":
                self.stopping = True
            return None
        if not isinstance(method, str):
            return self._error(request_id, -32600, "Invalid request")

        params = request.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._error(request_id, -32602, "params must be an object")

        if method == "initialize":
            requested = params.get("protocolVersion")
            # Claude Code rejects legacy responses that advertise a version at
            # or beyond its 2026-07-28 probe; fall back to the newest legacy
            # version this server implements.
            protocol = (
                requested
                if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": protocol,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": __version__},
                    "instructions": SERVER_INSTRUCTIONS,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}

        if method == "tools/list":
            tools = TOOLS
            if getattr(self.context, "read_only", False):
                allowed = {"list_apps", "get_app_state"}
                tools = [tool for tool in TOOLS if tool["name"] in allowed]
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"tools": tools},
            }

        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(name, str) or not name:
                return self._error(request_id, -32602, "tools/call requires a tool name")
            if not isinstance(arguments, dict):
                return self._error(request_id, -32602, "arguments must be an object")
            try:
                result = self.context.dispatch(name, arguments)
            except ToolError as exc:
                return self._tool_error(request_id, f"Computer Use (Windows) error: {exc}")
            except Exception as exc:  # Keep the MCP session alive on unexpected failures.
                if DEBUG:
                    traceback.print_exc(file=sys.stderr)
                return self._tool_error(
                    request_id,
                    f"Computer Use (Windows) internal error: {type(exc).__name__}: {exc}",
                )
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"content": result.content, "isError": result.is_error},
            }

        if method in {"resources/list", "prompts/list"}:
            key = "resources" if method == "resources/list" else "prompts"
            return {"jsonrpc": "2.0", "id": request_id, "result": {key: []}}

        if method in {"logging/setLevel", "notifications/initialized"}:
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}

        if method == "shutdown":
            return {"jsonrpc": "2.0", "id": request_id, "result": None}

        return self._error(request_id, -32601, f"Method not found: {method}")

    def serve(self) -> int:
        """Read requests from stdin and write responses to stdout until EOF."""

        for raw in iter_messages(sys.stdin.buffer):
            try:
                request = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError as exc:
                response = self._error(None, -32700, f"Parse error: {exc}")
            else:
                response = self.handle(request)
            if response is not None:
                try:
                    encoded = encode_message(response)
                except Exception as exc:
                    _log(f"response encoding failed: {type(exc).__name__}: {exc}")
                    encoded = encode_message(
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {
                                "code": -32603,
                                "message": f"Response encoding failed: {type(exc).__name__}",
                            },
                        }
                    )
                try:
                    sys.stdout.buffer.write(encoded)
                    sys.stdout.buffer.flush()
                except BrokenPipeError:
                    return 0
            if self.stopping:
                break
        return 0


def main() -> int:
    """Run the Windows computer-use MCP server."""

    if os.name != "nt":
        sys.stderr.write("computer-use-windows requires Windows.\n")
        return 2
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    dpi_level = win32.enable_dpi_awareness()
    _log(f"starting {SERVER_NAME} {__version__} dpi_awareness={dpi_level}")
    if dpi_level not in (2, -1):
        sys.stderr.write(
            "computer-use-windows: warning: process is not per-monitor DPI aware; "
            "UIA bounds and mouse coordinates may not line up.\n"
        )
        sys.stderr.flush()
    return McpServer(ToolContext()).serve()
