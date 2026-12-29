"""Parse keyboard shortcut strings into macOS virtual keycodes and CGEvent flags.

The parser uses macOS ANSI virtual keycodes (Carbon/HIToolbox ``kVK_*``) and
keeps character lookup injectable so mapping logic can be unit tested on any
platform.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

# macOS modifier virtual keycodes (HIToolbox/Events.h)
VK_COMMAND = 0x37
VK_SHIFT = 0x38
VK_OPTION = 0x3A
VK_CONTROL = 0x3B

# CoreGraphics CGEventFlags masks
FLAG_SHIFT = 1 << 17      # kCGEventFlagMaskShift
FLAG_CONTROL = 1 << 18    # kCGEventFlagMaskControl
FLAG_OPTION = 1 << 19     # kCGEventFlagMaskAlternate
FLAG_COMMAND = 1 << 20    # kCGEventFlagMaskCommand

MODIFIER_FLAG_MAP = {
    VK_CONTROL: FLAG_CONTROL,
    VK_SHIFT: FLAG_SHIFT,
    VK_OPTION: FLAG_OPTION,
    VK_COMMAND: FLAG_COMMAND,
}

# Modifiers are pressed in this order and released in reverse order.
MODIFIER_ORDER = (VK_CONTROL, VK_SHIFT, VK_OPTION, VK_COMMAND)

MODIFIER_ALIASES = {
    "ctrl": VK_CONTROL,
    "control": VK_CONTROL,
    "alt": VK_OPTION,
    "opt": VK_OPTION,
    "option": VK_OPTION,
    "shift": VK_SHIFT,
    "cmd": VK_COMMAND,
    "command": VK_COMMAND,
    "meta": VK_COMMAND,
    "super": VK_COMMAND,
    "win": VK_COMMAND,
}

# Named non-character keys (Carbon kVK_* constants).
KEY_ALIASES = {
    "return": 0x24,
    "enter": 0x24,
    "tab": 0x30,
    "space": 0x31,
    "backspace": 0x33,  # kVK_Delete (the macOS Backspace key)
    "back": 0x33,
    "escape": 0x35,
    "esc": 0x35,
    "delete": 0x75,     # kVK_ForwardDelete (Fn+Delete / Forward Delete)
    "del": 0x75,
    "forwarddelete": 0x75,
    "capslock": 0x39,
    "help": 0x72,
    "insert": 0x72,
    "ins": 0x72,
    "home": 0x73,
    "pageup": 0x74,
    "pgup": 0x74,
    "end": 0x77,
    "pagedown": 0x79,
    "pgdn": 0x79,
    "left": 0x7B,
    "right": 0x7C,
    "down": 0x7D,
    "up": 0x7E,
}

FUNCTION_KEYS = {
    1: 0x7A,
    2: 0x78,
    3: 0x63,
    4: 0x76,
    5: 0x60,
    6: 0x61,
    7: 0x62,
    8: 0x64,
    9: 0x65,
    10: 0x6D,
    11: 0x67,
    12: 0x6F,
    13: 0x69,
    14: 0x6B,
    15: 0x71,
    16: 0x6A,
    17: 0x40,
    18: 0x4F,
    19: 0x50,
    20: 0x5A,
}

# US ANSI letter and digit keycodes.
ALNUM_KEYCODES = {
    "a": 0x00,
    "s": 0x01,
    "d": 0x02,
    "f": 0x03,
    "h": 0x04,
    "g": 0x05,
    "z": 0x06,
    "x": 0x07,
    "c": 0x08,
    "v": 0x09,
    "b": 0x0B,
    "q": 0x0C,
    "w": 0x0D,
    "e": 0x0E,
    "r": 0x0F,
    "y": 0x10,
    "t": 0x11,
    "1": 0x12,
    "2": 0x13,
    "3": 0x14,
    "4": 0x15,
    "6": 0x16,
    "5": 0x17,
    "9": 0x19,
    "7": 0x1A,
    "8": 0x1C,
    "0": 0x1D,
    "o": 0x1F,
    "u": 0x20,
    "i": 0x22,
    "p": 0x23,
    "l": 0x25,
    "j": 0x26,
    "k": 0x28,
    "n": 0x2D,
    "m": 0x2E,
}

# Punctuation character -> (keycode, needs_shift) for US ANSI layout.
PUNCTUATION_KEYCODES: dict[str, tuple[int, bool]] = {
    "=": (0x18, False),
    "+": (0x18, True),
    "-": (0x1B, False),
    "_": (0x1B, True),
    "]": (0x1E, False),
    "}": (0x1E, True),
    "[": (0x21, False),
    "{": (0x21, True),
    "'": (0x27, False),
    '"': (0x27, True),
    ";": (0x29, False),
    ":": (0x29, True),
    "\\": (0x2A, False),
    "|": (0x2A, True),
    ",": (0x2B, False),
    "<": (0x2B, True),
    "/": (0x2C, False),
    "?": (0x2C, True),
    ".": (0x2F, False),
    ">": (0x2F, True),
    "`": (0x32, False),
    "~": (0x32, True),
    "!": (0x12, True),
    "@": (0x13, True),
    "#": (0x14, True),
    "$": (0x15, True),
    "%": (0x17, True),
    "^": (0x16, True),
    "&": (0x1A, True),
    "*": (0x1C, True),
    "(": (0x19, True),
    ")": (0x1D, True),
}

CHARACTER_ALIASES = {
    "plus": "+",
    "minus": "-",
    "equal": "=",
    "equals": "=",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "backslash": "\\",
    "semicolon": ";",
    "quote": "'",
    "grave": "`",
    "backtick": "`",
    "bracketleft": "[",
    "bracketright": "]",
}


@dataclass(frozen=True)
class KeyStroke:
    """A macOS virtual-key press with its modifier keycodes and CGEvent flags."""

    virtual_key: int
    modifiers: tuple[int, ...]
    flags: int = 0


def modifier_flags(modifiers: tuple[int, ...] | list[int]) -> int:
    """Combine modifier keycodes into a ``CGEventFlags`` bitmask."""

    mask = 0
    for key in modifiers:
        mask |= MODIFIER_FLAG_MAP.get(key, 0)
    return mask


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
    combo: str,
    key_lookup: Callable[[str], tuple[int, bool] | None] | None = None,
) -> KeyStroke:
    """Parse a combination such as ``cmd+shift+s``, ``ctrl+a``, or ``Return``.

    Args:
        combo: Shortcut text; named keys are case-insensitive.
        key_lookup: Optional ``(char) -> (keycode, needs_shift)`` override for
            tests or custom keyboard layouts.

    Returns:
        A ``KeyStroke`` describing the main keycode, ordered modifier keycodes,
        and combined ``CGEventFlags``.

    Raises:
        ValueError: If the text is empty, has multiple main keys, or names an
            unknown key.
    """

    tokens = _split_tokens(combo)
    modifiers: set[int] = set()
    main_token: str | None = None
    main_vk: int | None = None
    implicit_shift = False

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
            if number not in FUNCTION_KEYS:
                raise ValueError(f"function key out of range: {token!r}")
            main_vk = FUNCTION_KEYS[number]
        elif token.isascii() and token.isalnum() and len(token) == 1:
            # Shortcut notation writes Cmd+S for readability; uppercase letters
            # do not imply Shift.
            main_vk = ALNUM_KEYCODES[lowered]
        elif len(token) == 1 or lowered in CHARACTER_ALIASES:
            character = token if len(token) == 1 else CHARACTER_ALIASES[lowered]
            mapped = (
                key_lookup(character)
                if key_lookup is not None
                else PUNCTUATION_KEYCODES.get(character)
            )
            if mapped is None:
                raise ValueError(
                    f"character {token!r} cannot be mapped to a macOS virtual key; "
                    "use type_text for arbitrary Unicode characters"
                )
            main_vk, implicit_shift = mapped
        else:
            raise ValueError(f"unknown key name: {token!r}")

    if main_vk is None:
        raise ValueError(f"key combination {combo!r} has no main key")

    if implicit_shift:
        modifiers.add(VK_SHIFT)

    ordered = tuple(key for key in MODIFIER_ORDER if key in modifiers)
    return KeyStroke(main_vk, ordered, modifier_flags(ordered))
