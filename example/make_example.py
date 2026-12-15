import struct
import zlib
from pathlib import Path

SIZE = 448


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def write_png(name, x, y, channels):
    header = struct.pack(">IIBBBBB", SIZE, SIZE, 8, 2 if channels == 3 else 0, 0, 0, 0)
    stride = 1 + SIZE * channels
    pixels = bytearray(stride * SIZE)
    for row in range(y, y + 64):
        start = row * stride + 1 + x * channels
        pixels[start : start + 64 * channels] = b"\xff" * (64 * channels)

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(pixels, 9))
        + chunk(b"IEND", b"")
    )
    Path(__file__).with_name(name).write_bytes(png)


if __name__ == "__main__":
    write_png("target.png", 192, 80, 3)
    write_png("ref.png", 80, 256, 3)
    write_png("ref_mask.png", 80, 256, 1)
