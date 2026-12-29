"""Rectangle helpers shared by the window, capture, and Accessibility adapters."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Rect:
    """An integer left/top/right/bottom rectangle in Quartz screen points."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        """Return the rectangle width, never negative."""

        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        """Return the rectangle height, never negative."""

        return max(0, self.bottom - self.top)

    @property
    def center(self) -> tuple[int, int]:
        """Return the integer center point used for element clicks."""

        return (self.left + self.width // 2, self.top + self.height // 2)

    def is_empty(self) -> bool:
        """Return True when either dimension is zero."""

        return self.width <= 0 or self.height <= 0

    def contains(self, x: int, y: int) -> bool:
        """Return True when the point ``(x, y)`` lies inside this rectangle."""

        return self.left <= x < self.right and self.top <= y < self.bottom

    def clamp(self, bounds: "Rect") -> "Rect":
        """Intersect this rectangle with *bounds*."""

        return Rect(
            max(self.left, bounds.left),
            max(self.top, bounds.top),
            min(self.right, bounds.right),
            min(self.bottom, bounds.bottom),
        )

    def as_tuple(self) -> tuple[int, int, int, int]:
        """Return the rectangle as ``(left, top, right, bottom)``."""

        return (self.left, self.top, self.right, self.bottom)
