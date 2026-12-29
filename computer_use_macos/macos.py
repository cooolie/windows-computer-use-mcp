"""Typed ctypes bindings for macOS frameworks used by this MCP server.

All framework handles are loaded lazily or guarded so platform-neutral modules
and unit tests can import this package on non-macOS hosts as well.  Every
``objc_msgSend`` call goes through an explicit ``CFUNCTYPE`` signature to stay
ABI-safe on both Apple Silicon (arm64) and Intel (x86_64).
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import sys
from typing import Any, Iterator

from .geometry import Rect

IS_MACOS = sys.platform == "darwin"

# CoreFoundation constants
kCFStringEncodingUTF8 = 0x08000100
kCFNumberSInt32Type = 3
kCFNumberSInt64Type = 4
kCFNumberFloat64Type = 6

# CoreGraphics window list options
kCGWindowListOptionAll = 0
kCGWindowListOptionOnScreenOnly = 1 << 0
kCGWindowListExcludeDesktopElements = 1 << 4
kCGNullWindowID = 0

# CoreGraphics event types
kCGEventLeftMouseDown = 1
kCGEventLeftMouseUp = 2
kCGEventRightMouseDown = 3
kCGEventRightMouseUp = 4
kCGEventMouseMoved = 5
kCGEventLeftMouseDragged = 6
kCGEventRightMouseDragged = 7
kCGEventKeyDown = 10
kCGEventKeyUp = 11
kCGEventFlagsChanged = 12
kCGEventOtherMouseDown = 25
kCGEventOtherMouseUp = 26
kCGEventOtherMouseDragged = 27

# CoreGraphics mouse buttons
kCGMouseButtonLeft = 0
kCGMouseButtonRight = 1
kCGMouseButtonCenter = 2

# CoreGraphics event fields & tap locations
kCGMouseEventClickState = 1
kCGEventSourceStateHIDSystemState = 1
kCGHIDEventTap = 0
kCGScrollEventUnitLine = 1

# CoreGraphics bitmap / interpolation constants
kCGImageAlphaPremultipliedLast = 1
kCGInterpolationHigh = 3

# NSApplicationActivationOptions
NSApplicationActivateAllWindows = 1 << 0
NSApplicationActivateIgnoringOtherApps = 1 << 1
NSApplicationActivationPolicyRegular = 0

# Accessibility (AXUIElement) value types
kAXValueTypeCGPoint = 1
kAXValueTypeCGSize = 2
kAXValueTypeCGRect = 3
kAXValueTypeCFRange = 4

# Accessibility error codes
kAXErrorSuccess = 0
AX_ERROR_MESSAGES = {
    -25200: "accessibility failure (kAXErrorFailure)",
    -25201: "illegal argument (kAXErrorIllegalArgument)",
    -25202: "element is no longer valid (kAXErrorInvalidUIElement)",
    -25203: "invalid observer (kAXErrorInvalidUIElementObserver)",
    -25204: "cannot complete request; target may be unresponsive or busy (kAXErrorCannotComplete)",
    -25205: "attribute is not supported by this element (kAXErrorAttributeUnsupported)",
    -25206: "action is not supported by this element (kAXErrorActionUnsupported)",
    -25207: "notification unsupported (kAXErrorNotificationUnsupported)",
    -25208: "not implemented (kAXErrorNotImplemented)",
    -25209: "notification already registered (kAXErrorNotificationAlreadyRegistered)",
    -25210: "notification not registered (kAXErrorNotificationNotRegistered)",
    -25211: "Accessibility API is disabled; grant Accessibility permission (kAXErrorAPIDisabled)",
    -25212: "no value available (kAXErrorNoValue)",
    -25213: "parameterized attribute unsupported (kAXErrorParameterizedAttributeUnsupported)",
    -25214: "not enough precision (kAXErrorNotEnoughPrecision)",
}


def ax_error_message(code: int) -> str:
    """Return an actionable description for an AXError code."""

    return AX_ERROR_MESSAGES.get(int(code), f"AXError({code})")


class CGPoint(ctypes.Structure):
    """2D floating-point coordinate in Quartz global display space."""

    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    """2D floating-point dimensions in Quartz global display space."""

    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    """Rectangle in Quartz global display space."""

    _fields_ = [("origin", CGPoint), ("size", CGSize)]


class CFRange(ctypes.Structure):
    """UTF-16 code-unit range used by ``AXSelectedTextRange``."""

    _fields_ = [("location", ctypes.c_long), ("length", ctypes.c_long)]


class _Frameworks:
    """Lazy container for macOS dynamic libraries and typed C functions."""

    def __init__(self) -> None:
        self._loaded = False
        self.cf: Any = None
        self.cg: Any = None
        self.ax: Any = None
        self.objc: Any = None
        self.appkit: Any = None
        self.imageio: Any = None
        self.libproc: Any = None
        self.bool_true: int = 0
        self.bool_false: int = 0
        self.run_loop_default_mode: int = 0
        self._msg_id: Any = None
        self._msg_id_int: Any = None
        self._msg_int: Any = None
        self._msg_long: Any = None
        self._msg_bool: Any = None
        self._msg_bool_ulong: Any = None
        self._msg_cstr: Any = None
        self._msg_ulong: Any = None
        self._msg_id_ulong: Any = None

    def ensure(self) -> "_Frameworks":
        if self._loaded:
            return self
        if not IS_MACOS:
            raise OSError("macOS native frameworks are only available on macOS.")

        cf = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        cg = ctypes.CDLL(
            "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        )
        ax = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        appkit = ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
        imageio = ctypes.CDLL(
            "/System/Library/Frameworks/ImageIO.framework/ImageIO"
        )
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib")

        # CoreFoundation signatures
        cf.CFRetain.argtypes = [ctypes.c_void_p]
        cf.CFRetain.restype = ctypes.c_void_p
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None
        cf.CFEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFEqual.restype = ctypes.c_bool
        cf.CFHash.argtypes = [ctypes.c_void_p]
        cf.CFHash.restype = ctypes.c_ulong
        cf.CFGetTypeID.argtypes = [ctypes.c_void_p]
        cf.CFGetTypeID.restype = ctypes.c_ulong
        cf.CFStringGetTypeID.argtypes = []
        cf.CFStringGetTypeID.restype = ctypes.c_ulong
        cf.CFBooleanGetTypeID.argtypes = []
        cf.CFBooleanGetTypeID.restype = ctypes.c_ulong
        cf.CFNumberGetTypeID.argtypes = []
        cf.CFNumberGetTypeID.restype = ctypes.c_ulong
        cf.CFArrayGetTypeID.argtypes = []
        cf.CFArrayGetTypeID.restype = ctypes.c_ulong

        cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
        ]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringGetLength.argtypes = [ctypes.c_void_p]
        cf.CFStringGetLength.restype = ctypes.c_long
        cf.CFStringGetMaximumSizeForEncoding.argtypes = [
            ctypes.c_long,
            ctypes.c_uint32,
        ]
        cf.CFStringGetMaximumSizeForEncoding.restype = ctypes.c_long
        cf.CFStringGetCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_long,
            ctypes.c_uint32,
        ]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringCreateWithSubstring.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            CFRange,
        ]
        cf.CFStringCreateWithSubstring.restype = ctypes.c_void_p
        cf.CFRunLoopRunInMode.argtypes = [
            ctypes.c_void_p,
            ctypes.c_double,
            ctypes.c_bool,
        ]
        cf.CFRunLoopRunInMode.restype = ctypes.c_int32

        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFNumberGetValue.argtypes = [
            ctypes.c_void_p,
            ctypes.c_long,
            ctypes.c_void_p,
        ]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFBooleanGetValue.restype = ctypes.c_bool

        cf.CFDataCreate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
        cf.CFDataCreate.restype = ctypes.c_void_p
        cf.CFDataCreateMutable.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFDataCreateMutable.restype = ctypes.c_void_p
        cf.CFDataGetLength.argtypes = [ctypes.c_void_p]
        cf.CFDataGetLength.restype = ctypes.c_long
        cf.CFDataGetBytePtr.argtypes = [ctypes.c_void_p]
        cf.CFDataGetBytePtr.restype = ctypes.c_void_p

        self.bool_true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue").value or 0
        self.bool_false = ctypes.c_void_p.in_dll(cf, "kCFBooleanFalse").value or 0
        self.run_loop_default_mode = (
            ctypes.c_void_p.in_dll(cf, "kCFRunLoopDefaultMode").value or 0
        )

        # CoreGraphics signatures
        cg.CGGetActiveDisplayList.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        cg.CGGetActiveDisplayList.restype = ctypes.c_int32
        cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
        cg.CGDisplayBounds.restype = CGRect
        cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
        cg.CGSessionCopyCurrentDictionary.argtypes = []
        cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        cg.CGPreflightScreenCaptureAccess.argtypes = []
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        cg.CGPreflightPostEventAccess.argtypes = []
        cg.CGPreflightPostEventAccess.restype = ctypes.c_bool

        cg.CGEventSourceCreate.argtypes = [ctypes.c_int32]
        cg.CGEventSourceCreate.restype = ctypes.c_void_p
        cg.CGEventCreate.argtypes = [ctypes.c_void_p]
        cg.CGEventCreate.restype = ctypes.c_void_p
        cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
        cg.CGEventGetLocation.restype = CGPoint
        cg.CGEventCreateMouseEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            CGPoint,
            ctypes.c_uint32,
        ]
        cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        cg.CGEventCreateKeyboardEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint16,
            ctypes.c_bool,
        ]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventKeyboardSetUnicodeString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_uint16),
        ]
        cg.CGEventKeyboardSetUnicodeString.restype = None
        cg.CGEventCreateScrollWheelEvent2.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
        ]
        cg.CGEventCreateScrollWheelEvent2.restype = ctypes.c_void_p
        cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cg.CGEventSetFlags.restype = None
        cg.CGEventSetIntegerValueField.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_int64,
        ]
        cg.CGEventSetIntegerValueField.restype = None
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CGEventPost.restype = None

        cg.CGImageGetWidth.argtypes = [ctypes.c_void_p]
        cg.CGImageGetWidth.restype = ctypes.c_size_t
        cg.CGImageGetHeight.argtypes = [ctypes.c_void_p]
        cg.CGImageGetHeight.restype = ctypes.c_size_t
        cg.CGColorSpaceCreateDeviceRGB.argtypes = []
        cg.CGColorSpaceCreateDeviceRGB.restype = ctypes.c_void_p
        cg.CGBitmapContextCreate.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        cg.CGBitmapContextCreate.restype = ctypes.c_void_p
        cg.CGContextSetInterpolationQuality.argtypes = [ctypes.c_void_p, ctypes.c_int]
        cg.CGContextSetInterpolationQuality.restype = None
        cg.CGContextDrawImage.argtypes = [ctypes.c_void_p, CGRect, ctypes.c_void_p]
        cg.CGContextDrawImage.restype = None
        cg.CGBitmapContextCreateImage.argtypes = [ctypes.c_void_p]
        cg.CGBitmapContextCreateImage.restype = ctypes.c_void_p

        # ImageIO signatures
        imageio.CGImageSourceCreateWithData.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        imageio.CGImageSourceCreateWithData.restype = ctypes.c_void_p
        imageio.CGImageSourceCreateImageAtIndex.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
        ]
        imageio.CGImageSourceCreateImageAtIndex.restype = ctypes.c_void_p
        imageio.CGImageDestinationCreateWithData.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
        ]
        imageio.CGImageDestinationCreateWithData.restype = ctypes.c_void_p
        imageio.CGImageDestinationAddImage.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        imageio.CGImageDestinationAddImage.restype = None
        imageio.CGImageDestinationFinalize.argtypes = [ctypes.c_void_p]
        imageio.CGImageDestinationFinalize.restype = ctypes.c_bool

        # Accessibility (ApplicationServices / HIServices) signatures
        ax.AXIsProcessTrusted.argtypes = []
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        ax.AXUIElementCreateApplication.argtypes = [ctypes.c_int32]
        ax.AXUIElementCreateApplication.restype = ctypes.c_void_p
        ax.AXUIElementSetMessagingTimeout.argtypes = [ctypes.c_void_p, ctypes.c_float]
        ax.AXUIElementSetMessagingTimeout.restype = ctypes.c_int32
        ax.AXUIElementCopyAttributeValue.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ax.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
        ax.AXUIElementCopyActionNames.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ax.AXUIElementCopyActionNames.restype = ctypes.c_int32
        ax.AXUIElementIsAttributeSettable.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_bool),
        ]
        ax.AXUIElementIsAttributeSettable.restype = ctypes.c_int32
        ax.AXUIElementSetAttributeValue.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        ax.AXUIElementSetAttributeValue.restype = ctypes.c_int32
        ax.AXUIElementPerformAction.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        ax.AXUIElementPerformAction.restype = ctypes.c_int32
        ax.AXValueGetValue.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int32,
            ctypes.c_void_p,
        ]
        ax.AXValueGetValue.restype = ctypes.c_bool
        ax.AXValueCreate.argtypes = [ctypes.c_int32, ctypes.c_void_p]
        ax.AXValueCreate.restype = ctypes.c_void_p
        if hasattr(ax, "_AXUIElementGetWindow"):
            ax._AXUIElementGetWindow.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            ax._AXUIElementGetWindow.restype = ctypes.c_int32

        # libobjc / AppKit signatures
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_autoreleasePoolPush.argtypes = []
        objc.objc_autoreleasePoolPush.restype = ctypes.c_void_p
        objc.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]
        objc.objc_autoreleasePoolPop.restype = None

        self._msg_id = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", objc))
        self._msg_id_int = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int
        )(("objc_msgSend", objc))
        self._msg_int = ctypes.CFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", objc))
        self._msg_long = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", objc))
        self._msg_bool = ctypes.CFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", objc))
        self._msg_bool_ulong = ctypes.CFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong
        )(("objc_msgSend", objc))
        self._msg_cstr = ctypes.CFUNCTYPE(
            ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", objc))
        self._msg_ulong = ctypes.CFUNCTYPE(
            ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", objc))
        self._msg_id_ulong = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong
        )(("objc_msgSend", objc))

        # libproc signatures
        libproc.proc_pidpath.argtypes = [
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        libproc.proc_pidpath.restype = ctypes.c_int

        self.cf = cf
        self.cg = cg
        self.ax = ax
        self.objc = objc
        self.appkit = appkit
        self.imageio = imageio
        self.libproc = libproc
        self._loaded = True
        return self


_FW = _Frameworks()


def _fw() -> _Frameworks:
    return _FW.ensure()


# --- CoreFoundation helpers ---


def cf_string(text: str) -> int:
    """Create a retained ``CFStringRef`` from a Python string."""

    fw = _fw()
    ref = fw.cf.CFStringCreateWithCString(
        None, text.encode("utf-8", "surrogatepass"), kCFStringEncodingUTF8
    )
    if not ref:
        raise OSError("CFStringCreateWithCString failed")
    return int(ref)


def cf_release(ref: int | None) -> None:
    """Release a non-null CoreFoundation object."""

    if ref:
        _fw().cf.CFRelease(ctypes.c_void_p(ref))


def cf_retain(ref: int) -> int:
    """Retain a CoreFoundation object and return its integer address."""

    if not ref:
        return 0
    return int(_fw().cf.CFRetain(ctypes.c_void_p(ref)))


def cf_equal(first: int, second: int) -> bool:
    """Compare two CoreFoundation references with ``CFEqual``."""

    if not first or not second:
        return False
    return bool(_fw().cf.CFEqual(ctypes.c_void_p(first), ctypes.c_void_p(second)))


def cf_hash(ref: int) -> int:
    """Return ``CFHash`` for a CoreFoundation reference."""

    if not ref:
        return 0
    return int(_fw().cf.CFHash(ctypes.c_void_p(ref)))


def cf_to_str(ref: int | None, max_chars: int | None = None) -> str:
    """Convert a ``CFStringRef`` to a Python ``str``, optionally capping length."""

    if not ref:
        return ""
    fw = _fw()
    ptr = ctypes.c_void_p(ref)
    if fw.cf.CFGetTypeID(ptr) != fw.cf.CFStringGetTypeID():
        return ""
    length = int(fw.cf.CFStringGetLength(ptr))
    if length <= 0:
        return ""
    sub_ref = 0
    read_ptr = ptr
    read_len = length
    if max_chars is not None and max_chars >= 0 and length > max_chars:
        sub_ref = int(
            fw.cf.CFStringCreateWithSubstring(None, ptr, CFRange(0, int(max_chars)))
            or 0
        )
        if sub_ref:
            read_ptr = ctypes.c_void_p(sub_ref)
            read_len = int(max_chars)
    try:
        max_bytes = (
            fw.cf.CFStringGetMaximumSizeForEncoding(read_len, kCFStringEncodingUTF8) + 1
        )
        buf = ctypes.create_string_buffer(max_bytes)
        if fw.cf.CFStringGetCString(read_ptr, buf, max_bytes, kCFStringEncodingUTF8):
            return buf.value.decode("utf-8", "replace")
        return ""
    finally:
        if sub_ref:
            cf_release(sub_ref)


def cf_to_int(ref: int | None, default: int = 0) -> int:
    """Convert a ``CFNumberRef`` to a Python ``int``."""

    if not ref:
        return default
    fw = _fw()
    ptr = ctypes.c_void_p(ref)
    if fw.cf.CFGetTypeID(ptr) != fw.cf.CFNumberGetTypeID():
        return default
    value = ctypes.c_int64(0)
    if fw.cf.CFNumberGetValue(ptr, kCFNumberSInt64Type, ctypes.byref(value)):
        return int(value.value)
    return default


def cf_to_float(ref: int | None, default: float = 0.0) -> float:
    """Convert a ``CFNumberRef`` to a Python ``float``."""

    if not ref:
        return default
    fw = _fw()
    ptr = ctypes.c_void_p(ref)
    if fw.cf.CFGetTypeID(ptr) != fw.cf.CFNumberGetTypeID():
        return default
    value = ctypes.c_double(0.0)
    if fw.cf.CFNumberGetValue(ptr, kCFNumberFloat64Type, ctypes.byref(value)):
        return float(value.value)
    return default


def cf_to_bool(ref: int | None, default: bool = False) -> bool:
    """Convert a ``CFBooleanRef`` or numeric ``CFNumberRef`` to ``bool``."""

    if not ref:
        return default
    fw = _fw()
    ptr = ctypes.c_void_p(ref)
    tid = fw.cf.CFGetTypeID(ptr)
    if tid == fw.cf.CFBooleanGetTypeID():
        return bool(fw.cf.CFBooleanGetValue(ptr))
    if tid == fw.cf.CFNumberGetTypeID():
        return cf_to_int(ref, 1 if default else 0) != 0
    return default


def cf_value_to_text(ref: int | None, max_chars: int | None = None) -> str:
    """Convert a CFString/CFNumber/CFBoolean AXValue attribute into display text."""

    if not ref:
        return ""
    fw = _fw()
    ptr = ctypes.c_void_p(ref)
    tid = fw.cf.CFGetTypeID(ptr)
    if tid == fw.cf.CFStringGetTypeID():
        return cf_to_str(ref, max_chars=max_chars)
    if tid == fw.cf.CFBooleanGetTypeID():
        return "true" if fw.cf.CFBooleanGetValue(ptr) else "false"
    if tid == fw.cf.CFNumberGetTypeID():
        fval = cf_to_float(ref, 0.0)
        ival = cf_to_int(ref, 0)
        return str(ival) if abs(fval - ival) < 1e-9 else f"{fval:g}"
    return ""


def cf_array_elements(array_ref: int | None, retain: bool = False) -> list[int]:
    """Extract element pointers from a ``CFArrayRef``."""

    if not array_ref:
        return []
    fw = _fw()
    ptr = ctypes.c_void_p(array_ref)
    if fw.cf.CFGetTypeID(ptr) != fw.cf.CFArrayGetTypeID():
        return []
    count = int(fw.cf.CFArrayGetCount(ptr))
    result: list[int] = []
    for index in range(count):
        item = fw.cf.CFArrayGetValueAtIndex(ptr, index)
        if item:
            addr = int(item)
            if retain:
                cf_retain(addr)
            result.append(addr)
    return result


# --- Permissions & Session state ---


def is_accessibility_trusted() -> bool:
    """Return True if this process has macOS Accessibility (AX) permission."""

    return bool(_fw().ax.AXIsProcessTrusted())


def has_post_event_access() -> bool:
    """Return True if this process can post synthetic CGEvents."""

    return bool(_fw().cg.CGPreflightPostEventAccess())


def has_screen_capture_access() -> bool:
    """Return True if this process has macOS Screen Recording permission."""

    return bool(_fw().cg.CGPreflightScreenCaptureAccess())


def is_screen_locked() -> bool:
    """Return True when the current macOS GUI session is locked."""

    fw = _fw()
    session = fw.cg.CGSessionCopyCurrentDictionary()
    if not session:
        return False
    key = cf_string("CGSSessionScreenIsLocked")
    try:
        value = fw.cf.CFDictionaryGetValue(ctypes.c_void_p(session), ctypes.c_void_p(key))
        return cf_to_bool(value, False)
    finally:
        cf_release(key)
        cf_release(int(session))


# --- Displays & geometry ---


def active_display_rects() -> list[Rect]:
    """Return the logical Quartz bounds of every active display."""

    fw = _fw()
    count = ctypes.c_uint32(0)
    if fw.cg.CGGetActiveDisplayList(0, None, ctypes.byref(count)) != 0 or count.value == 0:
        return []
    displays = (ctypes.c_uint32 * count.value)()
    if fw.cg.CGGetActiveDisplayList(count.value, displays, ctypes.byref(count)) != 0:
        return []
    rects: list[Rect] = []
    for index in range(count.value):
        bounds = fw.cg.CGDisplayBounds(displays[index])
        left = int(round(bounds.origin.x))
        top = int(round(bounds.origin.y))
        right = int(round(bounds.origin.x + bounds.size.width))
        bottom = int(round(bounds.origin.y + bounds.size.height))
        if right > left and bottom > top:
            rects.append(Rect(left, top, right, bottom))
    return rects


def virtual_screen_rect() -> Rect:
    """Return the bounding rectangle covering all active displays."""

    rects = active_display_rects()
    if not rects:
        return Rect(0, 0, 0, 0)
    return Rect(
        min(r.left for r in rects),
        min(r.top for r in rects),
        max(r.right for r in rects),
        max(r.bottom for r in rects),
    )


def point_in_displays(x: int, y: int) -> bool:
    """Return True if ``(x, y)`` falls inside any active display."""

    return any(rect.contains(x, y) for rect in active_display_rects())


# --- Windows & Processes ---


def get_process_path(pid: int) -> str:
    """Return the full executable path for *pid*, or an empty string."""

    if pid <= 0:
        return ""
    fw = _fw()
    buf = ctypes.create_string_buffer(4096)
    length = fw.libproc.proc_pidpath(int(pid), buf, len(buf))
    if length <= 0:
        return ""
    return buf.value.decode("utf-8", "replace")


@contextmanager
def _autorelease_pool() -> Iterator[None]:
    """Drain temporary Objective-C autoreleased objects in non-AppKit processes."""

    fw = _fw()
    pool = fw.objc.objc_autoreleasePoolPush()
    try:
        yield
    finally:
        if pool:
            fw.objc.objc_autoreleasePoolPop(pool)


def pump_run_loop(timeout_seconds: float = 0.0) -> None:
    """Pump the main CFRunLoop so ``NSWorkspace`` refreshes live app/focus state."""

    fw = _fw()
    if fw.run_loop_default_mode:
        fw.cf.CFRunLoopRunInMode(
            ctypes.c_void_p(fw.run_loop_default_mode),
            float(max(0.0, timeout_seconds)),
            False,
        )


def _ns_string_to_str(ns_str: int | None) -> str:
    if not ns_str:
        return ""
    fw = _fw()
    sel = fw.objc.sel_registerName(b"UTF8String")
    raw = fw._msg_cstr(ctypes.c_void_p(ns_str), sel)
    return raw.decode("utf-8", "replace") if raw else ""


def frontmost_pid() -> int:
    """Return the PID of the frontmost macOS application, or 0."""

    fw = _fw()
    with _autorelease_pool():
        pump_run_loop(0.0)
        ws_cls = fw.objc.objc_getClass(b"NSWorkspace")
        if not ws_cls:
            return 0
        ws = fw._msg_id(ws_cls, fw.objc.sel_registerName(b"sharedWorkspace"))
        if not ws:
            return 0
        app = fw._msg_id(ws, fw.objc.sel_registerName(b"frontmostApplication"))
        if not app:
            return 0
        return int(fw._msg_int(app, fw.objc.sel_registerName(b"processIdentifier")))


def running_app_info(pid: int) -> tuple[str, str]:
    """Return ``(localized_name, bundle_id)`` for a running application PID."""

    if pid <= 0:
        return ("", "")
    fw = _fw()
    with _autorelease_pool():
        cls = fw.objc.objc_getClass(b"NSRunningApplication")
        if not cls:
            return ("", "")
        app = fw._msg_id_int(
            cls,
            fw.objc.sel_registerName(b"runningApplicationWithProcessIdentifier:"),
            int(pid),
        )
        if not app:
            return ("", "")
        name = _ns_string_to_str(
            fw._msg_id(app, fw.objc.sel_registerName(b"localizedName"))
        )
        bundle = _ns_string_to_str(
            fw._msg_id(app, fw.objc.sel_registerName(b"bundleIdentifier"))
        )
        return (name, bundle)


def regular_app_pids() -> list[int]:
    """Return PIDs of running regular GUI applications (Dock apps)."""

    fw = _fw()
    with _autorelease_pool():
        pump_run_loop(0.0)
        ws_cls = fw.objc.objc_getClass(b"NSWorkspace")
        if not ws_cls:
            return []
        ws = fw._msg_id(ws_cls, fw.objc.sel_registerName(b"sharedWorkspace"))
        if not ws:
            return []
        apps = fw._msg_id(ws, fw.objc.sel_registerName(b"runningApplications"))
        if not apps:
            return []
        count = int(fw._msg_ulong(apps, fw.objc.sel_registerName(b"count")))
        sel_at = fw.objc.sel_registerName(b"objectAtIndex:")
        sel_policy = fw.objc.sel_registerName(b"activationPolicy")
        sel_pid = fw.objc.sel_registerName(b"processIdentifier")
        pids: list[int] = []
        for index in range(count):
            app = fw._msg_id_ulong(apps, sel_at, index)
            if not app:
                continue
            policy = int(fw._msg_long(app, sel_policy))
            if policy == NSApplicationActivationPolicyRegular:
                pid = int(fw._msg_int(app, sel_pid))
                if pid > 0:
                    pids.append(pid)
        return pids


def activate_pid(pid: int) -> bool:
    """Unhide and activate a running application by PID."""

    if pid <= 0:
        return False
    fw = _fw()
    with _autorelease_pool():
        cls = fw.objc.objc_getClass(b"NSRunningApplication")
        if not cls:
            return False
        app = fw._msg_id_int(
            cls,
            fw.objc.sel_registerName(b"runningApplicationWithProcessIdentifier:"),
            int(pid),
        )
        if not app:
            return False
        fw._msg_bool(app, fw.objc.sel_registerName(b"unhide"))
        options = (
            NSApplicationActivateAllWindows | NSApplicationActivateIgnoringOtherApps
        )
        return bool(
            fw._msg_bool_ulong(
                app, fw.objc.sel_registerName(b"activateWithOptions:"), options
            )
        )


def list_cg_windows(on_screen_only: bool = True) -> list[dict[str, Any]]:
    """Return raw window metadata dictionaries from ``CGWindowListCopyWindowInfo``."""

    fw = _fw()
    flags = kCGWindowListExcludeDesktopElements
    if on_screen_only:
        flags |= kCGWindowListOptionOnScreenOnly
    array_ref = fw.cg.CGWindowListCopyWindowInfo(flags, kCGNullWindowID)
    if not array_ref:
        return []

    keys = {
        name: cf_string(name)
        for name in (
            "kCGWindowNumber",
            "kCGWindowOwnerPID",
            "kCGWindowOwnerName",
            "kCGWindowName",
            "kCGWindowLayer",
            "kCGWindowAlpha",
            "kCGWindowBounds",
            "kCGWindowIsOnscreen",
            "X",
            "Y",
            "Width",
            "Height",
        )
    }
    results: list[dict[str, Any]] = []
    try:
        count = int(fw.cf.CFArrayGetCount(ctypes.c_void_p(array_ref)))
        for index in range(count):
            entry = fw.cf.CFArrayGetValueAtIndex(ctypes.c_void_p(array_ref), index)
            if not entry:
                continue
            dptr = ctypes.c_void_p(entry)
            bounds_ref = fw.cf.CFDictionaryGetValue(
                dptr, ctypes.c_void_p(keys["kCGWindowBounds"])
            )
            rect: Rect | None = None
            if bounds_ref:
                bptr = ctypes.c_void_p(bounds_ref)
                x = cf_to_float(fw.cf.CFDictionaryGetValue(bptr, ctypes.c_void_p(keys["X"])))
                y = cf_to_float(fw.cf.CFDictionaryGetValue(bptr, ctypes.c_void_p(keys["Y"])))
                w = cf_to_float(fw.cf.CFDictionaryGetValue(bptr, ctypes.c_void_p(keys["Width"])))
                h = cf_to_float(fw.cf.CFDictionaryGetValue(bptr, ctypes.c_void_p(keys["Height"])))
                rect = Rect(
                    int(round(x)),
                    int(round(y)),
                    int(round(x + w)),
                    int(round(y + h)),
                )
            results.append(
                {
                    "window_id": cf_to_int(
                        fw.cf.CFDictionaryGetValue(
                            dptr, ctypes.c_void_p(keys["kCGWindowNumber"])
                        )
                    ),
                    "pid": cf_to_int(
                        fw.cf.CFDictionaryGetValue(
                            dptr, ctypes.c_void_p(keys["kCGWindowOwnerPID"])
                        )
                    ),
                    "owner": cf_to_str(
                        fw.cf.CFDictionaryGetValue(
                            dptr, ctypes.c_void_p(keys["kCGWindowOwnerName"])
                        )
                    ),
                    "title": cf_to_str(
                        fw.cf.CFDictionaryGetValue(
                            dptr, ctypes.c_void_p(keys["kCGWindowName"])
                        )
                    ),
                    "layer": cf_to_int(
                        fw.cf.CFDictionaryGetValue(
                            dptr, ctypes.c_void_p(keys["kCGWindowLayer"])
                        )
                    ),
                    "alpha": cf_to_float(
                        fw.cf.CFDictionaryGetValue(
                            dptr, ctypes.c_void_p(keys["kCGWindowAlpha"])
                        ),
                        1.0,
                    ),
                    "onscreen": cf_to_bool(
                        fw.cf.CFDictionaryGetValue(
                            dptr, ctypes.c_void_p(keys["kCGWindowIsOnscreen"])
                        ),
                        on_screen_only,
                    ),
                    "rect": rect,
                }
            )
    finally:
        for ref in keys.values():
            cf_release(ref)
        cf_release(int(array_ref))
    return results


def top_level_window_at(x: int, y: int) -> tuple[int, int] | None:
    """Return ``(window_id, pid)`` of the topmost onscreen window at ``(x, y)``.

    Only normal application windows, floating palettes, and modal panels
    (``0 <= layer < 20``) with non-zero alpha are considered.  ``layer == 20``
    is ``kCGDockWindowLevel``, where macOS Dock owns a full-screen transparent
    backing window that would otherwise shadow every desktop coordinate.
    """

    for entry in list_cg_windows(on_screen_only=True):
        layer = entry["layer"]
        if layer < 0 or layer >= 20:
            continue
        if entry["alpha"] <= 0.0:
            continue
        if entry["owner"] in {"Window Server", "WindowManager", "Dock"}:
            continue
        rect: Rect | None = entry["rect"]
        if rect is None or rect.width <= 1 or rect.height <= 1:
            continue
        if rect.contains(x, y):
            return (int(entry["window_id"]), int(entry["pid"]))
    return None


# --- Cursor & CGEvent injection ---


def cursor_position() -> tuple[int, int]:
    """Return the current cursor location in Quartz logical screen points."""

    fw = _fw()
    event = fw.cg.CGEventCreate(None)
    if not event:
        raise OSError("CGEventCreate failed while reading cursor position")
    try:
        point = fw.cg.CGEventGetLocation(ctypes.c_void_p(event))
        return int(round(point.x)), int(round(point.y))
    finally:
        cf_release(int(event))


def _create_event_source() -> int:
    source = _fw().cg.CGEventSourceCreate(kCGEventSourceStateHIDSystemState)
    return int(source) if source else 0


def post_mouse_event(
    event_type: int,
    x: float,
    y: float,
    button: int = kCGMouseButtonLeft,
    click_state: int = 1,
    flags: int = 0,
) -> None:
    """Create and post one CoreGraphics mouse event."""

    fw = _fw()
    source = _create_event_source()
    event = fw.cg.CGEventCreateMouseEvent(
        ctypes.c_void_p(source) if source else None,
        int(event_type),
        CGPoint(float(x), float(y)),
        int(button),
    )
    if not event:
        cf_release(source)
        raise OSError("CGEventCreateMouseEvent failed")
    try:
        if click_state > 1:
            fw.cg.CGEventSetIntegerValueField(
                ctypes.c_void_p(event), kCGMouseEventClickState, int(click_state)
            )
        if flags:
            fw.cg.CGEventSetFlags(ctypes.c_void_p(event), int(flags))
        fw.cg.CGEventPost(kCGHIDEventTap, ctypes.c_void_p(event))
    finally:
        cf_release(int(event))
        cf_release(source)


def post_scroll_event(dy_lines: int, dx_lines: int = 0) -> None:
    """Post a line-unit scroll wheel event."""

    fw = _fw()
    source = _create_event_source()
    wheel_count = 2 if dx_lines else 1
    event = fw.cg.CGEventCreateScrollWheelEvent2(
        ctypes.c_void_p(source) if source else None,
        kCGScrollEventUnitLine,
        wheel_count,
        int(dy_lines),
        int(dx_lines),
        0,
    )
    if not event:
        cf_release(source)
        raise OSError("CGEventCreateScrollWheelEvent2 failed")
    try:
        fw.cg.CGEventPost(kCGHIDEventTap, ctypes.c_void_p(event))
    finally:
        cf_release(int(event))
        cf_release(source)


def post_key_event(virtual_key: int, key_down: bool, flags: int = 0) -> None:
    """Post one hardware virtual-key event with explicit modifier flags."""

    fw = _fw()
    source = _create_event_source()
    event = fw.cg.CGEventCreateKeyboardEvent(
        ctypes.c_void_p(source) if source else None,
        int(virtual_key) & 0xFFFF,
        bool(key_down),
    )
    if not event:
        cf_release(source)
        raise OSError("CGEventCreateKeyboardEvent failed")
    try:
        fw.cg.CGEventSetFlags(ctypes.c_void_p(event), int(flags))
        fw.cg.CGEventPost(kCGHIDEventTap, ctypes.c_void_p(event))
    finally:
        cf_release(int(event))
        cf_release(source)


def post_unicode_event(code_units: list[int], key_down: bool) -> None:
    """Post one keyboard event carrying UTF-16 ``UniChar`` code units."""

    if not code_units:
        return
    fw = _fw()
    source = _create_event_source()
    event = fw.cg.CGEventCreateKeyboardEvent(
        ctypes.c_void_p(source) if source else None,
        0,
        bool(key_down),
    )
    if not event:
        cf_release(source)
        raise OSError("CGEventCreateKeyboardEvent failed")
    try:
        array = (ctypes.c_uint16 * len(code_units))(*code_units)
        fw.cg.CGEventKeyboardSetUnicodeString(
            ctypes.c_void_p(event), len(code_units), array
        )
        fw.cg.CGEventSetFlags(ctypes.c_void_p(event), 0)
        fw.cg.CGEventPost(kCGHIDEventTap, ctypes.c_void_p(event))
    finally:
        cf_release(int(event))
        cf_release(source)


# --- Accessibility (AXUIElement) helpers ---


def ax_create_application(pid: int, timeout_seconds: float = 3.0) -> int:
    """Create a retained ``AXUIElementRef`` for an application PID."""

    fw = _fw()
    ref = fw.ax.AXUIElementCreateApplication(int(pid))
    if not ref:
        raise OSError(f"AXUIElementCreateApplication failed for pid {pid}")
    fw.ax.AXUIElementSetMessagingTimeout(ctypes.c_void_p(ref), float(timeout_seconds))
    return int(ref)


def ax_set_messaging_timeout(element: int, timeout_seconds: float = 3.0) -> None:
    """Set the IPC timeout on an ``AXUIElementRef``."""

    if element:
        _fw().ax.AXUIElementSetMessagingTimeout(
            ctypes.c_void_p(element), float(timeout_seconds)
        )


def ax_copy_attribute(element: int, attribute: str) -> tuple[int, int]:
    """Copy an AX attribute value; returns ``(error_code, retained_ref_or_0)``."""

    fw = _fw()
    key = cf_string(attribute)
    out = ctypes.c_void_p(0)
    try:
        err = int(
            fw.ax.AXUIElementCopyAttributeValue(
                ctypes.c_void_p(element), ctypes.c_void_p(key), ctypes.byref(out)
            )
        )
        return err, int(out.value or 0)
    finally:
        cf_release(key)


def ax_copy_action_names(element: int) -> list[str]:
    """Return the AX action names advertised by *element*."""

    fw = _fw()
    out = ctypes.c_void_p(0)
    err = int(
        fw.ax.AXUIElementCopyActionNames(ctypes.c_void_p(element), ctypes.byref(out))
    )
    if err != kAXErrorSuccess or not out.value:
        return []
    arr = int(out.value)
    try:
        return [cf_to_str(item) for item in cf_array_elements(arr) if item]
    finally:
        cf_release(arr)


def ax_is_attribute_settable(element: int, attribute: str) -> bool:
    """Return True if *attribute* can be written on *element*."""

    fw = _fw()
    key = cf_string(attribute)
    settable = ctypes.c_bool(False)
    try:
        err = int(
            fw.ax.AXUIElementIsAttributeSettable(
                ctypes.c_void_p(element),
                ctypes.c_void_p(key),
                ctypes.byref(settable),
            )
        )
        return err == kAXErrorSuccess and bool(settable.value)
    finally:
        cf_release(key)


def ax_set_attribute(element: int, attribute: str, value_ref: int) -> int:
    """Write *value_ref* to *attribute*, returning the ``AXError`` code."""

    fw = _fw()
    key = cf_string(attribute)
    try:
        return int(
            fw.ax.AXUIElementSetAttributeValue(
                ctypes.c_void_p(element),
                ctypes.c_void_p(key),
                ctypes.c_void_p(value_ref),
            )
        )
    finally:
        cf_release(key)


def ax_set_bool_attribute(element: int, attribute: str, value: bool) -> int:
    """Write a boolean AX attribute such as ``AXFocused`` or ``AXMinimized``."""

    fw = _fw()
    bool_ref = fw.bool_true if value else fw.bool_false
    return ax_set_attribute(element, attribute, bool_ref)


def ax_perform_action(element: int, action: str) -> int:
    """Perform an AX action such as ``AXPress`` or ``AXRaise``."""

    fw = _fw()
    key = cf_string(action)
    try:
        return int(
            fw.ax.AXUIElementPerformAction(
                ctypes.c_void_p(element), ctypes.c_void_p(key)
            )
        )
    finally:
        cf_release(key)


def ax_get_window_id(element: int) -> int:
    """Return the ``CGWindowID`` for an AX window element, or 0 if unavailable."""

    fw = _fw()
    if not hasattr(fw.ax, "_AXUIElementGetWindow"):
        return 0
    wid = ctypes.c_uint32(0)
    err = int(fw.ax._AXUIElementGetWindow(ctypes.c_void_p(element), ctypes.byref(wid)))
    return int(wid.value) if err == kAXErrorSuccess else 0


def ax_value_get_point(val_ref: int) -> tuple[float, float] | None:
    """Decode an ``AXValueRef`` holding a ``CGPoint``."""

    if not val_ref:
        return None
    point = CGPoint()
    if _fw().ax.AXValueGetValue(
        ctypes.c_void_p(val_ref), kAXValueTypeCGPoint, ctypes.byref(point)
    ):
        return (float(point.x), float(point.y))
    return None


def ax_value_get_size(val_ref: int) -> tuple[float, float] | None:
    """Decode an ``AXValueRef`` holding a ``CGSize``."""

    if not val_ref:
        return None
    size = CGSize()
    if _fw().ax.AXValueGetValue(
        ctypes.c_void_p(val_ref), kAXValueTypeCGSize, ctypes.byref(size)
    ):
        return (float(size.width), float(size.height))
    return None


def ax_value_create_range(location: int, length: int) -> int:
    """Create a retained ``AXValueRef`` holding a ``CFRange``."""

    rng = CFRange(int(location), int(length))
    ref = _fw().ax.AXValueCreate(kAXValueTypeCFRange, ctypes.byref(rng))
    if not ref:
        raise OSError("AXValueCreate(kAXValueTypeCFRange) failed")
    return int(ref)


# --- ImageIO PNG resizing ---


def resize_png_bytes(raw_png: bytes, target_width: int, target_height: int) -> bytes:
    """Decode a PNG and re-encode it at ``target_width x target_height`` via ImageIO."""

    if target_width <= 0 or target_height <= 0:
        raise ValueError("Target PNG dimensions must be positive")
    fw = _fw()
    in_data = fw.cf.CFDataCreate(None, raw_png, len(raw_png))
    if not in_data:
        raise OSError("CFDataCreate failed")
    src = img = cs = ctx = scaled_img = out_data = uti = dest = 0
    try:
        src = fw.imageio.CGImageSourceCreateWithData(ctypes.c_void_p(in_data), None)
        if not src:
            raise OSError("CGImageSourceCreateWithData failed")
        img = fw.imageio.CGImageSourceCreateImageAtIndex(ctypes.c_void_p(src), 0, None)
        if not img:
            raise OSError("CGImageSourceCreateImageAtIndex failed")
        cs = fw.cg.CGColorSpaceCreateDeviceRGB()
        ctx = fw.cg.CGBitmapContextCreate(
            None,
            int(target_width),
            int(target_height),
            8,
            int(target_width) * 4,
            ctypes.c_void_p(cs),
            kCGImageAlphaPremultipliedLast,
        )
        if not ctx:
            raise OSError("CGBitmapContextCreate failed")
        fw.cg.CGContextSetInterpolationQuality(
            ctypes.c_void_p(ctx), kCGInterpolationHigh
        )
        fw.cg.CGContextDrawImage(
            ctypes.c_void_p(ctx),
            CGRect(CGPoint(0.0, 0.0), CGSize(float(target_width), float(target_height))),
            ctypes.c_void_p(img),
        )
        scaled_img = fw.cg.CGBitmapContextCreateImage(ctypes.c_void_p(ctx))
        if not scaled_img:
            raise OSError("CGBitmapContextCreateImage failed")
        out_data = fw.cf.CFDataCreateMutable(None, 0)
        uti = cf_string("public.png")
        dest = fw.imageio.CGImageDestinationCreateWithData(
            ctypes.c_void_p(out_data), ctypes.c_void_p(uti), 1, None
        )
        if not dest:
            raise OSError("CGImageDestinationCreateWithData failed")
        fw.imageio.CGImageDestinationAddImage(
            ctypes.c_void_p(dest), ctypes.c_void_p(scaled_img), None
        )
        if not fw.imageio.CGImageDestinationFinalize(ctypes.c_void_p(dest)):
            raise OSError("CGImageDestinationFinalize failed")
        length = int(fw.cf.CFDataGetLength(ctypes.c_void_p(out_data)))
        ptr = fw.cf.CFDataGetBytePtr(ctypes.c_void_p(out_data))
        if not ptr or length <= 0:
            raise OSError("ImageIO produced an empty PNG buffer")
        return ctypes.string_at(ptr, length)
    finally:
        for ref in (dest, uti, out_data, scaled_img, ctx, cs, img, src, in_data):
            cf_release(int(ref) if ref else 0)
