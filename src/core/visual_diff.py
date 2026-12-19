"""Pixel diff between two screenshots, with an overlay image for review.

The overlay dims unchanged pixels and paints changed pixels solid red, so a
room or sprite edit shows exactly where it landed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from core.png_codec import RasterImage, decode_png, encode_png


CHANGED_RGBA = (255, 40, 40, 255)


@dataclass
class VisualDiff:
    width: int = 0
    height: int = 0
    changed_pixels: int = 0
    total_pixels: int = 0
    bbox: tuple[int, int, int, int] | None = None  # x0, y0, x1, y1 (exclusive), over changed pixels
    size_mismatch: bool = False
    overlay_png: bytes | None = field(default=None, repr=False)

    @property
    def changed_fraction(self) -> float:
        return self.changed_pixels / self.total_pixels if self.total_pixels else 0.0

    @property
    def identical(self) -> bool:
        return not self.size_mismatch and self.changed_pixels == 0

    def summary(self) -> dict[str, object]:
        return {
            "width": self.width,
            "height": self.height,
            "changed_pixels": self.changed_pixels,
            "total_pixels": self.total_pixels,
            "changed_fraction": round(self.changed_fraction, 6),
            "bbox": list(self.bbox) if self.bbox else None,
            "size_mismatch": self.size_mismatch,
            "identical": self.identical,
        }


def compare_rasters(before: RasterImage, after: RasterImage, *, tolerance: int = 0) -> VisualDiff:
    if before.width != after.width or before.height != after.height:
        return VisualDiff(
            width=after.width,
            height=after.height,
            total_pixels=after.width * after.height,
            size_mismatch=True,
        )

    width, height = after.width, after.height
    total = width * height
    overlay = bytearray(total * 4)
    changed = 0
    x0, y0, x1, y1 = width, height, -1, -1
    a_bytes = before.rgba
    b_bytes = after.rgba
    for index in range(total):
        offset = index * 4
        differs = False
        for channel in range(3):
            if abs(a_bytes[offset + channel] - b_bytes[offset + channel]) > tolerance:
                differs = True
                break
        if differs:
            changed += 1
            overlay[offset:offset + 4] = bytes(CHANGED_RGBA)
            x, y = index % width, index // width
            x0, y0 = min(x0, x), min(y0, y)
            x1, y1 = max(x1, x + 1), max(y1, y + 1)
        else:
            # Dim the unchanged pixels so the changed ones stand out.
            r, g, b = b_bytes[offset], b_bytes[offset + 1], b_bytes[offset + 2]
            overlay[offset:offset + 4] = bytes(((r // 3), (g // 3), (b // 3), 255))

    bbox = (x0, y0, x1, y1) if changed else None
    overlay_png = encode_png(RasterImage(width=width, height=height, rgba=bytes(overlay))) if total else None
    return VisualDiff(
        width=width,
        height=height,
        changed_pixels=changed,
        total_pixels=total,
        bbox=bbox,
        overlay_png=overlay_png,
    )


def compare_png_bytes(before: bytes, after: bytes, *, tolerance: int = 0) -> VisualDiff:
    """Decode two PNG byte strings and diff them. Raises ValueError for unreadable images."""
    return compare_rasters(decode_png(before), decode_png(after), tolerance=tolerance)
