#!/usr/bin/env python3
"""Stdio entry point for the Windows computer-use MCP server.

Run with ``python bin/computer-use-mcp-server.py``.  The server writes only
JSON-RPC messages to stdout; diagnostics go to stderr.
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from computer_use_windows.server import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
