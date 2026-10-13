"""Oracle check of the palette queue port:  python tools/palq_check.py

Run the original palette queue code ($E41A add, $E4B4 consumer) in the oracle for every command id and compare the 256-byte palette buffer after each
step with tools/animvm.py PalQueue, fed the same memory image."""
import random
import struct
import sys

import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scdsim as S  # noqa: E402
import animvm  # noqa: E402
from unicorn import m68k_const as M  # noqa: E402


class FakeMem:
    def __init__(self, prg):
        self.p = prg

    def u8(self, a):
        return self.p[a] if 0 <= a < len(self.p) else 0

    def u16(self, a):
        return (self.u8(a) << 8) | self.u8(a + 1)

    def u32(self, a):
        return (self.u16(a) << 16) | self.u16(a + 2)


def cram_words(rng, n):
    return b"".join(struct.pack(">H", (rng.randrange(8) << 9) | (rng.randrange(8) << 5) | (rng.randrange(8) << 1)) for _ in range(n))


s = S.System(quiet=True)
s.run_more(40)
uc = s.sub
rng = random.Random(7)
BUF = 0x36100
bad_total = 0
cases = []
for cid in range(1, 11):
    for delay in (0, 2):
        for dest, cnt in ((0, 64), (0x20, 16), (0x1E, 3)):
            cases.append((cid, delay, dest, cnt))
for cid, delay, dest, cnt in cases:
    prg = s.prg_m
    prg[0x9000:0x90C0] = bytes(0xC0)
    prg[0x90C0:0x90C4] = struct.pack(">I", 0x8FF0)
    prg[0x7886] = 0
    prg[0x78CA] = 0
    # data: two palettes, payload at $7D000
    pal1, pal2 = 0x7C000, 0x7C200
    prg[pal1:pal1 + 2 * cnt] = cram_words(rng, cnt)
    prg[pal2:pal2 + 2 * cnt] = cram_words(rng, cnt)
    pay = 0x7D000
    prg[pay:pay + 4] = bytes([cid, delay, dest, cnt - 1])
    if cid in (1, 6):
        prg[pay + 4:pay + 16] = struct.pack(">III", pal1, pal2, 0xFFFF0000)
    else:
        prg[pay + 4:pay + 12] = struct.pack(">II", pal1, 0xFFFF0000)
    init = bytes(rng.randrange(256) & 0xEE for _ in range(256))
    init = bytes((b & 0x0E) if i % 2 == 0 else (b & 0xEE) for i, b in enumerate(init))
    s.wrd_m[BUF:BUF + 256] = init
    # original: add + consume
    uc.reg_write(M.UC_M68K_REG_A1, pay)
    s.sub_call(0xE41A)
    orig = []
    for _ in range(40):
        s.sub_call(0xE4B4)
        orig.append(bytes(s.wrd_m[BUF:BUF + 256]))
    # port
    q = animvm.PalQueue(FakeMem(bytes(prg)))
    q.buf[:] = init
    q.add(pay)
    mine = []
    for _ in range(40):
        q.run()
        mine.append(bytes(q.buf))
    diff = [i for i in range(40) if orig[i] != mine[i]]
    if diff:
        bad_total += 1
        print("MISMATCH id", cid, "delay", delay, "dest", dest, "count", cnt, "first differing step", diff[0])
print(len(cases), "cases (ids 1-10 x delays 0/2 x 3 ranges), 40 steps each;", bad_total, "differ")
sys.exit(1 if bad_total else 0)
