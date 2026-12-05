"""Tiny dependency-free chart drawing: bar charts and a map placeholder as 2-bit paletted PNG files.

No imaging library is used, so the same input gives the same pixels on any machine. Text is drawn with a built-in 5x7 font
(upper case, digits and a few symbols); lower case is drawn as upper case.
"""
from __future__ import annotations

import struct
import zlib

_G = {
    "A": "01110 10001 10001 11111 10001 10001 10001", "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110", "D": "11110 10001 10001 10001 10001 10001 11110",
    "E": "11111 10000 10000 11110 10000 10000 11111", "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01111", "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110", "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001", "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001", "N": "10001 11001 10101 10011 10001 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110", "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101", "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110", "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110", "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 11011 10001", "X": "10001 10001 01010 00100 01010 10001 10001",
    "Y": "10001 10001 01010 00100 00100 00100 00100", "Z": "11111 00001 00010 00100 01000 10000 11111",
    "0": "01110 10001 10011 10101 11001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111", "3": "11110 00001 00001 01110 00001 00001 11110",
    "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
    ".": "00000 00000 00000 00000 00000 01100 01100", ",": "00000 00000 00000 00000 01100 00100 01000",
    "%": "11001 11010 00010 00100 01000 01011 10011", "$": "00100 01111 10100 01110 00101 11110 00100",
    "-": "00000 00000 00000 11111 00000 00000 00000", "+": "00000 00100 00100 11111 00100 00100 00000",
    "(": "00010 00100 01000 01000 01000 00100 00010", ")": "01000 00100 00010 00010 00010 00100 01000",
    "/": "00001 00001 00010 00100 01000 10000 10000", ":": "00000 01100 01100 00000 01100 01100 00000",
    "&": "01100 10010 10100 01000 10101 10010 01101", "'": "00100 00100 01000 00000 00000 00000 00000",
    " ": "00000 00000 00000 00000 00000 00000 00000",
}
GLYPHS = {k: v.split() for k, v in _G.items()}
WHITE, INK, BLUE, RED = 0, 1, 2, 3
PALETTE = bytes([255, 255, 255,   60, 60, 60,   46, 98, 160,   190, 60, 50])


def text_width(s: str, scale: int = 1) -> int:
    return len(s) * 6 * scale


class Canvas:
    def __init__(self, w: int, h: int):
        self.w, self.h = w, h
        self.px = bytearray(w * h)

    def rect(self, x0: int, y0: int, x1: int, y1: int, c: int) -> None:
        x0, x1 = max(0, min(x0, x1)), min(self.w, max(x0, x1))
        y0, y1 = max(0, min(y0, y1)), min(self.h, max(y0, y1))
        for y in range(y0, y1):
            row = y * self.w
            self.px[row + x0: row + x1] = bytes([c]) * (x1 - x0)

    def text(self, x: int, y: int, s: str, scale: int = 1, c: int = INK) -> None:
        for i, ch in enumerate(s.upper()):
            g = GLYPHS.get(ch, GLYPHS[" "])
            for r, bits in enumerate(g):
                for col, b in enumerate(bits):
                    if b == "1":
                        self.rect(x + (i * 6 + col) * scale, y + r * scale, x + (i * 6 + col + 1) * scale, y + (r + 1) * scale, c)

    def png(self) -> bytes:
        rows = []
        for y in range(self.h):
            line = self.px[y * self.w:(y + 1) * self.w]
            packed = bytearray((self.w + 3) // 4)
            for x, v in enumerate(line):
                packed[x // 4] |= v << (6 - 2 * (x % 4))
            rows.append(b"\x00" + bytes(packed))
        raw = b"".join(rows)

        def chunk(t: bytes, d: bytes) -> bytes:
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 2, 3, 0, 0, 0))
                + chunk(b"PLTE", PALETTE) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def bar_chart(title: str, cats: list[str], values: list[float], labels: list[str], *, w: int = 1280, h: int = 520) -> tuple[bytes, str]:
    """Vertical bars with a value label on each bar. Negative values hang below the zero line in red.
    Returns (png bytes, alt text). The alt text lists every label, so a program can read what the picture shows."""
    cv = Canvas(w, h)
    cv.text(20, 16, title, 4)
    left, right, top, bottom = 30, w - 20, 120, h - 130
    lo, hi = min(0.0, min(values)), max(0.0, max(values))
    span = (hi - lo) or 1.0
    zero_y = int(top + (hi / span) * (bottom - top))
    slot = (right - left) / len(values)
    for i, (cat, v, lab) in enumerate(zip(cats, values, labels)):
        x0 = int(left + i * slot + slot * 0.12)
        x1 = int(left + (i + 1) * slot - slot * 0.12)
        y = int(top + ((hi - v) / span) * (bottom - top))
        cv.rect(x0, min(y, zero_y), x1, max(y, zero_y) + 1, RED if v < 0 else BLUE)
        sc = 4 if len(lab) <= 5 else 3
        lw = text_width(lab, sc)
        lx = int((x0 + x1) / 2 - lw / 2)
        ly = (y - 8 * sc - 4) if v >= 0 else (max(y, zero_y) + 6)
        cv.text(lx, ly, lab, sc)
        cv.text(int((x0 + x1) / 2 - text_width(cat, 3) / 2), h - 56, cat, 3)
    cv.rect(left, zero_y, right, zero_y + 2, INK)
    alt = f"{title}. " + "; ".join(f"{c}: {l}" for c, l in zip(cats, labels)) + "."
    return cv.png(), alt


def placeholder_map(label: str, w: int = 520, h: int = 200) -> tuple[bytes, str]:
    cv = Canvas(w, h)
    cv.rect(10, 10, w - 10, 12, INK)
    cv.rect(10, h - 12, w - 10, h - 10, INK)
    cv.rect(10, 10, 12, h - 10, INK)
    cv.rect(w - 12, 10, w - 10, h - 10, INK)
    cv.rect(120, 60, 400, 140, BLUE)
    cv.text(int(w / 2 - text_width(label, 2) / 2), 90, label, 2, WHITE)
    cv.text(int(w / 2 - text_width("ILLUSTRATIVE ONLY", 1) / 2), 160, "ILLUSTRATIVE ONLY", 1)
    return cv.png(), f"{label}. Illustrative location map; made-up sample."
