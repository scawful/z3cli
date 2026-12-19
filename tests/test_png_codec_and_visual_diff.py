import struct
import unittest
import zlib

from core.png_codec import PNG_SIGNATURE, RasterImage, decode_png, encode_png
from core.visual_diff import CHANGED_RGBA, compare_png_bytes, compare_rasters


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _forward_filter(filter_type: int, row: bytes, prior: bytes, bpp: int) -> bytes:
    out = bytearray(len(row))
    for i in range(len(row)):
        left = row[i - bpp] if i >= bpp else 0
        up = prior[i]
        up_left = prior[i - bpp] if i >= bpp else 0
        if filter_type == 0:
            pred = 0
        elif filter_type == 1:
            pred = left
        elif filter_type == 2:
            pred = up
        elif filter_type == 3:
            pred = (left + up) >> 1
        else:
            pred = _paeth(left, up, up_left)
        out[i] = (row[i] - pred) & 0xFF
    return bytes(out)


def _rgba_to_png_rgb(width: int, height: int, rgb_rows: list[bytes], filters: list[int]) -> bytes:
    """Build an 8-bit RGB PNG with an explicit filter type per row (for decoder coverage)."""
    stride = width * 3
    prior = bytes(stride)
    raw = bytearray()
    for y, row in enumerate(rgb_rows):
        raw.append(filters[y])
        raw.extend(_forward_filter(filters[y], row, prior, 3))
        prior = row
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)

    def chunk(kind: bytes, payload: bytes) -> bytes:
        import zlib as _z

        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", _z.crc32(kind + payload) & 0xFFFFFFFF)

    return PNG_SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")


class PngCodecTests(unittest.TestCase):
    def test_round_trip_rgba(self) -> None:
        pixels = bytes([10, 20, 30, 255, 40, 50, 60, 128, 0, 0, 0, 0, 255, 255, 255, 255])
        image = RasterImage(width=2, height=2, rgba=pixels)
        decoded = decode_png(encode_png(image))
        self.assertEqual((decoded.width, decoded.height), (2, 2))
        self.assertEqual(decoded.rgba, pixels)

    def test_decodes_every_filter_type(self) -> None:
        width, height = 5, 5
        rows = []
        for y in range(height):
            row = bytearray()
            for x in range(width):
                row.extend([(x * 37 + y * 11) & 0xFF, (x * 5 + y * 90) & 0xFF, (x ^ y) * 20 & 0xFF])
            rows.append(bytes(row))
        filters = [0, 1, 2, 3, 4]
        png = _rgba_to_png_rgb(width, height, rows, filters)
        decoded = decode_png(png)
        for y in range(height):
            for x in range(width):
                r, g, b, a = decoded.pixel(x, y)
                self.assertEqual((r, g, b), tuple(rows[y][x * 3:x * 3 + 3]), (x, y))
                self.assertEqual(a, 255)

    def test_corrupt_image_data_raises_value_error(self) -> None:
        good = encode_png(RasterImage(width=2, height=2, rgba=bytes(16)))
        # Replace the IDAT payload's bytes with garbage but keep the chunk framing intact.
        idat_at = good.index(b"IDAT")
        length = struct.unpack(">I", good[idat_at - 4:idat_at])[0]
        corrupt = bytearray(good)
        for i in range(idat_at + 4, idat_at + 4 + length):
            corrupt[i] = 0xAB
        with self.assertRaises(ValueError):
            decode_png(bytes(corrupt))

    def test_rejects_non_png_and_palette_images(self) -> None:
        with self.assertRaises(ValueError):
            decode_png(b"GIF89a....")
        palette = PNG_SIGNATURE + struct.pack(">I4s", 13, b"IHDR") + struct.pack(">IIBBBBB", 1, 1, 8, 3, 0, 0, 0) + b"\x00" * 4
        with self.assertRaises(ValueError):
            decode_png(palette)


class VisualDiffTests(unittest.TestCase):
    def _solid(self, width: int, height: int, color: tuple[int, int, int]) -> RasterImage:
        return RasterImage(width=width, height=height, rgba=bytes(color + (255,)) * (width * height))

    def test_identical_images_report_no_change(self) -> None:
        image = self._solid(4, 3, (9, 9, 9))
        diff = compare_rasters(image, image)
        self.assertTrue(diff.identical)
        self.assertIsNone(diff.bbox)
        self.assertEqual(diff.changed_fraction, 0.0)

    def test_changed_region_bbox_fraction_and_overlay(self) -> None:
        before = self._solid(4, 4, (0, 0, 0))
        buf = bytearray(before.rgba)
        for x, y in [(1, 1), (2, 1), (2, 2)]:
            offset = (y * 4 + x) * 4
            buf[offset:offset + 3] = bytes((200, 100, 50))
        after = RasterImage(width=4, height=4, rgba=bytes(buf))

        diff = compare_rasters(before, after)
        self.assertEqual(diff.changed_pixels, 3)
        self.assertEqual(diff.total_pixels, 16)
        self.assertEqual(diff.bbox, (1, 1, 3, 3))
        self.assertAlmostEqual(diff.changed_fraction, 3 / 16)

        overlay = decode_png(diff.overlay_png or b"")
        self.assertEqual(overlay.pixel(1, 1), CHANGED_RGBA)
        self.assertEqual(overlay.pixel(0, 0)[:3], (0, 0, 0))

    def test_size_mismatch_is_reported_not_compared(self) -> None:
        diff = compare_rasters(self._solid(2, 2, (0, 0, 0)), self._solid(3, 2, (0, 0, 0)))
        self.assertTrue(diff.size_mismatch)
        self.assertFalse(diff.identical)
        self.assertIsNone(diff.overlay_png)

    def test_compare_png_bytes_round_trip(self) -> None:
        before = encode_png(self._solid(3, 3, (1, 2, 3)))
        after = encode_png(self._solid(3, 3, (1, 2, 4)))
        diff = compare_png_bytes(before, after)
        self.assertEqual(diff.changed_pixels, 9)
        self.assertEqual(diff.bbox, (0, 0, 3, 3))


if __name__ == "__main__":
    unittest.main()
