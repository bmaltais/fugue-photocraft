"""Which part of the picture crosses over to Fugue.

Fugue's `canvas act` redraws the selection's bounds grown by a padding and reads nothing outside that box. The
padding is the selection's longer side halved, held between 64 and 256 px (Remove asks for at least 128;
`canvas_router.h`, RouteTuning), and `paddedBox` cuts it to the picture. The companion hands over the same box
grown by the largest padding Fugue uses: Fugue then finds the very same box in the crop as in the whole picture,
so the fill is the same. `padded_box` is Fugue's own arithmetic (`paddedBox` in crop_stitch_ops.cpp).
"""

from __future__ import annotations

from dataclasses import dataclass

# Room around the selection, in pixels: Fugue's largest padding (RouteTuning.maxPadding). A smaller margin
# measurably changes the fill: at 128 px a 200 x 330 selection (Fugue pads it by 165) filled differently in the crop.
# A feather raises Fugue's padding to feather + 16, so this holds up to a feather of 240.
CONTEXT_MARGIN = 256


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
