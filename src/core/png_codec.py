"""Minimal PNG decode and encode with no third-party dependencies.

Supports 8-bit grayscale, RGB, gray+alpha, and RGBA images that are not
interlaced. That covers the screenshots produced by the emulator tooling and
the diff overlays written by ``visual_diff``. Anything else (palette, 16-bit,
Adam7) raises ``ValueError`` so callers can report the image as unreadable
instead of comparing garbage.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


@dataclass
class RasterImage:
    width: int
    height: int
    rgba: bytes  # width * height * 4 bytes, row-major

    def pixel(self, x: int, y: int) -> tuple[int, int, int, int]:
        offset = (y * self.width + x) * 4
        return (
            self.rgba[offset],
            self.rgba[offset + 1],
            self.rgba[offset + 2],
            self.rgba[offset + 3],
        )


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter(filter_type: int, row: bytearray, prior: bytearray, bpp: int) -> bytearray:
    if filter_type == 0:
        return row
    if filter_type == 1:
        for i in range(bpp, len(row)):
            row[i] = (row[i] + row[i - bpp]) & 0xFF
        return row
    if filter_type == 2:
        for i in range(len(row)):
            row[i] = (row[i] + prior[i]) & 0xFF
        return row
    if filter_type == 3:
        for i in range(len(row)):
            left = row[i - bpp] if i >= bpp else 0
            row[i] = (row[i] + ((left + prior[i]) >> 1)) & 0xFF
        return row
    if filter_type == 4:
        for i in range(len(row)):
            left = row[i - bpp] if i >= bpp else 0
            up_left = prior[i - bpp] if i >= bpp else 0
            row[i] = (row[i] + _paeth(left, prior[i], up_left)) & 0xFF
        return row
    raise ValueError(f"unknown PNG filter type {filter_type}")


def decode_png(data: bytes) -> RasterImage:
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG file")
    pos = len(PNG_SIGNATURE)
    width = height = bit_depth = color_type = interlace = None
    idat = bytearray()
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            if len(chunk) < 13:
                raise ValueError("PNG IHDR chunk is truncated")
            width, height, bit_depth, color_type, _compression, _filter, interlace = struct.unpack(
                ">IIBBBBB", chunk[:13],
            )
        elif kind == b"IDAT":
            idat.extend(chunk)
        elif kind == b"IEND":
            break
    if width is None or height is None:
        raise ValueError("PNG missing IHDR")
    if bit_depth != 8:
        raise ValueError(f"unsupported PNG bit depth {bit_depth}")
    if color_type not in _CHANNELS:
        raise ValueError(f"unsupported PNG color type {color_type}")
    if interlace:
        raise ValueError("interlaced PNG is not supported")

    channels = _CHANNELS[color_type]
    stride = width * channels
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error as exc:
        raise ValueError(f"PNG image data is corrupt: {exc}") from exc
    if len(raw) < height * (stride + 1):
        raise ValueError("PNG image data is truncated")

    rgba = bytearray(width * height * 4)
    prior = bytearray(stride)
    for y in range(height):
        base = y * (stride + 1)
        filter_type = raw[base]
        row = _unfilter(filter_type, bytearray(raw[base + 1:base + 1 + stride]), prior, channels)
        prior = row
        for x in range(width):
            src = x * channels
            dst = (y * width + x) * 4
            if color_type == 0:
                g = row[src]
                rgba[dst:dst + 4] = bytes((g, g, g, 255))
            elif color_type == 2:
                rgba[dst:dst + 4] = bytes((row[src], row[src + 1], row[src + 2], 255))
            elif color_type == 4:
                g = row[src]
                rgba[dst:dst + 4] = bytes((g, g, g, row[src + 1]))
            else:
                rgba[dst:dst + 4] = row[src:src + 4]
    return RasterImage(width=width, height=height, rgba=bytes(rgba))


def _chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def encode_png(image: RasterImage) -> bytes:
    """Encode as 8-bit RGBA using the 'None' filter on every row."""
    if image.width <= 0 or image.height <= 0:
        raise ValueError("cannot encode an empty image")
    if len(image.rgba) != image.width * image.height * 4:
        raise ValueError("RGBA buffer does not match the image size")
    stride = image.width * 4
    raw = bytearray()
    for y in range(image.height):
        raw.append(0)
        raw.extend(image.rgba[y * stride:(y + 1) * stride])
    header = struct.pack(">IIBBBBB", image.width, image.height, 8, 6, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + _chunk(b"IEND", b"")
    )
