"""Which part of the picture crosses over to Fugue.

Fugue's Canvas Region node redraws the selection's bounds grown by a padding (64 px in the bundled
actions), cut to the picture. It reads nothing outside that box, so the companion hands over the same box,
grown by a larger margin: Fugue then finds the very same box in the crop as it would in the whole picture,
and the fill is the same. `padded_box` is Fugue's own arithmetic (`paddedBox` in crop_stitch_ops.cpp).
"""

from __future__ import annotations

from dataclasses import dataclass

# Room around the selection, in pixels. Fugue pads by 64, or by feather + 16 when that is more; this holds
# both up to a feather of 112. A larger padding set by hand in a Fugue template would make the crop too small
# to be the same as the whole picture, so keep this at least twice the bundled padding.
CONTEXT_MARGIN = 128


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    width: int
    height: int

    @classmethod
    def from_bounds(cls, bounds: list[int] | tuple[int, ...]) -> Box:
        """PhotoCraft reports a selection as [x, y, width, height]."""
        x, y, width, height = (int(v) for v in bounds)
        return cls(x, y, width, height)

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def contains(self, other: Box) -> bool:
        return self.x <= other.x and self.y <= other.y and self.right >= other.right and self.bottom >= other.bottom


def _axis(start: int, length: int, pad: int, limit: int) -> tuple[int, int]:
    """Grow one axis by `pad` each side. A box that runs past an edge slides in, it is not shortened."""
    grown = min(length + 2 * pad, limit)
    return max(0, min(start - pad, limit - grown)), grown


def padded_box(bounds: Box, pad: int, width: int, height: int) -> Box:
    """`bounds` grown by `pad` on every side inside a width x height picture, as Fugue does it."""
    pad = max(0, pad)
    x, w = _axis(bounds.x, bounds.width, pad, width)
    y, h = _axis(bounds.y, bounds.height, pad, height)
    return Box(x, y, w, h)
