"""Scan DATA_*.BIN for LZ chunks (u16 BE size + snlz stream with end marker, ending exactly after the marker) and report coverage.

    python tools/scan_lz.py [FILE...]
"""
import glob
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import snlz  # noqa: E402

FILES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extracted", "disc", "files")


def try_chunk(d, o):
    if o + 4 > len(d):
        return None
    size = struct.unpack(">H", d[o:o + 2])[0]
    if size < 16:
        return None
    try:
        out, end = snlz.decompress(d, o + 2, limit=size + 1)
    except (ValueError, IndexError):
        return None
    if len(out) != size:
        return None
    return size, end


def scan(d, min_size=64):
    found, o = [], 0
    while o < len(d) - 4:
        r = try_chunk(d, o)
        if r and r[0] >= min_size:
            found.append((o, r[0], r[1]))
            o = r[1]
        else:
            o += 1
    return found


def main():
    names = sys.argv[1:] or sorted(glob.glob(os.path.join(FILES, "DATA_*.BIN")))
    tot_c = tot = 0
    for fn in names:
        fn = fn if os.path.exists(fn) else os.path.join(FILES, fn)
        d = open(fn, "rb").read()
        ch = scan(d)
        comp = sum(e - o for o, s, e in ch)
        dec = sum(s for o, s, e in ch)
        tot_c += comp
        tot += len(d)
        print(f"{os.path.basename(fn):14s} {len(d):7d} bytes  {len(ch):4d} chunks  compressed {comp:7d} ({100 * comp // len(d):3d}%)  -> {dec:8d} bytes")
    print(f"total: {tot_c} of {tot} bytes are LZ chunks ({100 * tot_c // tot}%)")


if __name__ == "__main__":
    main()
