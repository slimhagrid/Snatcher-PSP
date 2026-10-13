"""Snatcher LZ decompressor (SUBCODE $F348), ported from the 68000 routine.

Stream: flag bytes, 8 flags each, LSB first. Flag 0 = copy one literal byte.  Flag 1 = read byte b0:
  b0 <  0x80 : if b0 == 0x1F -> end of data.  Otherwise length = (b0 & 0x1F) + 3, distance = ((b0 >> 5) & 3) << 8 | next byte.
  0x80..0xBF : length = (b0 >> 4) - 7 + 1  (2..5), distance = b0 & 0x0F.
  0xC0..0xFF : literal run of (b0 - 0xB8) bytes (8..71).
The wrapper at $F32C first pops one big-endian word (stored in d7 on return) that precedes the stream.
"""


def decompress(src, pos=0, limit=None):
    """Decode the LZ stream starting at src[pos] (after any header word). Returns (output bytearray, end position)."""
    out = bytearray()
    flags = 0
    nbits = 0
    n = len(src)
    while pos < n:
        if nbits == 0:
            flags = src[pos]
            pos += 1
            nbits = 8
        bit = flags & 1
        flags >>= 1
        nbits -= 1
        if not bit:
            out.append(src[pos])
            pos += 1
        else:
            b0 = src[pos]
            pos += 1
            if b0 < 0x80:
                if b0 == 0x1F:
                    return out, pos
                dist = ((b0 >> 5) & 3) << 8 | src[pos]
                pos += 1
                length = (b0 & 0x1F) + 3
            elif b0 < 0xC0:
                dist = b0 & 0x0F
                length = (b0 >> 4) - 7 + 1
            else:
                length = b0 - 0xB8
                out += src[pos:pos + length]
                pos += length
                continue
            if dist == 0 or dist > len(out):
                raise ValueError(f"bad distance {dist} at output {len(out)}")
            for _ in range(length):
                out.append(out[-dist])
        if limit and len(out) >= limit:
            break
    raise ValueError("stream ended without end marker")
