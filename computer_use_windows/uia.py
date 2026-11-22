"""UI Automation adapter for accessibility snapshots and element actions.

``comtypes`` is imported lazily so the MCP server can still start (and expose
screenshot/coordinate tools) when UI Automation is unavailable.
"""

from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import win32
from .apps import WindowInfo


# UIA returns misleading system messages for these HRESULTs; map the common
# ones to guidance the model can act on.
MAX_FIELD_CHARS = 500
_UNREAD = object()


def _clip(text: str, limit: int = MAX_FIELD_CHARS) -> str:
    """Bound a provider-controlled string before it reaches the MCP payload."""

    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


_HRESULT_MESSAGES = {
    0x80040200: "the element is disabled (UIA_E_ELEMENTNOTENABLED)",
    0x80040201: "the window or element is no longer available (UIA_E_ELEMENTNOTAVAILABLE)",
    0x80040204: "the requested pattern or property is not supported (UIA_E_NOTSUPPORTED)",
    0x80070057: "invalid argument or uncached property (E_INVALIDARG)",
    0x80070005: "access denied (E_ACCESSDENIED)",
    0x80004005: "UI Automation returned an unspecified failure (E_FAIL)",
}


def _com_error_message(error: Exception) -> str:
    """Return an actionable message for a COM/UIA exception."""

    hresult = getattr(error, "hresult", None)
    if hresult is not None:
        message = _HRESULT_MESSAGES.get(int(hresult) & 0xFFFFFFFF)
        if message:
            return message
    text = str(error)
    if "NULL COM pointer" in text:
        return "the UI Automation element is no longer valid"
    return text


class UiaError(RuntimeError):
    """Raised when UI Automation cannot complete a request."""


class ValuePatternUnavailable(UiaError):
    """Raised when an element has no writable value pattern."""


class UiaUnavailable(UiaError):
    """Raised when the comtypes UI Automation stack cannot be initialized."""


@dataclass
class ElementRecord:
    """One UI Automation element captured in a state snapshot."""

    index: int
    depth: int
    element: Any
    control_type: int
    control_type_name: str
    name: str
    automation_id: str
    class_name: str
    rect: tuple[int, int, int, int] | None
    enabled: bool
    offscreen: bool
    focused: bool
    value: str
    actions: tuple[str, ...]


@dataclass
class Snapshot:
    """A complete or truncated accessibility tree for one window."""

    window: WindowInfo
    generation: int
    view: str
    records: list[ElementRecord] = field(default_factory=list)
    nodes_truncated: bool = False
    depth_truncated: bool = False
    time_truncated: bool = False
    uia_available: bool = True

    def record(self, index: int) -> ElementRecord:
        """Return a record by index, raising a refresh-oriented error."""

        if index < 0 or index >= len(self.records):
            raise UiaError(
                f"Element index {index} is not in state_id {self.generation}. "
                "Call get_app_state again and use an index from that result."
            )
        return self.records[index]

    def format_text(self) -> str:
        """Render the tree as compact text for the model."""

        header = [
            "UI Automation state (Windows)",
            f"state_id={self.generation} generation={self.generation} view={self.view} "
            f"elements={len(self.records)} "
            f"truncated={'yes' if self.nodes_truncated or self.depth_truncated or self.time_truncated else 'no'}",
        ]
        if not self.uia_available:
            header.append(
                "UI Automation is unavailable; use the screenshot and coordinates instead."
            )
        if self.nodes_truncated:
            header.append("Node limit reached; increase max_nodes or target a smaller scope.")
        if self.depth_truncated:
            header.append("Depth limit reached; increase max_depth for deeper controls.")
        if self.time_truncated:
            header.append(
                "Time limit reached while reading the tree; the state is partial. "
                "Retry with a smaller max_nodes or use screenshot coordinates."
            )

        lines = header
        for record in self.records:
            indent = "  " * record.depth
            name = record.name.replace("\r", " ").replace("\n", " ")[:180]
            parts = [
                f"{indent}[{record.index}] {record.control_type_name}",
                f"name={name!r}",
            ]
            if record.automation_id:
                parts.append(f"id={_clip(record.automation_id, 180)!r}")
            if record.class_name:
                parts.append(f"class={_clip(record.class_name, 180)!r}")
            if record.rect:
                left, top, right, bottom = record.rect
                parts.append(f"rect=({left},{top},{right},{bottom})")
            if not record.enabled:
                parts.append("disabled")
            if record.offscreen:
                parts.append("offscreen")
            if record.focused:
                parts.append("focused")
            if record.value:
                value = record.value.replace("\r", " ").replace("\n", " ")[:180]
                parts.append(f"value={value!r}")
            if record.actions:
                parts.append(f"actions=[{','.join(record.actions)}]")
            lines.append(" ".join(parts))

        lines.append(
            "Element indices are valid only for this state_id; pass state_id with "
            "element actions and call get_app_state again after any new state."
        )
        return "\n".join(lines)


class UiaSession:
    """Own the UI Automation client, element registry, and action dispatch."""

    def __init__(self) -> None:
        self._automation: Any = None
        self._uia: Any = None
        self._walkers: dict[str, Any] = {}
        self._control_type_names: dict[int, str] = {}
        self._snapshot: Snapshot | None = None
        self._generation = 0

    @property
    def snapshot(self) -> Snapshot | None:
        """Return the most recent snapshot, if any."""

        return self._snapshot

    def clear(self) -> None:
        """Invalidate the element registry before a state request."""

        self._snapshot = None

    def _ensure(self) -> None:
        """Initialize the COM UI Automation client on first use."""

        if self._automation is not None:
            return
        try:
            # UIA clients are advised to use a multithreaded apartment.  The
            # flag must be set before comtypes is first imported; if another
            # module already imported it, keep the existing apartment.
            if "comtypes" not in sys.modules:
                sys.coinit_flags = 0
            import comtypes
            import comtypes.client

            # Importing comtypes initializes this thread using coinit_flags;
            # calling CoInitialize() here would request STA and fail on an MTA
            # thread with RPC_E_CHANGED_MODE.
            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as UIA

            self._uia = UIA
            try:
                automation = comtypes.client.CreateObject(
                    UIA.CUIAutomation8, interface=UIA.IUIAutomation2
                )
                # Keep a hung provider from blocking the stdio loop for the
                # provider's default 20 s transaction timeout.
                automation.ConnectionTimeout = 2000
                automation.TransactionTimeout = 10000
                self._automation = automation
            except Exception:
                self._automation = comtypes.client.CreateObject(
                    UIA.CUIAutomation, interface=UIA.IUIAutomation
                )
            self._walkers = {
                "control": self._automation.ControlViewWalker,
                "raw": self._automation.RawViewWalker,
                "content": self._automation.ContentViewWalker,
            }
            self._control_type_names = self._build_control_type_names()
        except Exception as exc:
            raise UiaUnavailable(
                "Windows UI Automation could not be initialized. Install the "
                f"'comtypes' Python package and retry: {_com_error_message(exc)}"
            ) from exc

    def _build_control_type_names(self) -> dict[int, str]:
        """Map UIA control type IDs to readable names."""

        names: dict[int, str] = {}
        suffix = "ControlTypeId"
        for key, value in vars(self._uia).items():
            if key.startswith("UIA_") and key.endswith(suffix):
                name = key[len("UIA_") : -len(suffix)]
                readable = "".join(
                    f" {character}" if character.isupper() else character for character in name
                ).strip()
                names[int(value)] = readable
        return names

    def _control_type_name(self, control_type: int) -> str:
        """Return a readable control type name with a numeric fallback."""

        return self._control_type_names.get(control_type, f"ControlType({control_type})")

    @staticmethod
    def _safe(call: Callable[[], Any], default: Any) -> Any:
        """Run a COM property read, returning a default on stale elements."""

        try:
            return call()
        except Exception:
            return default

    @staticmethod
    def _pointer_is_null(pointer: Any) -> bool:
        """Return True for a NULL COM interface pointer.

        comtypes' NULL pointers have falsy truthiness; ``pointer.value`` is a
        pointer object rather than an integer, so it is not used here.
        """

        if pointer is None:
            return True
        try:
            return not bool(pointer)
        except Exception:
            return True

    @staticmethod
    def _element_address(element: Any) -> int:
        """Return the COM interface address used to detect provider cycles."""

        try:
            return int(ctypes.cast(element, ctypes.c_void_p).value or 0)
        except Exception:
            return 0

    def _get_pattern(self, element: Any, pattern_id: int, interface: Any) -> Any:
        """Return a cast pattern interface, or None when unsupported."""

        try:
            pointer = element.GetCurrentPattern(pattern_id)
        except Exception:
            return None
        if self._pointer_is_null(pointer):
            return None
        try:
            return pointer.QueryInterface(interface)
        except Exception:
            return None

    def _detect_actions(self, element: Any) -> tuple[str, ...]:
        """Probe common patterns and return the action names the element supports."""

        actions: list[str] = []
        UIA = self._uia
        if self._get_pattern(element, UIA.UIA_InvokePatternId, UIA.IUIAutomationInvokePattern):
            actions.append("invoke")
        if self._get_pattern(element, UIA.UIA_TogglePatternId, UIA.IUIAutomationTogglePattern):
            actions.append("toggle")
        if self._get_pattern(
            element, UIA.UIA_SelectionItemPatternId, UIA.IUIAutomationSelectionItemPattern
        ):
            actions.append("select")
        if self._get_pattern(
            element,
            UIA.UIA_ExpandCollapsePatternId,
            UIA.IUIAutomationExpandCollapsePattern,
        ):
            actions.extend(["expand", "collapse"])
        if self._get_pattern(element, UIA.UIA_ValuePatternId, UIA.IUIAutomationValuePattern):
            actions.append("set_value")
        if self._get_pattern(element, UIA.UIA_TextPatternId, UIA.IUIAutomationTextPattern):
            actions.append("select_text")
        if self._get_pattern(
            element, UIA.UIA_ScrollItemPatternId, UIA.IUIAutomationScrollItemPattern
        ):
            actions.append("scroll_into_view")
        if self._safe(lambda: bool(element.CurrentIsKeyboardFocusable), False):
            actions.append("focus")
        return tuple(actions)

    def _read_value(self, element: Any, is_password: bool) -> str:
        """Read a ValuePattern string for editable or value-bearing controls."""

        if is_password:
            return "(password)"
        UIA = self._uia
        pattern = self._get_pattern(element, UIA.UIA_ValuePatternId, UIA.IUIAutomationValuePattern)
        if pattern is None:
            return ""
        return _clip(str(self._safe(lambda: pattern.CurrentValue, "") or ""))

    def snapshot_window(
        self,
        window: WindowInfo,
        view: str = "control",
        max_depth: int = 8,
        max_nodes: int = 600,
        deadline_seconds: float = 20.0,
    ) -> Snapshot:
        """Capture a fresh accessibility tree and replace the element registry.

        Only elements in the returned snapshot can be addressed by index until
        the next snapshot is taken.
        """

        self._ensure()
        walker = self._walkers.get(view)
        if walker is None:
            raise UiaError(f"Unsupported UIA view: {view!r}")
        if not 1 <= max_depth <= 20:
            raise UiaError("max_depth must be between 1 and 20")
        if not 1 <= max_nodes <= 3000:
            raise UiaError("max_nodes must be between 1 and 3000")

        if not win32.user32.IsWindow(window.hwnd):
            raise UiaError(
                "The target window no longer exists. Call list_apps and "
                "get_app_state again."
            )

        self._generation += 1
        snapshot = Snapshot(window=window, generation=self._generation, view=view)
        try:
            root = self._automation.ElementFromHandle(window.hwnd)
        except Exception as exc:
            self._snapshot = snapshot
            raise UiaError(
                f"UI Automation could not read the window: {_com_error_message(exc)}"
            ) from exc
        if root is None or self._pointer_is_null(root):
            self._snapshot = snapshot
            raise UiaError("UI Automation returned no element for the window.")

        visited_pointers: set[int] = set()
        traversal_count = 0
        traversal_budget = max(200, max_nodes * 8)
        started = time.monotonic()

        def visit(element: Any, depth: int) -> None:
            nonlocal traversal_count
            traversal_count += 1
            if traversal_count > traversal_budget:
                snapshot.nodes_truncated = True
                return
            if time.monotonic() - started > deadline_seconds:
                snapshot.time_truncated = True
                return
            if len(snapshot.records) >= max_nodes:
                snapshot.nodes_truncated = True
                return
            if self._pointer_is_null(element):
                return
            pointer = self._element_address(element)
            if pointer:
                if pointer in visited_pointers:
                    return
                visited_pointers.add(pointer)

            control_type = int(self._safe(lambda: element.CurrentControlType, 0) or 0)
            name = _clip(str(self._safe(lambda: element.CurrentName, "") or ""))
            actions = self._detect_actions(element)
            if control_type == 0 and not name and not actions and depth > 0:
                # Broken accessibility providers sometimes return invalid
                # child nodes; traverse them but do not expose them as actions.
                pass
            else:
                is_password = bool(self._safe(lambda: element.CurrentIsPassword, False))
                rect = self._safe(lambda: element.CurrentBoundingRectangle, None)
                rect_tuple = None
                if rect is not None:
                    rect_tuple = (
                        int(self._safe(lambda: rect.left, 0)),
                        int(self._safe(lambda: rect.top, 0)),
                        int(self._safe(lambda: rect.right, 0)),
                        int(self._safe(lambda: rect.bottom, 0)),
                    )
                snapshot.records.append(
                    ElementRecord(
                        index=len(snapshot.records),
                        depth=depth,
                        element=element,
                        control_type=control_type,
                        control_type_name=self._control_type_name(control_type),
                        name=name,
                        automation_id=_clip(
                            str(self._safe(lambda: element.CurrentAutomationId, "") or "")
                        ),
                        class_name=_clip(
                            str(self._safe(lambda: element.CurrentClassName, "") or "")
                        ),
                        rect=rect_tuple,
                        enabled=bool(self._safe(lambda: element.CurrentIsEnabled, True)),
                        offscreen=bool(self._safe(lambda: element.CurrentIsOffscreen, False)),
                        focused=bool(
                            self._safe(lambda: element.CurrentHasKeyboardFocus, False)
                        ),
                        value=self._read_value(element, is_password),
                        actions=actions,
                    )
                )

            if depth >= max_depth:
                try:
                    child = walker.GetFirstChildElement(element)
                    if child is not None and not self._pointer_is_null(child):
                        snapshot.depth_truncated = True
                except Exception:
                    pass
                return
            try:
                child = walker.GetFirstChildElement(element)
            except Exception:
                return
            sibling_addresses: set[int] = set()
            while child is not None:
                if self._pointer_is_null(child):
                    break
                if traversal_count > traversal_budget:
                    snapshot.nodes_truncated = True
                    break
                if time.monotonic() - started > deadline_seconds:
                    snapshot.time_truncated = True
                    break
                if len(snapshot.records) >= max_nodes:
                    snapshot.nodes_truncated = True
                    break
                address = self._element_address(child)
                if address and address in sibling_addresses:
                    # A provider returned a cyclic sibling chain; traversal
                    # would otherwise never make progress.
                    snapshot.nodes_truncated = True
                    break
                if address:
                    sibling_addresses.add(address)
                visit(child, depth + 1)
                child = self._safe(lambda: walker.GetNextSiblingElement(child), None)

        visit(root, 0)
        self._snapshot = snapshot
        return snapshot

    def element_center(self, index: int) -> tuple[int, int]:
        """Return the element's current screen center.

        Bounds are re-read at action time. The snapshot can be seconds old and
        a window may have moved, scrolled, or resized since; using the cached
        rectangle would click whatever now occupies the old location.
        """

        record = self._element(index)
        if bool(self._safe(lambda: record.element.CurrentIsOffscreen, record.offscreen)):
            raise UiaError(
                f"Element {index} is offscreen; scroll it into view or use coordinates."
            )
        if not bool(self._safe(lambda: record.element.CurrentIsEnabled, record.enabled)):
            raise UiaError(
                f"Element {index} is disabled; no click point is available. "
                "Call get_app_state again after the state changes."
            )
        rect = self._safe(lambda: record.element.CurrentBoundingRectangle, _UNREAD)
        if rect is _UNREAD:
            raise UiaError(
                f"Element {index} could not be re-read; it may have disappeared. "
                "Call get_app_state again and use the new state_id."
            )
        if rect is None:
            raise UiaError(f"Element {index} has no bounding rectangle.")
        left = int(self._safe(lambda: rect.left, 0))
        top = int(self._safe(lambda: rect.top, 0))
        right = int(self._safe(lambda: rect.right, 0))
        bottom = int(self._safe(lambda: rect.bottom, 0))
        if right <= left or bottom <= top:
            raise UiaError(f"Element {index} has an empty bounding rectangle.")
        return ((left + right) // 2, (top + bottom) // 2)

    def require_snapshot(self) -> Snapshot:
        """Return the latest snapshot or raise a refresh-oriented error."""

        if self._snapshot is None:
            raise UiaError(
                "No accessibility state is loaded. Call get_app_state before "
                "using element indices."
            )
        return self._snapshot

    def _element(self, index: int) -> ElementRecord:
        """Return a record and translate stale COM objects into a clear error."""

        record = self.require_snapshot().record(index)
        if not self._safe(lambda: bool(record.element), False):
            raise UiaError(
                f"Element {index} is no longer valid. Call get_app_state again."
            )
        return record

    def _focus_record(self, record: ElementRecord) -> None:
        """Give keyboard focus to a record, verifying that it actually arrived."""

        enabled = self._safe(lambda: bool(record.element.CurrentIsEnabled), record.enabled)
        if not enabled:
            raise UiaError(f"Element {record.index} is disabled.")
        try:
            record.element.SetFocus()
        except Exception as exc:
            raise UiaError(
                f"Element {record.index} could not receive focus: "
                f"{_com_error_message(exc)}"
            ) from exc
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            if self._safe(lambda: bool(record.element.CurrentHasKeyboardFocus), False):
                return
            time.sleep(0.02)
        raise UiaError(
            f"Focus did not reach element {record.index}; refusing keyboard input."
        )

    def focus(self, index: int) -> None:
        """Give keyboard focus to an element."""

        self._focus_record(self._element(index))

    def select_all(self, index: int) -> bool:
        """Select all text through TextPattern, returning False when unsupported."""

        record = self._element(index)
        UIA = self._uia
        pattern = self._get_pattern(
            record.element, UIA.UIA_TextPatternId, UIA.IUIAutomationTextPattern
        )
        if pattern is None:
            return False
        try:
            pattern.DocumentRange.Select()
            return True
        except Exception:
            return False

    def perform(self, index: int, action: str) -> None:
        """Invoke a supported secondary action on an element."""

        record = self._element(index)
        if action not in record.actions:
            available = ", ".join(record.actions) if record.actions else "none"
            raise UiaError(
                f"Element {index} does not expose action {action!r}; available: {available}."
            )
        UIA = self._uia
        try:
            if action == "invoke":
                pattern = self._get_pattern(
                    record.element, UIA.UIA_InvokePatternId, UIA.IUIAutomationInvokePattern
                )
                if pattern is None:
                    raise UiaError("InvokePattern disappeared; refresh the state.")
                pattern.Invoke()
            elif action == "toggle":
                pattern = self._get_pattern(
                    record.element, UIA.UIA_TogglePatternId, UIA.IUIAutomationTogglePattern
                )
                if pattern is None:
                    raise UiaError("TogglePattern disappeared; refresh the state.")
                pattern.Toggle()
            elif action == "select":
                pattern = self._get_pattern(
                    record.element,
                    UIA.UIA_SelectionItemPatternId,
                    UIA.IUIAutomationSelectionItemPattern,
                )
                if pattern is None:
                    raise UiaError("SelectionItemPattern disappeared; refresh the state.")
                pattern.Select()
            elif action in {"expand", "collapse"}:
                pattern = self._get_pattern(
                    record.element,
                    UIA.UIA_ExpandCollapsePatternId,
                    UIA.IUIAutomationExpandCollapsePattern,
                )
                if pattern is None:
                    raise UiaError("ExpandCollapsePattern disappeared; refresh the state.")
                if action == "expand":
                    pattern.Expand()
                else:
                    pattern.Collapse()
            elif action == "scroll_into_view":
                pattern = self._get_pattern(
                    record.element,
                    UIA.UIA_ScrollItemPatternId,
                    UIA.IUIAutomationScrollItemPattern,
                )
                if pattern is None:
                    raise UiaError("ScrollItemPattern disappeared; refresh the state.")
                pattern.ScrollIntoView()
            elif action == "focus":
                self._focus_record(record)
            else:
                raise UiaError(f"Unsupported action: {action!r}")
        except UiaError:
            raise
        except Exception as exc:
            raise UiaError(f"Action {action!r} on element {index} failed: {_com_error_message(exc)}") from exc

    def set_value(self, index: int, value: str) -> None:
        """Replace an element value through ValuePattern."""

        record = self._element(index)
        if "set_value" not in record.actions:
            raise ValuePatternUnavailable(
                f"Element {index} has no ValuePattern; focus it and use type_text instead."
            )
        UIA = self._uia
        pattern = self._get_pattern(
            record.element, UIA.UIA_ValuePatternId, UIA.IUIAutomationValuePattern
        )
        if pattern is None:
            raise ValuePatternUnavailable(
                f"Element {index} lost its ValuePattern; refresh the state."
            )
        if bool(self._safe(lambda: pattern.CurrentIsReadOnly, False)):
            raise UiaError(f"Element {index} is read-only.")
        try:
            pattern.SetValue(value)
        except Exception as exc:
            raise UiaError(f"Element {index} rejected the value: {_com_error_message(exc)}") from exc

    def select_text(self, index: int, text: str, case_sensitive: bool = False) -> None:
        """Find text inside a TextPattern element and select the matching range."""

        record = self._element(index)
        if "select_text" not in record.actions:
            raise UiaError(f"Element {index} does not expose TextPattern.")
        UIA = self._uia
        pattern = self._get_pattern(
            record.element, UIA.UIA_TextPatternId, UIA.IUIAutomationTextPattern
        )
        if pattern is None:
            raise UiaError(f"Element {index} lost its TextPattern; refresh the state.")
        try:
            document = pattern.DocumentRange
            match = document.FindText(text, False, not case_sensitive)
            if not match:
                # comtypes returns a NULL range pointer for "not found"; it is
                # falsey but is not None.
                raise UiaError(f"Text {text!r} was not found in element {index}.")
            match.Select()
            try:
                match.ScrollIntoView(True)
            except Exception:
                # Selection already succeeded; scrolling is a best-effort extra.
                pass
        except UiaError:
            raise
        except Exception as exc:
            raise UiaError(f"Selecting text in element {index} failed: {_com_error_message(exc)}") from exc
