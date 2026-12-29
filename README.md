# Windows & macOS Computer Use MCP

[![tests](https://github.com/cooolie/windows-computer-use-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/cooolie/windows-computer-use-mcp/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A native Windows and macOS MCP server for desktop automation. It lets an MCP
client inspect and control ordinary desktop applications through native OS
APIs — no Node runtime or vendor-specific agent required:

- **Windows (`computer_use_windows`)**: UI Automation (`comtypes`), `SendInput`,
  and GDI screen capture.
- **macOS (`computer_use_macos`)**: Accessibility (`AXUIElement`), CoreGraphics
  (`CGEvent`), `NSRunningApplication`, and `screencapture` + ImageIO scaling —
  implemented in pure Python `ctypes` with **zero third-party runtime
  dependencies**.

## Features

- **Accessibility-first**: every `get_app_state` returns a compact accessibility
  tree with element indices, roles, names, values, bounds, and supported actions.
- **Ten identical tools on both OSes** for window discovery, snapshots,
  clicking, typing, key presses, scrolling, dragging, text selection, value
  setting, and accessibility actions.
- **State-safe element actions**: element indices are tied to the `state_id` of
  the snapshot that produced them. Bounds, enabled state, and visibility are
  re-read when an action runs, so a moved or vanished control fails instead of
  clicking a stale location.
- **DPI / Retina and multi-monitor aware**:
  - Windows uses absolute physical screen pixels across the virtual desktop.
  - macOS uses absolute Quartz logical screen points across all active displays,
    normalizing Retina 2x captures with an exact `scale` factor.
- **Safety checks**:
  - Windows: UIPI integrity preflight, top-level window hit testing, cursor
    verification, out-of-desktop coordinate rejection, and read-only mode.
  - macOS: TCC Accessibility / Screen Recording permission preflight, screen
    lock detection, z-order window hit testing, cursor verification, active
    display bounds checks, password redaction (`AXSecureTextField`), and
    read-only mode.
- **Minimal dependency footprint**: zero runtime dependencies on macOS; only
  `comtypes` on Windows.

## Requirements

### Windows

- Windows 10 or Windows 11, 64-bit.
- Python 3.9 or newer (CI tests 3.10 and 3.12).
- [`comtypes`](https://pypi.org/project/comtypes/) for UI Automation. Without
  it, `list_apps`, screenshots, and coordinate input still work; the
  accessibility tree is unavailable.

The server does not require administrator rights. It checks process token
integrity before sending input and refuses targets at a higher integrity level
(Windows UIPI). It cannot operate on the secure desktop (UAC prompt or lock
screen).

### macOS

- macOS 13+ (Apple Silicon arm64 and Intel x86_64).
- Python 3.9 or newer (works with stock `/usr/bin/python3` or Homebrew Python;
  no `pip install` dependencies required).
- Permissions in **System Settings > Privacy & Security** for the terminal or
  MCP host process:
  - **Accessibility**: required for reading `AXUIElement` trees and sending
    synthetic mouse/keyboard input.
  - **Screen & System Audio Recording**: required for window titles in
    `CGWindowList` and capturing screenshots.

## Install

```bash
git clone https://github.com/cooolie/windows-computer-use-mcp.git
cd windows-computer-use-mcp
python3 -m pip install -e .   # or `python -m pip install -e .` on Windows
```

Verify the test suite:

```bash
python3 -m unittest discover -s tests -v
```

### Configure an MCP client

Add a stdio server entry to your MCP client's configuration. For Claude Code,
the user-scope configuration lives in the top-level `mcpServers` object of
`~/.claude.json`.

#### Windows

```json
{
  "mcpServers": {
    "computer-use-windows": {
      "type": "stdio",
      "command": "C:\\path\\to\\python.exe",
      "args": ["-m", "computer_use_windows"],
      "env": {
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1"
      },
      "timeout": 120000
    }
  }
}
```

#### macOS

```json
{
  "mcpServers": {
    "computer-use-macos": {
      "type": "stdio",
      "command": "/usr/bin/python3",
      "args": ["-m", "computer_use_macos"],
      "env": {
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1"
      },
      "timeout": 120000
    }
  }
}
```

#### Run directly from a checkout (auto-dispatches Windows or macOS)

`bin/computer-use-mcp-server.py` automatically picks `computer_use_windows` on
Windows and `computer_use_macos` on macOS:

```json
{
  "command": "/usr/bin/python3",
  "args": ["/path/to/windows-computer-use-mcp/bin/computer-use-mcp-server.py"]
}
```

The server also includes `.claude-plugin/plugin.json` if you package it in a
Claude Code plugin marketplace.

### Optional Claude Code skills

The repository ships skills for both platforms:

```powershell
# Windows
Copy-Item skills\computer-use\SKILL.md `
  "$HOME\.claude\skills\computer-use-windows\SKILL.md"
```

```bash
# macOS
mkdir -p ~/.claude/skills/computer-use-macos
cp skills/computer-use-macos/SKILL.md \
  ~/.claude/skills/computer-use-macos/SKILL.md
```

Restart Claude Code. The tools appear as `mcp__computer-use-windows__*` or
`mcp__computer-use-macos__*`.

## Tools

| Tool | Purpose |
|---|---|
| `list_apps` | List visible (and minimized) top-level windows with process/bundle, title, ID (`hwnd` / `wid`), and bounds. |
| `get_app_state` | Activate a window, return its accessibility tree, and capture a screenshot. |
| `click` | Click an element center or absolute screen coordinates with optional modifiers. |
| `set_value` | Set a value via UIA `ValuePattern` / macOS `AXValue`, falling back to focus + select-all + typing. |
| `type_text` | Type Unicode text into the focused control. |
| `press_key` | Press a key or combination (`Return`, `ctrl+s` / `cmd+s`, `alt+f4` / `cmd+w`). |
| `scroll` | Scroll at an element or coordinate. |
| `drag` | Drag between two absolute screen coordinates. |
| `select_text` | Select matching text via UIA `TextPattern` or macOS `AXSelectedTextRange`. |
| `perform_secondary_action` | Invoke an action the element explicitly advertises. |

### Typical loop

1. `list_apps` to find the target window.
2. `get_app_state` with the app name, bundle ID (macOS), title, process, or
   window ID (`hwnd` / `wid`). Record the returned `state_id`.
3. Act on an `element_index` from that state, passing the same `state_id`.
4. Call `get_app_state` again before deciding the next action.

All element indices and `state_id` values expire on the next snapshot.

## Coordinates and screenshots

- **Windows**: coordinates are absolute physical screen pixels on the virtual
  desktop.
- **macOS**: coordinates are absolute Quartz logical screen points across all
  active displays. Multi-monitor coordinates may be negative on both OSes.
- Screenshots may be scaled down. The result reports `origin` and `scale`, where
  `scale` is image pixels divided by screen coordinates:
  `screen = origin + image_pixel / scale`.
- A screenshot captures the visible screen rectangle, not an offscreen window
  surface. If the target cannot be brought to the foreground, the screenshot is
  omitted rather than capturing an unrelated window.
- Accessibility trees from Chromium/Electron applications can be sparse; use
  the screenshot and coordinates when needed.

## Safety and limits

- The server targets existing windows; it does not launch applications. Start
  the app with the normal shell or CLI first.
- Set `COMPUTER_USE_WINDOWS_READ_ONLY=1` (Windows),
  `COMPUTER_USE_MACOS_READ_ONLY=1` (macOS), or `COMPUTER_USE_READ_ONLY=1`
  (macOS) to expose only `list_apps` and `get_app_state`. In read-only mode
  `get_app_state` does not activate the window and captures no screenshot
  unless the target is already foreground.
- Screenshots can contain sensitive data. Do not send them to external services
  or include them in reports without the user's approval.
- On Windows, input is refused when integrity levels cannot be read or the
  target is elevated above the server. On macOS, input is refused when the
  screen is locked or Accessibility / post-event permission is missing.
- The server is single-threaded and handles one tool call at a time.

See [SECURITY.md](SECURITY.md) for the security policy and private reporting
instructions.

## Project layout

```text
bin/computer-use-mcp-server.py   cross-platform checkout launcher
computer_use_windows/            Windows backend (UIA, SendInput, GDI)
  server.py                      MCP stdio loop and protocol handling
  schemas.py                     tool definitions and JSON schemas
  tools.py                       dispatch and tool implementations
  uia.py                         UI Automation snapshots and actions
  win32.py                       ctypes bindings
  apps.py                        window enumeration and activation
  input.py                       SendInput keyboard and mouse injection
  capture.py                     GDI screen capture
  keys.py                        key-combination parser
  png.py                         dependency-free PNG encoder
  geometry.py                    rectangle helpers
computer_use_macos/              macOS backend (AXUIElement, CGEvent, screencapture)
  server.py                      MCP stdio loop and protocol handling
  schemas.py                     tool definitions and JSON schemas
  tools.py                       dispatch and tool implementations
  ax.py                          AXUIElement snapshots and actions
  macos.py                       ctypes bindings (CoreFoundation/CoreGraphics/AX/AppKit/ImageIO)
  apps.py                        window enumeration and activation
  input.py                       CGEvent keyboard and mouse injection
  capture.py                     screencapture + ImageIO downscaling
  keys.py                        macOS key-combination parser
  png.py                         dependency-free PNG encoder/header parser
  geometry.py                    rectangle helpers
skills/computer-use/SKILL.md     Claude Code skill (Windows)
skills/computer-use-macos/SKILL.md Claude Code skill (macOS)
tests/                           unit and stdio integration tests
```

## Development

```bash
python3 -m pip install -e .
python3 -m unittest discover -s tests -v
```

The tests do not inject mouse or keyboard input. The stdio integration test
starts the server, performs the MCP handshake, lists tools, and calls
`list_apps`. GitHub Actions runs the suite on `windows-latest` and
`macos-latest` with Python 3.10 and 3.12.

## License

MIT. See [LICENSE](LICENSE).
