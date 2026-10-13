"""Record the original's start-up screens (legal text, Konami logo) from the oracle as a VDP movie: extracted/psp/boot.mov

    python tools/bootmovie.py [LAST_FRAME]        default 990 (the logo has faded; the original asks for the backup RAM next, which the port skips)

Per frame the VDP state is diffed against the previous frame; the PSP applies the diffs to its Vdp and renders it like any other scene (the boot screens use no
raster effects: one H-int segment).
    header  'BMV1', u32 nframes, u32 fps_x100
    frame   u8 flags (1 CRAM, 2 VSRAM, 4 registers, 8 display off), u16 nblocks, nblocks x { u16 block (64 bytes each), data[64] }, [cram 128] [vsram 80] [regs 24]
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import scdsim as S  # noqa: E402

OUT = os.path.join(ROOT, "extracted", "psp", "boot.mov")


def main():
    last = int(sys.argv[1]) if len(sys.argv) > 1 else 990
    s = S.System(quiet=True)
    prev_vram = bytes(0x10000)
    prev_cram = bytes(128)
    prev_vsram = bytes(0x50)
    prev_regs = bytes(24)
    frames = []
    while s.frame < last:
        s.run_more(1)
        v = s.vdp
        vram, cram, vsram, regs = bytes(v.vram), bytes(v.cram), bytes(v.vsram), bytes(v.reg[:24])
        blocks = [b for b in range(1024) if vram[64 * b:64 * b + 64] != prev_vram[64 * b:64 * b + 64]]
        flags = (1 if cram != prev_cram else 0) | (2 if vsram != prev_vsram else 0) | (4 if regs != prev_regs else 0)
        rec = struct.pack("<BH", flags, len(blocks)) + b"".join(struct.pack("<H", b) + vram[64 * b:64 * b + 64] for b in blocks)
        if flags & 1:
            rec += cram
        if flags & 2:
            rec += vsram
        if flags & 4:
            rec += regs
        frames.append(rec)
        prev_vram, prev_cram, prev_vsram, prev_regs = vram, cram, vsram, regs
    data = b"BMV1" + struct.pack("<II", len(frames), 6000) + b"".join(frames)
    open(OUT, "wb").write(data)
    print("boot.mov: %d frames, %d bytes" % (len(frames), len(data)))


if __name__ == "__main__":
    main()
