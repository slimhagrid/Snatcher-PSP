"""scdsim.System plus the sub CPU's timer interrupt (INT3, vector $5F84 -> SUBCODE $D48E, 4 ticks per 60 Hz frame: GA timer $87 = 136 x 30.72 us) and
logging of the RF5C164 PCM chip (registers $FF0000-$FF001F, wave RAM window $FF2000-$FF3FFF), so that the original sound drivers run for real.

    sys = AudioSystem()
    sys.pcm_log: list of (frame, offset, value, size)          register writes (offset in $FF0000 space)
    sys.wave_log: list of (frame, bank, offset, size)           wave RAM writes (offset into the 4 KB window)
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scdsim as S  # noqa: E402
from unicorn import UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ  # noqa: E402
from unicorn.m68k_const import UC_M68K_REG_A7, UC_M68K_REG_PC, UC_M68K_REG_SR  # noqa: E402

INT3_HANDLER = 0xD48E
TICKS_PER_FRAME = 4


class AudioSystem(S.System):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.int3_due = 0
        self.int3_count = 0
        self.pcm_log = []
        self.wave_writes = 0
        self.pcm_reads = []
        self.sub.hook_add(UC_HOOK_MEM_WRITE, self._pcm_write, begin=0xFF0000, end=0xFF3FFF)
        self.in_sub_call = False
        self.ym_log = []                                  # (frame, port 0-3, value): $A04000-$A04003
        self.psg_log = []                                 # (frame, value): $C00011
        self.logging = True
        self.pcm_bank = 0
        self.wave_log = []                               # (frame, index, value)

    def _ym_write(self, uc, off, size, value, ud):
        super()._ym_write(uc, off, size, value, ud)
        if self.logging:
            self.ym_log.append((self.frame, off & 3, value & 0xFF))

    def _vdp_write(self, uc, off, size, value, ud):
        if (off & 0x1F) == 0x11 and self.logging:
            self.psg_log.append((self.frame, value & 0xFF))
        super()._vdp_write(uc, off, size, value, ud)

    def _pcm_write(self, uc, access, addr, size, value, ud):
        """RF5C164: registers at the odd addresses of $FF0000-$FF001F (reg n at $FF0001 + 2n), the 4 KB wave window at the odd addresses of $FF2000-$FF3FFF
        (word writes land their low byte on the odd address); CTRL (reg 7): bit 7 chip on, bit 6 = 1 selects a channel (bits 0-2) else a 4 KB wave bank (bits 0-3)."""
        base = addr - 0xFF0000
        for k in range(size):
            off = base + k
            if not off & 1:
                continue
            v = (value >> (8 * (size - 1 - k))) & 0xFF
            if off < 0x20:
                reg = off >> 1
                self.pcm_log.append((self.frame, reg, v))
                if reg == 7 and not (v & 0x40):
                    self.pcm_bank = v & 15
            elif off >= 0x2000:
                idx = (self.pcm_bank << 12) | ((off - 0x2000) >> 1)
                self.pcm_ram[idx] = v
                self.wave_writes += 1
                self.wave_log.append((self.frame, idx, v))

    def sub_step(self, n):
        uc = self.sub
        if self.int3_due > 0 and self.sub_init_done and self.sub_saved is None:
            sr = uc.reg_read(UC_M68K_REG_SR)
            if (sr & 0x700) < 0x300:
                self.int3_due -= 1
                self.int3_count += 1
                sp = uc.reg_read(UC_M68K_REG_A7) - 6
                uc.mem_write(sp, struct.pack(">HI", sr, uc.reg_read(UC_M68K_REG_PC)))
                uc.reg_write(UC_M68K_REG_A7, sp)
                uc.reg_write(UC_M68K_REG_SR, (sr & ~0x700) | 0x2300)
                uc.reg_write(UC_M68K_REG_PC, INT3_HANDLER)
        super().sub_step(n)

    def run_more(self, frames, rounds=120, chunk=1500):
        if not hasattr(self, "sub_init_done"):
            self.sub_init_done = False
            self.sub_saved = None
            self.sub_start(S.SP_INIT)
        for _ in range(frames):
            self.frame += 1
            self.pad = 0
            for name, f0, f1 in self.presses:
                if f0 <= self.frame <= f1:
                    self.pad |= self.PAD_BITS[name]
            self.main_vint()
            timer_on = self.ga[0x32 + 1] & 0x08 != 0
            for r in range(rounds):
                if timer_on and r % (rounds // TICKS_PER_FRAME) == 0:
                    self.int3_due += 1
                self.yield_now = False
                if not self.main_slice(chunk):
                    return
                self.sub_step(chunk)
