"""MCP tool names, descriptions, and JSON input schemas for macOS."""

from __future__ import annotations

from typing import Any


TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_apps",
        "description": (
            "List visible and minimized top-level macOS application windows as "
            "window ID (wid), pid, process name, bundle ID, window title, and "
            "screen rectangle in Quartz logical points. Use this when the target "
            "application cannot be identified from its name or title."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "filter": {
                    "type": "string",
                    "description": "Optional case-insensitive title/process/bundle filter.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_app_state",
        "description": (
            "Activate a macOS application window, read its Accessibility "
            "(AXUIElement) tree, and capture a screenshot. The result includes "
            "state_id; pass it to every element action. Element indices are valid "
            "only for that state_id. Coordinates and element rectangles are "
            "absolute Quartz screen points; the screenshot may be scaled and "
            "reports its origin and scale (image pixels / screen points)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {
                    "type": "string",
                    "description": (
                        "Application to target: app/process name (Safari, Notes), "
                        "bundle ID (com.apple.Safari), window title (substring), "
                        "or window ID such as 5975 or 0x1757."
                    ),
                },
                "include_screenshot": {
                    "type": "boolean",
                    "default": True,
                    "description": "Capture a PNG screenshot of the window area.",
                },
                "include_accessibility": {
                    "type": "boolean",
                    "default": True,
                    "description": "Read the macOS Accessibility (AXUIElement) tree.",
                },
                "view": {
                    "type": "string",
                    "enum": ["control", "raw", "content"],
                    "default": "control",
                    "description": "Accessibility tree view filter.",
                },
                "max_depth": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 8,
                    "description": "Maximum accessibility tree depth.",
                },
                "max_nodes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3000,
                    "default": 600,
                    "description": "Maximum accessibility elements to return.",
                },
                "max_width": {
                    "type": "integer",
                    "minimum": 320,
                    "maximum": 2048,
                    "default": 1600,
                    "description": "Maximum screenshot width in pixels.",
                },
            },
            "required": ["app"],
            "additionalProperties": False,
        },
    },
    {
        "name": "click",
        "description": (
            "Click an accessibility element by element_index or click absolute "
            "Quartz screen coordinates (x, y). Prefer the latest element_index; "
            "use coordinates when the accessibility tree is sparse."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {
                    "type": "string",
                    "description": "Optional target app; activates it before clicking.",
                },
                "state_id": {
                    "type": "integer",
                    "minimum": 0,
                    "description": (
                        "Snapshot state_id from the latest get_app_state; required "
                        "when element_index is used."
                    ),
                },
                "element_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Index from the latest get_app_state result.",
                },
                "x": {"type": "integer", "description": "Absolute Quartz screen x point."},
                "y": {"type": "integer", "description": "Absolute Quartz screen y point."},
                "button": {
                    "type": "string",
                    "enum": ["left", "right", "middle"],
                    "default": "left",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3,
                    "default": 1,
                },
                "modifiers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Modifier keys held during the click, such as cmd, shift, "
                        "opt/alt, or ctrl."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "set_value",
        "description": (
            "Replace the value of an editable accessibility element. Writes "
            "AXValue directly when settable; otherwise verifies focus, selects "
            "all (AXSelectedTextRange or Cmd+A), and types the replacement."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional target app."},
                "state_id": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Snapshot state_id from the latest get_app_state.",
                },
                "element_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Index from the latest get_app_state result.",
                },
                "value": {"type": "string", "description": "Replacement text."},
            },
            "required": ["state_id", "element_index", "value"],
            "additionalProperties": False,
        },
    },
    {
        "name": "type_text",
        "description": (
            "Type Unicode text into the focused control of the target app. "
            "Newlines become Return and tabs become Tab."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional target app."},
                "text": {"type": "string", "description": "Text to type."},
                "interval_ms": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 1000,
                    "default": 0,
                    "description": "Delay between characters in milliseconds.",
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "press_key",
        "description": (
            "Press a key or combination in the target app, for example Return, "
            "Escape, cmd+c, cmd+w, or cmd+shift+s."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional target app."},
                "key": {"type": "string", "description": "Key or key combination."},
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 1,
                },
            },
            "required": ["key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "scroll",
        "description": (
            "Scroll at an accessibility element or absolute Quartz screen "
            "coordinate. 'down' scrolls the document toward its end."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional target app."},
                "state_id": {
                    "type": "integer",
                    "minimum": 0,
                    "description": (
                        "Snapshot state_id from the latest get_app_state; required "
                        "when element_index is used."
                    ),
                },
                "element_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Scroll at the center of this element.",
                },
                "x": {"type": "integer", "description": "Absolute Quartz screen x point."},
                "y": {"type": "integer", "description": "Absolute Quartz screen y point."},
                "direction": {
                    "type": "string",
                    "enum": ["up", "down", "left", "right"],
                    "default": "down",
                },
                "amount": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 3,
                    "description": "Scroll lines.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "drag",
        "description": (
            "Drag with the left mouse button between two Quartz screen coordinates."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional target app."},
                "from_x": {"type": "integer"},
                "from_y": {"type": "integer"},
                "to_x": {"type": "integer"},
                "to_y": {"type": "integer"},
                "duration_ms": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 5000,
                    "default": 300,
                },
            },
            "required": ["from_x", "from_y", "to_x", "to_y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "select_text",
        "description": (
            "Find text inside an accessibility element with writable "
            "AXSelectedTextRange and select the matching range."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional target app."},
                "state_id": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Snapshot state_id from the latest get_app_state.",
                },
                "element_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Index from the latest get_app_state result.",
                },
                "text": {"type": "string", "description": "Text to find and select."},
                "case_sensitive": {"type": "boolean", "default": False},
            },
            "required": ["state_id", "element_index", "text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "perform_secondary_action",
        "description": (
            "Invoke an accessibility action explicitly listed in the element's "
            "actions field, such as invoke, toggle, select, expand, collapse, "
            "scroll_into_view, show_menu, or focus. Never guess an action name."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional target app."},
                "state_id": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Snapshot state_id from the latest get_app_state.",
                },
                "element_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Index from the latest get_app_state result.",
                },
                "action": {
                    "type": "string",
                    "enum": [
                        "invoke",
                        "toggle",
                        "select",
                        "expand",
                        "collapse",
                        "scroll_into_view",
                        "show_menu",
                        "focus",
                    ],
                },
            },
            "required": ["state_id", "element_index", "action"],
            "additionalProperties": False,
        },
    },
]
