"""Frame renderer for the oracle (tools/scdsim.py) that also plays the VDP's horizontal interrupts.

The game splits the screen with H-ints (the handler the IP installs through the gate array's HINT register, $A12006 -> $FF0000 | value): they change
scroll, palette and registers on chosen scanlines - the text window and the menu live below such a split. The oracle runs one frame as 'V-int, then
let both CPUs work', so this module plays the scanlines afterwards: for every H-int that is due it runs the real handler on the main CPU, records the
VDP state it leaves and renders each stretch of lines with the state that was valid for it.

    img = hintview.frame_image(system)           # PIL image 256 x 224 (the state afterwards is what the game left, as on hardware)
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vdpview  # noqa: E402
from unicorn.m68k_const import UC_M68K_REG_A7, UC_M68K_REG_PC, UC_M68K_REG_SR  # noqa: E402


def _snap(vdp):
    return (bytes(vdp.vram), bytes(vdp.cram), bytes(vdp.vsram), tuple(vdp.reg))


def _inject(s, vector, max_insns=20000):
    uc = s.main
    sr = uc.reg_read(UC_M68K_REG_SR)
    pc = uc.reg_read(UC_M68K_REG_PC)
    a7 = uc.reg_read(UC_M68K_REG_A7)
    uc.mem_write(a7 - 6, struct.pack(">HI", sr, pc))
    uc.reg_write(UC_M68K_REG_A7, a7 - 6)
    uc.reg_write(UC_M68K_REG_SR, 0x2400)
    try:
        uc.emu_start(vector, pc, count=max_insns)
    except Exception:  # noqa: BLE001
        pass
    uc.reg_write(UC_M68K_REG_PC, pc)
    uc.reg_write(UC_M68K_REG_SR, sr)
    uc.reg_write(UC_M68K_REG_A7, a7)


def frame_image(s, play=True):
    vdp = s.vdp
    segs = []                                   # (first line, state)
    cur = _snap(vdp)
    segs.append((0, cur))
    if play and s.main_started and (vdp.reg[0] & 0x10):
        vector = 0xFF0000 | (s.ga[6] << 8) | s.ga[7]
        n = vdp.reg[10]
        counter = n
        a7 = s.main.reg_read(UC_M68K_REG_A7)
        saved_regs = [s.main.reg_read(r) for r in range(0, 0)]
        for line in range(224):
            counter -= 1
            if counter < 0:
                counter = vdp.reg[10]
                if vdp.reg[0] & 0x10:
                    _inject(s, vector)
                    st = _snap(vdp)
                    if st != cur and line + 1 < 224:
                        cur = st
                        segs.append((line + 1, cur))
                    elif st != cur:
                        cur = st
    global LAST_SEGS
    LAST_SEGS = segs                            # (first line, (vram, cram, vsram, regs)) per stretch, for tools that want the raster description
    imgs = []
    for k, (l0, st) in enumerate(segs):
        l1 = segs[k + 1][0] if k + 1 < len(segs) else 224
        img = vdpview.render(st[0], st[1], st[2], list(st[3]))
        imgs.append((l0, l1, img))
    base = imgs[0][2].copy()
    for l0, l1, img in imgs[1:]:
        w = base.size[0]
        base.paste(img.crop((0, l0, w, min(l1, img.size[1]))), (0, l0))
    return base, len(segs)
