"""Parse keyboard shortcut strings into Windows virtual-key strokes.

The parser keeps the platform-specific character lookup injectable so the
mapping logic can be tested without touching the Windows keyboard layout.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from typing import Callable

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B

# Modifiers are pressed in this order and released in reverse order.
MODIFIER_ORDER = (VK_CONTROL, VK_SHIFT, VK_MENU, VK_LWIN)

MODIFIER_ALIASES = {
    "ctrl": VK_CONTROL,
    "control": VK_CONTROL,
    "alt": VK_MENU,
    "shift": VK_SHIFT,
    "win": VK_LWIN,
    "super": VK_LWIN,
    "cmd": VK_LWIN,
    "meta": VK_LWIN,
}

KEY_ALIASES = {
    "return": 0x0D,
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "back": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "pause": 0x13,
    "capslock": 0x14,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "apps": 0x5D,
    "menu": 0x5D,
}

# Navigation and editing keys need KEYEVENTF_EXTENDEDKEY for correct behavior.
CHARACTER_ALIASES = {
    "plus": "+",
    "minus": "-",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "backslash": "\\",
}

EXTENDED_KEYS = frozenset(
    {
        0x21,  # Page Up
        0x22,  # Page Down
        0x23,  # End
        0x24,  # Home
        0x25,  # Left
        0x26,  # Up
        0x27,  # Right
        0x28,  # Down
        0x2C,  # Print Screen
        0x2D,  # Insert
        0x2E,  # Delete
        0x5B,  # Left Windows
        0x5C,  # Right Windows
        0x5D,  # Application/Menu
        0x6F,  # Numpad divide
        0x90,  # Num Lock
        0xA3,  # Right Control
        0xA5,  # Right Alt
    }
)


@dataclass(frozen=True)
class KeyStroke:
    """A virtual-key press with its modifier keys."""

    virtual_key: int
    modifiers: tuple[int, ...]
    extended: bool = False


def _windows_vk_scan(character: str) -> int:
    """Return ``VkKeyScanW`` for one BMP character, or -1 when unavailable."""

    if len(character) != 1:
        raise ValueError("VkKeyScanW expects exactly one character")
    code_unit = ord(character)
    if code_unit > 0xFFFF:
        raise ValueError(
            "non-BMP characters cannot be expressed as a single virtual key; "
            "use type_text instead"
        )
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.VkKeyScanW.argtypes = [ctypes.c_uint16]
    user32.VkKeyScanW.restype = ctypes.c_short
    return int(user32.VkKeyScanW(code_unit))


def _scan_with_fallback(character: str, vk_scan: Callable[[str], int] | None) -> int:
    """Resolve a printable character to a VkKeyScan-style value."""

    if vk_scan is not None:
        return int(vk_scan(character))
    try:
        return _windows_vk_scan(character)
    except (AttributeError, OSError):
        return -1


def _split_tokens(combo: str) -> list[str]:
    """Split a shortcut while treating a trailing ``+`` as a literal key."""

    stripped = combo.strip()
    if not stripped:
        raise ValueError("key combination is empty")
    if stripped == "+":
        return ["+"]
    tokens = stripped.split("+")
    if tokens and tokens[-1] == "":
        tokens = tokens[:-1]
        if tokens and tokens[-1] == "":
            tokens[-1] = "+"
        else:
            tokens.append("+")
    return [token.strip() for token in tokens if token.strip()]


def parse_key_combo(
    combo: str, vk_scan: Callable[[str], int] | None = None
) -> KeyStroke:
    """Parse a combination such as ``ctrl+shift+s`` or ``alt+f4``.

    Args:
        combo: Shortcut text; named keys are case-insensitive.
        vk_scan: Optional character-to-VkKeyScan function used by tests.

    Returns:
        A ``KeyStroke`` describing the main key and modifiers.

    Raises:
        ValueError: If the text is empty, has multiple main keys, or names an
            unknown key.
    """

    tokens = _split_tokens(combo)
    modifiers: set[int] = set()
    main_token: str | None = None
    main_vk: int | None = None
    implicit_modifier_bits = 0

    for token in tokens:
        lowered = token.lower()
        if lowered in MODIFIER_ALIASES:
            modifiers.add(MODIFIER_ALIASES[lowered])
            continue
        if main_token is not None:
            raise ValueError(
                f"key combination {combo!r} contains more than one main key"
            )
        main_token = token

        if lowered in KEY_ALIASES:
            main_vk = KEY_ALIASES[lowered]
        elif len(lowered) >= 2 and lowered[0] == "f" and lowered[1:].isdigit():
            number = int(lowered[1:])
            if not 1 <= number <= 24:
                raise ValueError(f"function key out of range: {token!r}")
            main_vk = 0x70 + number - 1
        elif token.isascii() and token.isalnum() and len(token) == 1:
            # Shortcut notation uses uppercase letters for readability
            # (Ctrl+S), not to imply Shift.  Letters and digits have stable
            # virtual-key codes independent of the keyboard layout.
            main_vk = ord(token.upper())
            implicit_modifier_bits = 0
        elif len(token) == 1 or lowered in CHARACTER_ALIASES:
            character = token if len(token) == 1 else CHARACTER_ALIASES[lowered]
            scanned = _scan_with_fallback(character, vk_scan)
            if scanned < 0:
                raise ValueError(f"character {token!r} cannot be typed on this layout")
            main_vk = scanned & 0xFF
            implicit_modifier_bits = (scanned >> 8) & 0xFF
        else:
            raise ValueError(f"unknown key name: {token!r}")

    if main_vk is None:
        raise ValueError(f"key combination {combo!r} has no main key")

    # VkKeyScan reports Shift/Ctrl/Alt needed to produce the character.
    if implicit_modifier_bits & 1:
        modifiers.add(VK_SHIFT)
    if implicit_modifier_bits & 2:
        modifiers.add(VK_CONTROL)
    if implicit_modifier_bits & 4:
        modifiers.add(VK_MENU)

    ordered = tuple(key for key in MODIFIER_ORDER if key in modifiers)
    return KeyStroke(main_vk, ordered, main_vk in EXTENDED_KEYS)
