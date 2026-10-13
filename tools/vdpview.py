"""Render a tools/vdp.py state (or a VRAM / CRAM / VSRAM dump) to an image: planes A / B, sprites, priorities, scrolling.

    python tools/vdpview.py <dump dir> <out.png>            # frame from a scdsim --dump directory (needs regs.bin)
    python tools/vdpview.py <dump dir> <out.png> --tiles    # the whole of VRAM as a tile sheet (palette line 0..3 side by side)
"""
import os
import sys

import numpy as np
from PIL import Image


def palette(cram):
    pal = np.zeros((64, 3), np.uint8)
    for i in range(64):
        w = (cram[2 * i] << 8) | cram[2 * i + 1]
        pal[i] = (((w >> 1) & 7) * 36, ((w >> 5) & 7) * 36, ((w >> 9) & 7) * 36)
    return pal


def tiles4(vram):
    """All 2048 8x8 tiles as colour indices: array (2048, 8, 8)."""
    v = np.frombuffer(bytes(vram), np.uint8).reshape(2048, 32)
    out = np.zeros((2048, 8, 8), np.uint8)
    out[:, :, 0::2] = (v >> 4).reshape(2048, 8, 4)
    out[:, :, 1::2] = (v & 15).reshape(2048, 8, 4)
    return out


def tile_sheet(vram, cram, per_row=64):
    t = tiles4(vram)
    pal = palette(cram)
    n = 2048
    rows = n // per_row
    img = np.zeros((rows * 8, per_row * 8), np.uint8)
    for r in range(rows):
        for c in range(per_row):
            img[r * 8:r * 8 + 8, c * 8:c * 8 + 8] = t[r * per_row + c]
    return Image.fromarray(pal[img[:, :] + 0].astype(np.uint8), "RGB") if False else _apply(img, pal, 0)


def _apply(idx, pal, line):
    return Image.fromarray(pal[idx + 16 * line].astype(np.uint8), "RGB")


def render(vram, cram, vsram, reg, layers="ABS"):
    t = tiles4(vram)
    pal = palette(cram)
    w = 320 if reg[12] & 1 else 256
    h = 240 if reg[1] & 8 else 224
    cells = {0: 32, 1: 64, 3: 128}
    pw = cells.get(reg[16] & 3, 32)
    ph = cells.get((reg[16] >> 4) & 3, 32)
    nt = {"A": (reg[2] & 0x38) << 10, "B": (reg[4] & 7) << 13}
    hs_base = (reg[13] & 0x3F) << 10
    hs_mode = reg[11] & 3
    vs_mode = (reg[11] >> 2) & 1

    def plane(name):
        base = nt[name]
        ent = np.frombuffer(bytes(vram[base:base + pw * ph * 2]), ">u2").reshape(ph, pw)
        full = np.zeros((ph * 8, pw * 8), np.uint8)       # colour index incl. palette line
        pri = np.zeros((ph * 8, pw * 8), bool)
        for y in range(ph):
            for x in range(pw):
                e = int(ent[y, x])
                tile = t[e & 0x7FF]
                if e & 0x1000:
                    tile = tile[::-1]
                if e & 0x800:
                    tile = tile[:, ::-1]
                px = np.where(tile > 0, tile + 16 * ((e >> 13) & 3), 0)
                full[y * 8:y * 8 + 8, x * 8:x * 8 + 8] = px
                if e & 0x8000:
                    pri[y * 8:y * 8 + 8, x * 8:x * 8 + 8] = True
        return full, pri

    def scrolled(name, full, pri):
        k = 0 if name == "A" else 1
        out = np.zeros((h, w), np.uint8)
        outp = np.zeros((h, w), bool)
        H, W = full.shape
        for y in range(h):
            if hs_mode == 0:
                a = hs_base + 2 * k
            elif hs_mode == 2:
                a = hs_base + 4 * (y // 8) * 1 * 2 // 2 * 1 + 2 * k if False else hs_base + (y & ~7) * 4 + 2 * k
            else:
                a = hs_base + y * 4 + 2 * k
            hsv = (vram[a] << 8) | vram[a + 1] if a + 1 < 0x10000 else 0
            hsv = hsv & 0x3FF
            for x0 in range(0, w, 16 if vs_mode else w):
                span = 16 if vs_mode else w
                vi = (x0 // 16) * 4 + 2 * k if vs_mode else 2 * k
                vsv = ((vsram[vi] << 8) | vsram[vi + 1]) & 0x3FF if vi + 1 < len(vsram) else 0
                sy = (y + vsv) % H
                xs = (np.arange(x0, min(x0 + span, w)) - hsv) % W
                out[y, x0:x0 + len(xs)] = full[sy, xs]
                outp[y, x0:x0 + len(xs)] = pri[sy, xs]
        return out, outp

    A, Ap = scrolled("A", *plane("A"))
    B, Bp = scrolled("B", *plane("B"))

    # sprites
    sat = (reg[5] & 0x7F) << 9
    spr = np.zeros((h, w), np.uint8)
    sprp = np.zeros((h, w), bool)
    seen, idx, count = set(), 0, 0
    while idx not in seen and count < 80:
        seen.add(idx)
        o = (sat + idx * 8) & 0xFFF8
        y = (((vram[o] << 8) | vram[o + 1]) & 0x3FF) - 128
        sz = (vram[o + 2] << 8 | vram[o + 3])
        link = sz & 0x7F
        sw, sh = ((sz >> 10) & 3) + 1, ((sz >> 8) & 3) + 1
        attr = (vram[o + 4] << 8) | vram[o + 5]
        x = (((vram[o + 6] << 8) | vram[o + 7]) & 0x1FF) - 128
        base = attr & 0x7FF
        for cx in range(sw):
            for cy in range(sh):
                tile = t[(base + cx * sh + cy) & 0x7FF]
                if attr & 0x1000:
                    tile = tile[::-1]
                if attr & 0x800:
                    tile = tile[:, ::-1]
                tx = x + (sw - 1 - cx if attr & 0x800 else cx) * 8
                ty = y + (sh - 1 - cy if attr & 0x1000 else cy) * 8
                for yy in range(8):
                    py = ty + yy
                    if not 0 <= py < h:
                        continue
                    for xx in range(8):
                        px = tx + xx
                        if 0 <= px < w and tile[yy, xx] and not spr[py, px]:
                            spr[py, px] = tile[yy, xx] + 16 * ((attr >> 13) & 3)
                            sprp[py, px] = bool(attr & 0x8000)
        count += 1
        idx = link
        if idx == 0:
            break

    bd = reg[7] & 0x3F
    out = np.full((h, w), bd, np.uint8)
    on = {id(A): "A" in layers, id(B): "B" in layers, id(spr): "S" in layers}
    for layer, p in ((B, ~Bp), (A, ~Ap), (spr, ~sprp), (B, Bp), (A, Ap), (spr, sprp)):
        if not on[id(layer)]:
            continue
        m = (layer != 0) & p
        out[m] = layer[m]
    return Image.fromarray(pal[out], "RGB")


def load(dump):
    d = lambda n: open(os.path.join(dump, n), "rb").read()  # noqa: E731
    reg = list(d("regs.bin")) if os.path.exists(os.path.join(dump, "regs.bin")) else [0] * 24
    return d("vram.bin"), d("cram.bin"), d("vsram.bin"), reg


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return
    vram, cram, vsram, reg = load(sys.argv[1])
    if "--tiles" in sys.argv:
        img = tile_sheet(vram, cram)
    else:
        img = render(vram, cram, vsram, reg)
    img.save(sys.argv[2])
    print("saved", sys.argv[2], img.size)


if __name__ == "__main__":
    main()
