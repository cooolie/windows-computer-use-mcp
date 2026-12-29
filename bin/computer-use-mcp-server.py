#!/usr/bin/env python3
"""Cross-platform stdio entry point for the computer-use MCP server.

Automatically dispatches to the Windows (``computer_use_windows``) or macOS
(``computer_use_macos``) backend based on the current operating system.
The server writes only JSON-RPC messages to stdout; diagnostics go to stderr.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def main() -> int:
    if os.name == "nt":
        from computer_use_windows.server import main as win_main

        return win_main()
    if sys.platform == "darwin":
        from computer_use_macos.server import main as mac_main

        return mac_main()
    sys.stderr.write(
        f"computer-use-mcp-server supports Windows and macOS (current platform: {sys.platform}).\n"
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
