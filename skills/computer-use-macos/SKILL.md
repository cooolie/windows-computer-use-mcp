---
name: computer-use-macos
description: Control local macOS applications through the installed Computer Use (macOS) MCP tools. Use for GUI work that is not better served by a dedicated API, connector, or CLI.
---

# Computer Use (macOS)

This skill drives a native macOS MCP server built on Accessibility
(`AXUIElement`), CoreGraphics (`CGEvent`), and `screencapture` with ImageIO
resizing. Use the tools whose names contain `computer-use-macos` (normally
`mcp__computer-use-macos__*`; a plugin installation may use a longer prefix).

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

- `list_apps`: discover visible and minimized top-level windows by window ID
  (`wid`), pid, app name, bundle ID, title, and screen rectangle.
- `get_app_state`: activate the app, restore/raise the target window, return
  its Accessibility (`AXUIElement`) tree, capture a screenshot, and return
  `state_id`.
- `click`: click by `element_index` (with `state_id`), or by absolute Quartz
  screen points.
- `set_value`: replace an editable element's value (requires `state_id`);
  writes `AXValue` directly when settable, otherwise focuses, selects all
  (`AXSelectedTextRange` or `Cmd+A`), and types the replacement.
- `type_text`: type Unicode text into the focused control.
- `press_key`: send a key or combination such as `Return`, `Tab`, `cmd+c`,
  `cmd+w`, or `cmd+shift+s`.
- `scroll`: scroll at an element (with `state_id`) or coordinate.
- `drag`: drag between two Quartz screen coordinates.
- `select_text`: select matching text inside an element with writable
  `AXSelectedTextRange` (requires `state_id`).
- `perform_secondary_action`: invoke an accessibility action explicitly listed
  in the element's `actions` field (requires `state_id`). Never guess an action
  name.

## App targeting

- `app` accepts an application/process name (`Safari`, `Notes`), a bundle ID
  (`com.apple.Safari`), a window title or title substring, or a window ID
  (`5975` or `0x1757`).
- `get_app_state` restores minimized windows and brings the app to the
  foreground. It targets existing windows only; if the app is not running,
  start it with `open -a ...` first.
- If targeting by name fails, call `list_apps` and retry with the `wid` or
  exact app name / bundle ID.

## Coordinates and screenshots

- Element rectangles and `click`/`scroll`/`drag` coordinates are absolute
  Quartz screen points across all displays (origin at the top-left of the main
  display; multi-monitor coordinates can be negative).
- Element actions re-read the control's live `AXPosition`, `AXSize`,
  `AXEnabled`, and `AXHidden` attributes. If the control moved out of reach,
  became disabled, or disappeared, the action fails instead of using the
  snapshot-time location.
- A screenshot may be scaled down (and Retina 2x captures are normalized).
  `scale` is image pixels divided by screen points, so
  `screen = origin + image_pixel / scale`. Do not treat image pixels as screen
  coordinates.
- Screenshots capture the visible screen region, not an offscreen window. The
  server omits the screenshot when the target cannot be brought to the
  foreground, so it does not capture an unrelated window.
- Out-of-desktop coordinates are rejected, not clamped.

## Recovery

- If the accessibility tree is sparse (common in Electron/WebView/game apps),
  inspect the screenshot and act by coordinates.
- If an action reports a stale `state_id` or element index, call
  `get_app_state` again and use the new state.
- If macOS refuses accessibility or input, grant Accessibility permission
  (and Screen Recording permission for screenshots) to the host terminal or
  MCP runner in **System Settings > Privacy & Security**, then retry.
- In read-only mode (`COMPUTER_USE_MACOS_READ_ONLY=1`) only `list_apps` and
  `get_app_state` are listed. `get_app_state` does not activate the window and
  omits the screenshot unless the target is already frontmost.

## Safety

- Act only on the application the user asked you to control.
- Avoid destructive actions (closing unsaved documents, deleting data,
  submitting forms) unless the user explicitly requested them.
- Screenshots may contain sensitive local data; do not send them to external
  services or include them in reports without the user's approval.
