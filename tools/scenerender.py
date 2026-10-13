"""Reference renderer for a scene entry after N frames: planes A + B with the entry's scroll, plus the objects' sprites (tools/animvm.py).

    python tools/scenerender.py DATA_H15 4 60 out.png
The PSP viewer (src/anim.c + src/vdp.c) is checked against this by tools/sgp_check.py.
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import animvm  # noqa: E402
import dataconv  # noqa: E402
import vdpview  # noqa: E402

SAT_BASE = 0xFE00
HSCROLL_BASE = 0xF800


SOLID_TILE = 0x1FE0                                   # tile $FF: solid colour 7 (black), the window set-up $13D4E writes it; scenes use it (plane A $80FF) to blank the border of the picture


def fresh_vram():
    vram = bytearray(0x10000)
    vram[SOLID_TILE:SOLID_TILE + 32] = bytes([0x77]) * 32
    return vram


def vram_for(df, entry, cache=None):
    """VRAM after the entry's upload lists (chunks decoded with tools/snlz.py)."""
    vram = fresh_vram()
    for r in df.entries[entry]:
        for u in r.get("uploads", []):
            data = cache(u["file_off"]) if cache else df.chunk(u["file_off"])[0]
            vram[u["vram"]:u["vram"] + len(data)] = data[:0x10000 - u["vram"]]
    return vram


def image_of(df, sc, cache=None, layers="ABS", base_vram=None):
    """picture of a Scene in its current state (uploads applied so far, current sprites / scroll, the palette the VDP shows)"""
    vram = bytearray(base_vram) if base_vram is not None else fresh_vram()
    for dst, off, _delay in sc.applied:
        data = cache(off) if cache else df.chunk(off)[0]
        vram[dst:dst + len(data)] = data[:0x10000 - dst]
    for _fr, dst, data in sc.vram_patches:
        vram[dst:dst + len(data)] = data[:0x10000 - dst]
    sat = sc.sat()
    vram[SAT_BASE:SAT_BASE + 512] = bytes(512)
    vram[SAT_BASE:SAT_BASE + len(sat)] = sat
    for k in range(2):
        vram[HSCROLL_BASE + 2 * k:HSCROLL_BASE + 2 * k + 2] = struct.pack(">H", sc.hs[k] & 0x3FF)
    vsram = bytearray(0x50)
    for k in range(2):
        vsram[2 * k:2 * k + 2] = struct.pack(">H", sc.vs[k] & 0x3FF)
    reg = list(dataconv.DEFAULT_REGS)
    reg[5] = 0x7F
    r16 = dataconv.entry_reg16(df.entries[sc.entry_no])
    if r16 is None:
        r16 = dataconv.entry_reg16_inh(df.name, sc.entry_no)
    if r16 is not None:
        reg[16] = r16
    return vdpview.render(vram, sc.cram_shown, vsram, reg, layers=layers)


def render_entry(df, entry, frames, init_cram=None, cache=None, layers="ABS", base_vram=None, latency=0, snd_bits=3, vram_lag=0, base_wbuf=None, flags=(0, 0, 0), scroll=None, reg16_prev=None):
    """(PIL image, Scene) after `frames` VM steps: uploads applied one entry per frame (with their delays), the palette queue run, objects animated.
    init_cram = the 128 bytes of CRAM before the scene starts (None = black); base_vram = VRAM before the uploads (None = empty)."""
    vram = bytearray(base_vram) if base_vram is not None else fresh_vram()
    if dataconv.entry_reg16(df.entries[entry]) is not None:   # record type 8: the main CPU re-initialises the VDP memory ($FF15B0): tiles, both name tables, sprite table
        vram[0:0xD000] = bytes(0xD000)
        vram[SOLID_TILE:SOLID_TILE + 32] = bytes([0x77]) * 32
        vram[0xE000:0xF000] = bytes(0x1000)
        vram[0xF800:0xFA00] = bytes(0x200)
    if not flags[2] & 2:                                  # $7887: the main CPU clears both name tables after the scene change
        vram[0xC000:0xD000] = bytes(0x1000)
        vram[0xE000:0xF000] = bytes(0x1000)
    sc = animvm.Scene(df, entry, init_cram=init_cram, latency=latency, snd_bits=snd_bits, base_wbuf=base_wbuf, flags=flags, scroll=scroll)
    for _ in range(frames):
        sc.step()
    shown = sc.applied_hist[frames - 1 - vram_lag] if frames - 1 - vram_lag >= 0 and sc.applied_hist else 0
    for dst, off, _delay in sc.applied[:shown]:
        data = cache(off) if cache else df.chunk(off)[0]
        vram[dst:dst + len(data)] = data[:0x10000 - dst]
    for fr, dst, data in sc.vram_patches:                 # event-engine DMAs (dissolves, tile effects), in the order they were queued
        if fr <= frames - 1 - vram_lag:
            vram[dst:dst + len(data)] = data[:0x10000 - dst]
    sc.vram_final = vram
    sat = sc.sat()
    vram[SAT_BASE:SAT_BASE + 512] = bytes(512)
    vram[SAT_BASE:SAT_BASE + len(sat)] = sat
    for k in range(2):
        vram[HSCROLL_BASE + 2 * k:HSCROLL_BASE + 2 * k + 2] = struct.pack(">H", sc.hs[k] & 0x3FF)
    vsram = bytearray(0x50)
    for k in range(2):
        vsram[2 * k:2 * k + 2] = struct.pack(">H", sc.vs[k] & 0x3FF)
    reg = list(dataconv.DEFAULT_REGS)
    reg[5] = 0x7F
    r16 = dataconv.entry_reg16(df.entries[entry])
    if r16 is None:
        r16 = reg16_prev if reg16_prev is not None else dataconv.entry_reg16_inh(df.name, entry)
    if r16 is not None:
        reg[16] = r16
    return vdpview.render(vram, sc.cram_shown, vsram, reg, layers=layers), sc


def main():
    name, entry, frames, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    df = dataconv.DataFile(os.path.join(dataconv.FILES, name + ".BIN"))
    inits = dataconv.entry_inits(df)
    img, sc = render_entry(df, entry, frames, inits[entry])
    img.resize((img.width * 2, img.height * 2)).save(out)
    print("saved", out, len(sc.sprites()), "sprites")


if __name__ == "__main__":
    main()
