---
name: computer-use-windows
description: Control local Windows applications through the installed Computer Use (Windows) MCP tools. Use for GUI work that is not better served by a dedicated API, connector, or CLI.
---

# Computer Use (Windows)

This skill drives a native Windows MCP server built on UI Automation, SendInput,
and GDI screen capture. Use the tools whose names contain
`computer-use-windows` (normally `mcp__computer-use-windows__*`; a plugin
installation may use a longer prefix).

## Required observation and action loop

1. Start with `get_app_state` for the named application.
2. Read the accessibility text first. Use the screenshot when the tree is
   sparse or visual context matters.
3. Record the returned `state_id`. Pass it with every element action together
   with the latest `element_index`. Use coordinates only when the target is
   unavailable or unreliable through accessibility.
4. Perform one or more tightly related actions.
5. Call `get_app_state` again before deciding the next action. Each new call
   returns a new `state_id`, and old indices/state_ids are rejected.

## Tools

- `list_apps`: discover visible top-level windows by process name, title, hwnd,
  class, and screen rectangle.
- `get_app_state`: activate the app, return its accessibility tree, capture a
  screenshot, and return `state_id`.
- `click`: click by `element_index` (with `state_id`), or by absolute screen
  coordinates.
- `set_value`: replace an editable element's value (requires `state_id`);
  falls back to focus, select-all, and typing when no ValuePattern exists.
- `type_text`: type Unicode text into the focused control.
- `press_key`: send a key or combination such as `Return`, `Tab`,
  `ctrl+c`, `alt+f4`, or `ctrl+shift+s`.
- `scroll`: scroll at an element (with `state_id`) or coordinate.
- `drag`: drag between two screen coordinates.
- `select_text`: select matching text inside a TextPattern element (requires
  `state_id`).
- `perform_secondary_action`: invoke an accessibility action explicitly listed
  in the element's `actions` field (requires `state_id`). Never guess an action
  name.

## App targeting

- `app` accepts a process name (`notepad.exe`), a window title or title
  substring (`Untitled - Notepad`), or an hwnd (`0x000A0B2C`).
- `get_app_state` restores minimized windows and brings the app to the
  foreground. It targets existing windows only; if the app is not running,
  start it with the normal shell/CLI first.
- If targeting by name fails, call `list_apps` and retry with the hwnd or the
  exact process name.

## Coordinates and screenshots

- Element rectangles and `click`/`scroll`/`drag` coordinates are absolute
  physical screen pixels on the virtual desktop.
- Element actions re-read the control's current bounds, enabled state, and
  offscreen flag. If the control moved out of reach, became disabled, or
  disappeared, the action fails instead of using the snapshot-time location.
- A screenshot may be scaled down. `scale` is image pixels divided by screen
  pixels, so `screen = origin + image_pixel / scale`. Do not treat image pixels
  as screen coordinates.
- Screenshots capture the visible screen region, not an offscreen window. The
  server omits the screenshot when the target cannot be brought to the
  foreground, so it does not capture an unrelated window.
- Multi-monitor coordinates can be negative. Out-of-desktop coordinates are
  rejected, not clamped.

## Recovery

- If the accessibility tree is sparse (common in Chromium/Electron apps),
  inspect the screenshot and act by coordinates.
- If an action reports a stale `state_id` or element index, call
  `get_app_state` again and use the new state.
- If Windows rejects input, the target may be elevated (UIPI), the secure
  desktop may be active, or the session may be locked. The server refuses input
  when it cannot verify integrity. Report that to the user instead of retrying
  blindly.
- In read-only mode only `list_apps` and `get_app_state` are listed.
  `get_app_state` does not activate the window and omits the screenshot unless
  the target is already foreground.

## Safety

- Act only on the application the user asked you to control.
- Avoid destructive actions (closing unsaved documents, deleting data,
  submitting forms) unless the user explicitly requested them.
- Screenshots may contain sensitive local data; do not send them to external
  services or include them in reports without the user's approval.
