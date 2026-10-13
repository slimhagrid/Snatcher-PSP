"""Extract the dialogue font of the game (SUBCODE.BIN) for the PSP engine: extracted/psp/font.bin

The text printer ($13BC8 ... $13F86) draws proportional text from an 8x8 1-bit font: glyph k (character code $20 + k) is 8 bytes (one per row, MSB =
leftmost pixel) at $14B7C + 8k, and its advance width in pixels is the byte at $14EAC + k.

File: 'SFN1', u16 first code ($20), u16 count, count x 8 bytes of bitmap, count bytes of advance width.

    python tools/fontpack.py
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "extracted", "disc", "files")
OUT = os.path.join(ROOT, "extracted", "psp")
FIRST, COUNT = 0x20, 0x60            # $20 ... $7F ($7F = the copyright sign)


def main():
    d = open(os.path.join(FILES, "SUBCODE.BIN"), "rb").read()
    base = 0xD400
    glyphs = d[0x14B7C - base:0x14B7C - base + 8 * COUNT]
    widths = d[0x14EAC - base:0x14EAC - base + COUNT]
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "font.bin")
    open(path, "wb").write(b"SFN1" + struct.pack(">HH", FIRST, COUNT) + glyphs + widths)
    print("wrote", path, len(glyphs) + len(widths) + 8, "bytes")


if __name__ == "__main__":
    sys.exit(main())
