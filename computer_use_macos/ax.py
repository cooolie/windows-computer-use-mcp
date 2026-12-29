"""macOS Accessibility (AXUIElement) adapter for snapshots and element actions."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from . import apps as apps_module, macos
from .apps import WindowInfo
from .geometry import Rect

MAX_FIELD_CHARS = 500
_POPUP_ROLES = frozenset({"AXMenu", "AXMenuItem", "AXPopover", "AXSheet"})

# Roles that are primarily structural containers in control/content views.
_CONTAINER_ROLES = frozenset(
    {
        "AXGroup",
        "AXScrollArea",
        "AXSplitGroup",
        "AXLayoutArea",
        "AXLayoutItem",
        "AXList",
        "AXOutline",
        "AXGenericElement",
        "AXUnknown",
    }
)

# Roles kept in content view even without explicit actions.
_CONTENT_ROLES = frozenset(
    {
        "AXWindow",
        "AXSheet",
        "AXDialog",
        "AXButton",
        "AXCheckBox",
        "AXRadioButton",
        "AXSwitch",
        "AXPopUpButton",
        "AXMenuButton",
        "AXMenuItem",
        "AXLink",
        "AXTextField",
        "AXTextArea",
        "AXSecureTextField",
        "AXComboBox",
        "AXSearchField",
        "AXStaticText",
        "AXHeading",
        "AXTab",
        "AXTabGroup",
        "AXSlider",
        "AXIncrementor",
        "AXDisclosureTriangle",
        "AXRow",
        "AXCell",
        "AXImage",
        "AXWebArea",
        "AXToolbar",
    }
)


def _clip(text: str, limit: int = MAX_FIELD_CHARS) -> str:
    """Bound a provider-controlled string before it reaches the MCP payload."""

    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _readable_role(role: str) -> str:
    """Turn ``AXButton`` into ``Button`` while preserving unknown roles."""

    if role.startswith("AX") and len(role) > 2:
        return role[2:]
    return role or "Unknown"


class AxError(RuntimeError):
    """Raised when macOS Accessibility cannot complete a request."""


class ValueAttributeUnavailable(AxError):
    """Raised when an element has no writable ``AXValue`` attribute."""


class AxUnavailable(AxError):
    """Raised when Accessibility permission or APIs are unavailable."""


@dataclass
class ElementRecord:
    """One AXUIElement captured in a state snapshot."""

    index: int
    depth: int
    element: Any
    role: str
    role_name: str
    subrole: str
    name: str
    identifier: str
    rect: tuple[int, int, int, int] | None
    enabled: bool
    offscreen: bool
    focused: bool
    value: str
    actions: tuple[str, ...]
    raw_actions: tuple[str, ...] = ()


@dataclass
class Snapshot:
    """A complete or truncated macOS Accessibility tree for one window."""

    window: WindowInfo
    generation: int
    view: str
    records: list[ElementRecord] = field(default_factory=list)
    nodes_truncated: bool = False
    depth_truncated: bool = False
    time_truncated: bool = False
    ax_available: bool = True

    def record(self, index: int) -> ElementRecord:
        """Return a record by index, raising a refresh-oriented error."""

        if index < 0 or index >= len(self.records):
            raise AxError(
                f"Element index {index} is not in state_id {self.generation}. "
                "Call get_app_state again and use an index from that result."
            )
        return self.records[index]

    def format_text(self) -> str:
        """Render the tree as compact text for the model."""

        header = [
            "Accessibility state (macOS)",
            f"state_id={self.generation} generation={self.generation} view={self.view} "
            f"elements={len(self.records)} "
            f"truncated={'yes' if self.nodes_truncated or self.depth_truncated or self.time_truncated else 'no'}",
        ]
        if not self.ax_available:
            header.append(
                "Accessibility is unavailable; use the screenshot and coordinates instead."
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
                f"{indent}[{record.index}] {record.role_name}",
                f"name={name!r}",
            ]
            if record.identifier:
                parts.append(f"id={_clip(record.identifier, 180)!r}")
            if record.subrole:
                parts.append(f"subrole={_clip(record.subrole, 120)!r}")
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


class AxSession:
    """Own macOS Accessibility snapshots, retained element refs, and action dispatch."""

    def __init__(self) -> None:
        self._snapshot: Snapshot | None = None
        self._retained_refs: list[int] = []
        self._generation = 0

    def __del__(self) -> None:
        try:
            self.clear()
        except Exception:
            pass

    @property
    def snapshot(self) -> Snapshot | None:
        """Return the most recent snapshot, if any."""

        return self._snapshot

    def clear(self) -> None:
        """Invalidate the element registry and release retained CoreFoundation refs."""

        self._snapshot = None
        refs = self._retained_refs
        self._retained_refs = []
        for ref in refs:
            try:
                macos.cf_release(ref)
            except Exception:
                pass

    # --- Low-level attribute accessors (overrideable in unit tests) ---

    def _copy_str(self, element: Any, attr: str) -> str:
        err, ref = macos.ax_copy_attribute(int(element), attr)
        if err != macos.kAXErrorSuccess or not ref:
            return ""
        try:
            return macos.cf_to_str(ref)
        finally:
            macos.cf_release(ref)

    def _copy_bool(self, element: Any, attr: str, default: bool) -> bool:
        err, ref = macos.ax_copy_attribute(int(element), attr)
        if err != macos.kAXErrorSuccess or not ref:
            return default
        try:
            return macos.cf_to_bool(ref, default)
        finally:
            macos.cf_release(ref)

    def _copy_value_text(
        self, element: Any, max_chars: int | None = None
    ) -> str:
        err, ref = macos.ax_copy_attribute(int(element), "AXValue")
        if err != macos.kAXErrorSuccess or not ref:
            return ""
        try:
            return macos.cf_value_to_text(ref, max_chars=max_chars)
        finally:
            macos.cf_release(ref)

    def _copy_rect(self, element: Any) -> tuple[int, int, int, int] | None:
        p_err, p_ref = macos.ax_copy_attribute(int(element), "AXPosition")
        s_err, s_ref = macos.ax_copy_attribute(int(element), "AXSize")
        pos = None
        size = None
        try:
            if p_err == macos.kAXErrorSuccess and p_ref:
                pos = macos.ax_value_get_point(p_ref)
            if s_err == macos.kAXErrorSuccess and s_ref:
                size = macos.ax_value_get_size(s_ref)
        finally:
            macos.cf_release(p_ref)
            macos.cf_release(s_ref)
        if pos is None or size is None:
            return None
        left = int(round(pos[0]))
        top = int(round(pos[1]))
        right = int(round(pos[0] + size[0]))
        bottom = int(round(pos[1] + size[1]))
        return (left, top, right, bottom)

    def _copy_children(self, element: Any) -> list[int]:
        """Return retained child ``AXUIElementRef`` pointers."""

        err, ref = macos.ax_copy_attribute(int(element), "AXChildren")
        if err != macos.kAXErrorSuccess or not ref:
            return []
        try:
            return macos.cf_array_elements(ref, retain=True)
        finally:
            macos.cf_release(ref)

    def _raw_action_names(self, element: Any) -> tuple[str, ...]:
        return tuple(macos.ax_copy_action_names(int(element)))

    def _is_settable(self, element: Any, attr: str) -> bool:
        return macos.ax_is_attribute_settable(int(element), attr)

    def _element_seen(
        self, element: Any, buckets: dict[int, list[int]]
    ) -> bool:
        """Cycle detection using ``CFHash`` + ``CFEqual``."""

        ref = int(element)
        digest = macos.cf_hash(ref)
        bucket = buckets.setdefault(digest, [])
        for existing in bucket:
            if macos.cf_equal(existing, ref):
                return True
        macos.cf_retain(ref)
        bucket.append(ref)
        return False

    def _release_seen(self, buckets: dict[int, list[int]]) -> None:
        for bucket in buckets.values():
            for ref in bucket:
                macos.cf_release(ref)
        buckets.clear()

    def _detect_actions(
        self, element: Any, role: str, raw_actions: tuple[str, ...]
    ) -> tuple[str, ...]:
        """Map macOS AX actions and settable attributes to canonical action names."""

        actions: list[str] = []
        raw_set = set(raw_actions)

        if "AXPress" in raw_set or "AXConfirm" in raw_set:
            actions.append("invoke")
            if role in {"AXCheckBox", "AXSwitch", "AXRadioButton"}:
                actions.append("toggle")
        if "AXPick" in raw_set or self._is_settable(element, "AXSelected"):
            actions.append("select")
        if (
            self._is_settable(element, "AXDisclosing")
            or self._is_settable(element, "AXExpanded")
            or (role == "AXDisclosureTriangle" and "AXPress" in raw_set)
        ):
            actions.extend(["expand", "collapse"])
        if self._is_settable(element, "AXValue"):
            actions.append("set_value")
        if self._is_settable(element, "AXSelectedTextRange"):
            actions.append("select_text")
        if "AXScrollToVisible" in raw_set:
            actions.append("scroll_into_view")
        if "AXShowMenu" in raw_set:
            actions.append("show_menu")
        if self._is_settable(element, "AXFocused"):
            actions.append("focus")
        return tuple(actions)

    def _resolve_root(self, window: WindowInfo) -> int:
        """Find and return a retained ``AXUIElementRef`` for *window*."""

        app_ref = macos.ax_create_application(window.pid, timeout_seconds=3.0)
        try:
            err, wins_ref = macos.ax_copy_attribute(app_ref, "AXWindows")
            if err == macos.kAXErrorSuccess and wins_ref:
                fallback = 0
                first_win = 0
                try:
                    for win_ref in macos.cf_array_elements(wins_ref):
                        if not first_win:
                            first_win = win_ref
                        wid = macos.ax_get_window_id(win_ref)
                        if window.window_id and wid == window.window_id:
                            return macos.cf_retain(win_ref)
                        if not fallback and window.title:
                            if self._copy_str(win_ref, "AXTitle") == window.title:
                                fallback = win_ref
                    chosen = fallback or first_win
                    if chosen:
                        return macos.cf_retain(chosen)
                finally:
                    macos.cf_release(wins_ref)

            for attr in ("AXFocusedWindow", "AXMainWindow"):
                f_err, f_ref = macos.ax_copy_attribute(app_ref, attr)
                if f_err == macos.kAXErrorSuccess and f_ref:
                    return f_ref

            # Fall back to the application element if no window element was exposed.
            return macos.cf_retain(app_ref)
        finally:
            macos.cf_release(app_ref)

    def _is_offscreen(
        self,
        rect: tuple[int, int, int, int] | None,
        hidden: bool,
        window_rect: Rect | None,
        desktop_rect: Rect | None,
    ) -> bool:
        if hidden:
            return True
        if rect is None:
            return False
        left, top, right, bottom = rect
        if right <= left or bottom <= top:
            return True
        elem_rect = Rect(left, top, right, bottom)
        if desktop_rect is not None and not desktop_rect.is_empty():
            if elem_rect.clamp(desktop_rect).is_empty():
                return True
        if window_rect is not None and not window_rect.is_empty():
            if elem_rect.clamp(window_rect).is_empty():
                return True
        return False

    def _should_include(
        self,
        view: str,
        depth: int,
        role: str,
        name: str,
        identifier: str,
        value: str,
        focused: bool,
        actions: tuple[str, ...],
    ) -> bool:
        if depth == 0 or view == "raw":
            return True
        if view == "content":
            if role in _CONTENT_ROLES:
                return True
            return bool(name or value or actions or focused)
        # Default "control" view: skip anonymous pure structural containers.
        if role in _CONTAINER_ROLES and not (name or identifier or value or actions or focused):
            return False
        return True

    def snapshot_window(
        self,
        window: WindowInfo,
        view: str = "control",
        max_depth: int = 8,
        max_nodes: int = 600,
        deadline_seconds: float = 20.0,
    ) -> Snapshot:
        """Capture a fresh macOS Accessibility tree and replace the element registry."""

        if view not in {"control", "raw", "content"}:
            raise AxError(f"Unsupported Accessibility view: {view!r}")
        if not 1 <= max_depth <= 20:
            raise AxError("max_depth must be between 1 and 20")
        if not 1 <= max_nodes <= 3000:
            raise AxError("max_nodes must be between 1 and 3000")
        if not macos.is_accessibility_trusted():
            raise AxUnavailable(
                "macOS Accessibility permission is not granted for this process. "
                "Enable it in System Settings > Privacy & Security > Accessibility."
            )

        self.clear()
        self._generation += 1
        snapshot = Snapshot(window=window, generation=self._generation, view=view)
        root = self._resolve_root(window)
        if not root:
            self._snapshot = snapshot
            raise AxError("macOS Accessibility returned no element for the window.")

        desktop_rect = None
        try:
            desktop_rect = macos.virtual_screen_rect()
        except OSError:
            desktop_rect = None

        seen_buckets: dict[int, list[int]] = {}
        new_retained: list[int] = []
        traversal_count = 0
        traversal_budget = max(200, max_nodes * 8)
        started = time.monotonic()

        def visit(element: Any, depth: int, owns_ref: bool) -> None:
            nonlocal traversal_count
            kept = False
            try:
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
                if not element:
                    return
                if self._element_seen(element, seen_buckets):
                    snapshot.nodes_truncated = True
                    return

                role = self._copy_str(element, "AXRole")
                subrole = self._copy_str(element, "AXSubrole")
                title = self._copy_str(element, "AXTitle")
                desc = self._copy_str(element, "AXDescription")
                placeholder = self._copy_str(element, "AXPlaceholderValue")
                name = _clip(title or desc or placeholder)
                identifier = _clip(self._copy_str(element, "AXIdentifier"))
                is_password = (
                    role == "AXSecureTextField" or subrole == "AXSecureTextField"
                )
                value = (
                    "(password)"
                    if is_password
                    else _clip(
                        self._copy_value_text(element, max_chars=MAX_FIELD_CHARS + 1)
                    )
                )
                raw_actions = self._raw_action_names(element)
                actions = self._detect_actions(element, role, raw_actions)
                focused = self._copy_bool(element, "AXFocused", False)

                if self._should_include(
                    view, depth, role, name, identifier, value, focused, actions
                ):
                    rect = self._copy_rect(element)
                    enabled = self._copy_bool(element, "AXEnabled", True)
                    hidden = self._copy_bool(element, "AXHidden", False)
                    offscreen = self._is_offscreen(
                        rect, hidden, window.rect, desktop_rect
                    )
                    if owns_ref and isinstance(element, int):
                        new_retained.append(element)
                        kept = True
                    snapshot.records.append(
                        ElementRecord(
                            index=len(snapshot.records),
                            depth=depth,
                            element=element,
                            role=role,
                            role_name=_readable_role(role),
                            subrole=subrole,
                            name=name,
                            identifier=identifier,
                            rect=rect,
                            enabled=enabled,
                            offscreen=offscreen,
                            focused=focused,
                            value=value,
                            actions=actions,
                            raw_actions=raw_actions,
                        )
                    )

                children = self._copy_children(element)
                if depth >= max_depth:
                    if children:
                        snapshot.depth_truncated = True
                        for child in children:
                            if isinstance(child, int):
                                macos.cf_release(child)
                    return

                for index, child in enumerate(children):
                    if (
                        traversal_count > traversal_budget
                        or time.monotonic() - started > deadline_seconds
                        or len(snapshot.records) >= max_nodes
                    ):
                        if time.monotonic() - started > deadline_seconds:
                            snapshot.time_truncated = True
                        else:
                            snapshot.nodes_truncated = True
                        for remaining in children[index:]:
                            if isinstance(remaining, int):
                                macos.cf_release(remaining)
                        break
                    visit(child, depth + 1, owns_ref=True)
            finally:
                if owns_ref and not kept and isinstance(element, int):
                    macos.cf_release(element)

        try:
            visit(root, 0, owns_ref=True)
        finally:
            self._release_seen(seen_buckets)

        self._retained_refs = new_retained
        self._snapshot = snapshot
        return snapshot

    def require_snapshot(self) -> Snapshot:
        """Return the latest snapshot or raise a refresh-oriented error."""

        if self._snapshot is None:
            raise AxError(
                "No accessibility state is loaded. Call get_app_state before "
                "using element indices."
            )
        return self._snapshot

    def _element(self, index: int) -> ElementRecord:
        record = self.require_snapshot().record(index)
        if not record.element:
            raise AxError(
                f"Element {index} is no longer valid. Call get_app_state again."
            )
        return record

    def _live_window_rect(self, window: WindowInfo) -> Rect | None:
        """Read the current window bounds for clipping scrollable document views."""

        try:
            return apps_module.refresh_window(window).rect
        except OSError:
            return window.rect

    def element_center(self, index: int) -> tuple[int, int]:
        """Re-read the element's live state and return its visible screen center.

        Scrollable macOS document views (such as ``AXTextArea`` or ``AXWebArea``)
        report their full unclipped virtual bounds; intersecting with the window
        and desktop bounds keeps the target point inside the visible viewport.
        """

        snapshot = self.require_snapshot()
        record = self._element(index)
        if not self._copy_bool(record.element, "AXEnabled", record.enabled):
            raise AxError(
                f"Element {index} is disabled; no click point is available. "
                "Call get_app_state again after the state changes."
            )
        hidden = self._copy_bool(record.element, "AXHidden", False)
        rect = self._copy_rect(record.element)
        if rect is None:
            raise AxError(
                f"Element {index} could not be re-read; it may have disappeared. "
                "Call get_app_state again and use the new state_id."
            )
        left, top, right, bottom = rect
        if hidden or right <= left or bottom <= top:
            raise AxError(
                f"Element {index} is offscreen or hidden; scroll it into view or use coordinates."
            )
        visible = Rect(left, top, right, bottom)
        desktop_rect = None
        try:
            desktop_rect = macos.virtual_screen_rect()
        except OSError:
            desktop_rect = None
        if desktop_rect is not None and not desktop_rect.is_empty():
            visible = visible.clamp(desktop_rect)
            if visible.is_empty():
                raise AxError(
                    f"Element {index} is offscreen or hidden; scroll it into view or use coordinates."
                )
        if record.role not in _POPUP_ROLES:
            window_rect = self._live_window_rect(snapshot.window)
            if window_rect is not None and not window_rect.is_empty():
                visible = visible.clamp(window_rect)
                if visible.is_empty():
                    raise AxError(
                        f"Element {index} is outside the visible window; scroll it into view or use coordinates."
                    )
        return visible.center

    def _focus_record(self, record: ElementRecord) -> None:
        if not self._copy_bool(record.element, "AXEnabled", record.enabled):
            raise AxError(f"Element {record.index} is disabled.")
        err = macos.ax_set_bool_attribute(int(record.element), "AXFocused", True)
        if err != macos.kAXErrorSuccess:
            raise AxError(
                f"Element {record.index} could not receive focus: "
                f"{macos.ax_error_message(err)}"
            )
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            if self._copy_bool(record.element, "AXFocused", False):
                return
            time.sleep(0.02)
        raise AxError(
            f"Focus did not reach element {record.index}; refusing keyboard input."
        )

    def focus(self, index: int) -> None:
        """Give keyboard focus to an element."""

        self._focus_record(self._element(index))

    def select_all(self, index: int) -> bool:
        """Select all text via ``AXSelectedTextRange``, returning False if unsupported."""

        record = self._element(index)
        if not self._is_settable(record.element, "AXSelectedTextRange"):
            return False
        text = self._copy_value_text(record.element)
        utf16_len = len(text.encode("utf-16-le", "surrogatepass")) // 2
        range_ref = macos.ax_value_create_range(0, utf16_len)
        try:
            err = macos.ax_set_attribute(
                int(record.element), "AXSelectedTextRange", range_ref
            )
            return err == macos.kAXErrorSuccess
        finally:
            macos.cf_release(range_ref)

    def set_value(self, index: int, value: str) -> None:
        """Replace an element value directly through ``AXValue``."""

        record = self._element(index)
        if "set_value" not in record.actions or not self._is_settable(
            record.element, "AXValue"
        ):
            raise ValueAttributeUnavailable(
                f"Element {index} has no writable AXValue; focus it and use type_text instead."
            )
        if not self._copy_bool(record.element, "AXEnabled", record.enabled):
            raise AxError(f"Element {index} is disabled.")
        cf_val = macos.cf_string(value)
        try:
            err = macos.ax_set_attribute(int(record.element), "AXValue", cf_val)
        finally:
            macos.cf_release(cf_val)
        if err != macos.kAXErrorSuccess:
            raise AxError(
                f"Element {index} rejected the value: {macos.ax_error_message(err)}"
            )

    def select_text(
        self, index: int, text: str, case_sensitive: bool = False
    ) -> None:
        """Find text inside an element and select the matching UTF-16 ``CFRange``."""

        record = self._element(index)
        if "select_text" not in record.actions or not self._is_settable(
            record.element, "AXSelectedTextRange"
        ):
            raise AxError(
                f"Element {index} does not expose a writable AXSelectedTextRange."
            )
        content = self._copy_value_text(record.element)
        haystack = content if case_sensitive else content.lower()
        needle = text if case_sensitive else text.lower()
        pos = haystack.find(needle)
        if pos < 0:
            raise AxError(f"Text {text!r} was not found in element {index}.")

        # macOS CFRange uses UTF-16 code units, not Python code points.
        utf16_loc = len(content[:pos].encode("utf-16-le", "surrogatepass")) // 2
        utf16_len = (
            len(content[pos : pos + len(text)].encode("utf-16-le", "surrogatepass"))
            // 2
        )
        range_ref = macos.ax_value_create_range(utf16_loc, utf16_len)
        try:
            err = macos.ax_set_attribute(
                int(record.element), "AXSelectedTextRange", range_ref
            )
        finally:
            macos.cf_release(range_ref)
        if err != macos.kAXErrorSuccess:
            raise AxError(
                f"Selecting text in element {index} failed: {macos.ax_error_message(err)}"
            )

    def perform(self, index: int, action: str) -> None:
        """Invoke a supported secondary accessibility action on an element."""

        record = self._element(index)
        if action not in record.actions:
            available = ", ".join(record.actions) if record.actions else "none"
            raise AxError(
                f"Element {index} does not expose action {action!r}; available: {available}."
            )
        el = int(record.element)
        raw_set = set(record.raw_actions)

        if action == "focus":
            self._focus_record(record)
            return

        if action == "invoke":
            ax_action = "AXPress" if "AXPress" in raw_set else "AXConfirm"
            err = macos.ax_perform_action(el, ax_action)
        elif action == "toggle":
            err = macos.ax_perform_action(el, "AXPress")
        elif action == "select":
            if "AXPick" in raw_set:
                err = macos.ax_perform_action(el, "AXPick")
            else:
                err = macos.ax_set_bool_attribute(el, "AXSelected", True)
        elif action in {"expand", "collapse"}:
            desired = action == "expand"
            if self._is_settable(record.element, "AXDisclosing"):
                err = macos.ax_set_bool_attribute(el, "AXDisclosing", desired)
            elif self._is_settable(record.element, "AXExpanded"):
                err = macos.ax_set_bool_attribute(el, "AXExpanded", desired)
            elif record.role == "AXDisclosureTriangle" and "AXPress" in raw_set:
                current = self._copy_bool(record.element, "AXValue", False)
                err = (
                    macos.ax_perform_action(el, "AXPress")
                    if current != desired
                    else macos.kAXErrorSuccess
                )
            else:
                raise AxError(f"Element {index} no longer supports {action!r}.")
        elif action == "scroll_into_view":
            err = macos.ax_perform_action(el, "AXScrollToVisible")
        elif action == "show_menu":
            err = macos.ax_perform_action(el, "AXShowMenu")
        else:
            raise AxError(f"Unsupported action: {action!r}")

        if err != macos.kAXErrorSuccess:
            raise AxError(
                f"Action {action!r} on element {index} failed: {macos.ax_error_message(err)}"
            )
