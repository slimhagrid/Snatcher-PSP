"""Sega CD harness for Snatcher: runs the original 68000 programs under unicorn with the hardware stubbed.

This is a *reverse-engineering oracle*, not an emulator of the console. Both CPUs run the real code:
  main CPU: the IP (from the system area, 24 KB) at $FF0600, with a VDP model (tools/vdp.py), Z80 / YM2612 / I/O stubs;
  sub CPU : the SP boot program at $6000 (which then loads SUBCODE.BIN at $D400 and the rest).
PRG-RAM, Word RAM (2M mode) and the gate-array registers are one host buffer seen by both CPUs, so the comm registers, flags and
Word RAM hand-offs work for real. The SP's CD file library (entry $6910) is replaced by a reader of the extracted disc files and the
BIOS CD service ($5F22) is logged and ignored. Everything the game loads, sends or draws is logged: that is how file -> address
assignments, the command protocol and (via VRAM dumps) the graphics formats are recovered.

    python tools/scdsim.py [--frames N] [--dump DIR] [--bios FILE] [--quiet]
"""
import ctypes
import mmap
import os
import re
import struct
import sys

from unicorn import (Uc, UC_ARCH_M68K, UC_MODE_BIG_ENDIAN, UC_HOOK_CODE, UC_HOOK_INTR, UC_HOOK_MEM_UNMAPPED, UC_HOOK_MEM_WRITE, UcError,
                     UC_PROT_ALL)
from unicorn.m68k_const import (UC_CPU_M68K_M68000, UC_M68K_REG_A0, UC_M68K_REG_A1, UC_M68K_REG_A7, UC_M68K_REG_D0,
                                UC_M68K_REG_D1, UC_M68K_REG_PC, UC_M68K_REG_SR)
from unicorn import m68k_const as _m

SUB_REGS = [getattr(_m, f"UC_M68K_REG_D{i}") for i in range(8)] + [getattr(_m, f"UC_M68K_REG_A{i}") for i in range(7)] + [_m.UC_M68K_REG_A7, _m.UC_M68K_REG_SR, _m.UC_M68K_REG_PC]

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vdp import VDP  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdimage import Disc  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "extracted", "disc", "files")
SYSAREA = os.path.join(ROOT, "extracted", "disc", "system_area.bin")
def _find_cue():
    """the disc image: $SNATCHER_CUE, else the path tools/extract_disc.py remembered, else ./Snatcher (USA)/Snatcher (USA).cue"""
    if os.environ.get("SNATCHER_CUE"):
        return os.environ["SNATCHER_CUE"]
    mem = os.path.join(ROOT, "extracted", "disc", "cue_path.txt")
    if os.path.exists(mem):
        return open(mem, encoding="utf8").read().strip()
    return os.path.join(ROOT, "Snatcher (USA)", "Snatcher (USA).cue")


CUE = _find_cue()
BIOS_DEFAULT = os.path.join(os.path.dirname(ROOT), "Sega Mega CD BIOS", "Sega CD (U) - Model 2 v2.11x (2.00) (1993).bin")

SP_BASE = 0x6000
SP_INIT, SP_MAIN, SP_INT2 = 0x602E, 0x60A8, 0x60BE
FILELIB = 0x6910          # SP: file library entry (d0 = function)
CDBIOS = 0x5F22           # BIOS: CD-ROM service entry (jsr $5f22.w)
RET_SENTINEL = 0x7F000    # fake return address: reaching it ends a call
STACK_TOP = 0x7EE00
IP_BASE = 0xFF0600        # the BIOS loads the IP (system area $800..$67FF) at $FF0600: the IP's own jump tables are built on that base
IP_VINT = IP_BASE + 0xC8  # IP: vertical-interrupt handler

NAMES = []                # file index -> name (the SP's table at $62FA, 16 bytes each)


def load_names(sp):
    p = 0x62FA - SP_BASE
    while re.match(rb"[A-Z0-9_]+\.[A-Z]+\x00", sp[p:p + 16]):
        NAMES.append(sp[p:p + 16].split(b"\0")[0].decode())
        p += 16


EXCP_RTE = 256


def _rte(uc, intno, ud):
    """unicorn's M68K core hands `rte` to the host as exception 256: pop SR and PC (68000 frame: SR word, PC long)."""
    if intno != EXCP_RTE:
        return
    sp = uc.reg_read(UC_M68K_REG_A7)
    sr, pc = struct.unpack(">HI", bytes(uc.mem_read(sp, 6)))
    uc.reg_write(UC_M68K_REG_A7, sp + 6)
    uc.reg_write(UC_M68K_REG_SR, sr)
    uc.reg_write(UC_M68K_REG_PC, pc)


def shared(size):
    """Page-aligned host memory that several unicorn instances can map."""
    m = mmap.mmap(-1, size)
    return m, ctypes.addressof(ctypes.c_char.from_buffer(m))


class System:
    def __init__(self, bios=BIOS_DEFAULT, quiet=False):
        self.frame = 0
        self.quiet = quiet
        self.events = []                       # (frame, text)
        self.loads = []                        # (file index, name, dest, size)
        self.cmd_log = []
        self.trace_wram = False
        self.pad = 0                           # pressed buttons (PAD_BITS), set by the caller / --press
        self.io_latch = {}
        self.presses = []                      # (name, from_frame, to_frame)
        self.bios_seen = {}
        self.disc = Disc(CUE)
        self.cd_playing = False
        self.cd_paused = False
        self.cd_start = 0
        self.track_start = {}
        self.cd_track = 0
        self.cd_end = 0
        import json
        try:
            cat = json.load(open(os.path.join(ROOT, "extracted", "disc", "catalog.json")))
            self.track_seconds = {t["number"]: t.get("wav_seconds", 5.0) for t in cat["tracks"]}
            pos = 0
            for t in cat["tracks"]:
                pos += t["pregap_sectors"]
                self.track_start[t["number"]] = pos
                pos += t["sectors"] - t["pregap_sectors"]
        except Exception:
            self.track_seconds = {}
        self.cdc_lba = 0
        self.cdc_count = 0
        self.cdc_reads = 0
        self.pcm_ram = bytearray(0x10000)      # what the CDC DMA delivers to the PCM chip RAM (voice data)
        self.cdc_log = []
        self.prg_m, prg = shared(0x80000)      # sub PRG-RAM (the main CPU sees a 128 KB bank of it at $20000)
        self.wrd_m, wrd = shared(0x40000)      # Word RAM (2M mode): sub $80000-$BFFFF, main $200000-$23FFFF
        self.ga = bytearray(0x1000)            # gate array registers: sub $FF8000, main $A12000 (same layout, per-side write rules)
        ga = 0
        self.ram_m, ram = shared(0x10000)      # main work RAM
        self._ptrs = (prg, wrd, 0, ram)
        self.vdp = VDP(self._main_read_bus)
        self.unmapped = {"sub": {}, "main": {}}
        self._build_sub()
        self._build_main(bios)

    def ev(self, text):
        self.events.append((self.frame, text))
        if not self.quiet:
            print(f"[{self.frame:4d}] {text}")

    # =========================== sub CPU ====================================================
    def _build_sub(self):
        prg, wrd, ga, _ = self._ptrs
        uc = self.sub = Uc(UC_ARCH_M68K, UC_MODE_BIG_ENDIAN)
        uc.ctl_set_cpu_model(UC_CPU_M68K_M68000)      # the default model is a ColdFire (no DBcc, ...)
        uc.hook_add(UC_HOOK_INTR, _rte)
        uc.mem_map_ptr(0x000000, 0x80000, UC_PROT_ALL, prg)
        uc.mem_map_ptr(0x080000, 0x40000, UC_PROT_ALL, wrd)
        uc.mem_map(0x0C0000, 0x20000)                 # 1M-mode Word RAM window (unused in 2M mode)
        uc.mem_map(0xFE0000, 0x4000)                  # backup RAM
        uc.mem_map(0xFF0000, 0x4000)                  # PCM chip registers / wave RAM
        uc.mmio_map(0xFF8000, 0x1000, lambda u, o, sz, ud: self._ga_read(o, sz, u), None,
                    lambda u, o, sz, v, ud: self._ga_write("sub", u, o, sz, v), None)
        sysarea = open(SYSAREA, "rb").read()
        sp = sysarea[0x6800:0x8000]
        load_names(sp)
        uc.mem_write(SP_BASE, sp)
        self.ga[0x03] = 0x02                          # DMNA: Word RAM is with the sub CPU when the SP starts (2M mode)
        uc.hook_add(UC_HOOK_CODE, self._hook_filelib, begin=FILELIB, end=FILELIB)
        uc.hook_add(UC_HOOK_CODE, self._hook_cdbios, begin=CDBIOS, end=CDBIOS)
        uc.hook_add(UC_HOOK_CODE, self._hook_biosjump, begin=0x5F00, end=0x5F21)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, lambda *a: self._unmapped("sub", *a))

    def _cstr(self, uc, addr, n=16):
        return bytes(uc.mem_read(addr, n)).split(b"\0")[0].decode("latin-1")

    BIOS_NAMES = {0x02: "MSCSTOP", 0x03: "MSCPAUSEON", 0x04: "MSCPAUSEOFF", 0x05: "MSCSCANFF", 0x06: "MSCSCANFR", 0x07: "MSCSCANOFF",
                  0x10: "DRVINIT", 0x11: "MSCPLAY", 0x12: "MSCPLAY1", 0x13: "MSCPLAYR", 0x14: "MSCPLAYT", 0x15: "MSCSEEK", 0x16: "MSCSEEKT",
                  0x80: "CDBCHK", 0x81: "CDBSTAT", 0x82: "CDBTOCWRITE", 0x83: "CDBTOCREAD", 0x84: "CDBPAUSE",
                  0x85: "FDRSET", 0x86: "FDRCHG", 0x87: "CDCSTART", 0x88: "CDCSTARTP", 0x89: "CDCSTOP", 0x8A: "CDCSTAT", 0x8B: "CDCREAD",
                  0x8C: "CDCTRN", 0x8D: "CDCACK", 0x8E: "CDCSETMODE", 0x8F: "CDCSETMODE2", 0x90: "WONDERREQ", 0x91: "WONDERCHK",
                  0x00: "BIOSSTART", 0x20: "ROMREAD(start)", 0x21: "?"}
    CDSTAT = 0x7F400       # fake CDBSTAT block (BIOS returns a0 -> status words): all zero = drive ready

    def _hook_cdbios(self, uc, addr, size, ud):
        d0 = uc.reg_read(UC_M68K_REG_D0) & 0xFFFF
        a0 = uc.reg_read(UC_M68K_REG_A0)
        caller = self._peek_ret(uc)
        key = (d0, caller)
        self.bios_seen[key] = self.bios_seen.get(key, 0) + 1
        name = self.BIOS_NAMES.get(d0, "?")
        if d0 == 0x81:
            playing = self.cd_playing and self.frame < self.cd_end
            if self.cd_playing and not playing:
                self.cd_playing = False                  # track ended: drive idle
            if playing:
                el = max(0, self.frame - self.cd_start)   # frames of 1/60 s since the command
                n = el * 75 // 60                        # CD frames (75 per second)
                bcd = lambda v: ((v // 10) << 4) | (v % 10)  # noqa: E731
                rel = (bcd(n // 4500) << 24) | (bcd(n // 75 % 60) << 16) | (bcd(n % 75) << 8)
                a = n + self.track_start.get(self.cd_track, 0) + 150
                ab = (bcd(a // 4500) << 24) | (bcd(a // 75 % 60) << 16) | (bcd(a % 75) << 8)
                blk = struct.pack(">HHHHII", 0x0100, self.cd_track << 8 | 0x01, 0, 0, ab, rel)
            else:
                blk = struct.pack(">HHHHII", 0x0500 if self.cd_paused else 0x0000, 0, 0, 0, 0xFFFFFFFF, 0xFFFFFFFF)
            uc.mem_write(self.CDSTAT, blk)
            uc.reg_write(UC_M68K_REG_A0, self.CDSTAT)
        extra = ""
        if 0x10 <= d0 <= 0x15:                          # music commands: a0 -> argument words (track / start / end)
            extra = " args=" + " ".join(f"{struct.unpack('>H', bytes(uc.mem_read(a0 + 2 * i, 2)))[0]:04x}" for i in range(3))
        carry = False
        if d0 in (0x11, 0x12, 0x13, 0x14):              # MSCPLAY / PLAY1 / PLAYR / PLAYT: a0 -> track number word
            trk = struct.unpack(">H", bytes(uc.mem_read(a0, 2)))[0]
            self.cd_track, self.cd_playing, self.cd_paused, self.cd_start = trk, True, False, self.frame
            secs = self.track_seconds.get(trk, 5.0)
            self.cd_end = self.frame + (10 ** 9 if d0 == 0x13 else int(secs * 60) + 1)
            self.cdc_log.append((self.frame, "play", trk, d0))
            extra += f" -> track {trk} ({secs:.1f}s)"
        elif d0 in (0x02, 0x03, 0x04, 0x10, 0x84):      # stop / pause on / pause off / drive init / pause timer
            self.cd_paused = d0 == 0x03
            self.cd_playing = False
        if d0 == 0x20:                                  # start reading sectors: a0 -> (start LBA long, sector count long)
            self.cdc_lba, self.cdc_count = struct.unpack(">II", bytes(uc.mem_read(a0, 8)))
            self.cdc_log.append((self.frame, "start", self.cdc_lba, self.cdc_count))
            extra = f" lba={self.cdc_lba} count={self.cdc_count}"
        elif d0 == 0x8B:                                # CDCREAD: d0 = header of the next sector (BCD min, sec, frame, mode 1)
            n = self.cdc_lba + 150
            bcd = lambda v: ((v // 10) << 4) | (v % 10)  # noqa: E731
            uc.reg_write(UC_M68K_REG_D0, (bcd(n // 4500) << 24) | (bcd(n // 75 % 60) << 16) | (bcd(n % 75) << 8) | 1)
            self.ga[0x04] |= 0x80                       # end-of-data-transfer flag for the PCM DMA path
            self.cdc_reads += 1
        elif d0 == 0x8C:                                # CDCTRN: a0 = destination, a1 = header destination; sector copied, a0 advanced
            a1 = uc.reg_read(UC_M68K_REG_A1)
            data = self.disc.read_sector(self.cdc_lba)
            uc.mem_write(a0, data)
            n = self.cdc_lba + 150
            bcd = lambda v: ((v // 10) << 4) | (v % 10)  # noqa: E731
            uc.mem_write(a1, bytes([bcd(n // 4500), bcd(n // 75 % 60), bcd(n % 75), 1]))
            uc.reg_write(UC_M68K_REG_A0, a0 + 0x800)
        elif d0 == 0x8D:                                # CDCACK: next sector
            if self.ga[0x04] & 0x07 == 5:               # PCM DMA mode: the sector goes to PCM RAM at ($FF800A << 3)
                dst = (int.from_bytes(self.ga[0x0A:0x0C], "big") << 3) & 0xFFFF
                data = self.disc.read_sector(self.cdc_lba)
                for i in range(0x800):
                    self.pcm_ram[(dst + i) & 0xFFFF] = data[i]
            self.cdc_lba += 1
            self.ga[0x04] &= 0x7F
        if d0 not in (0x81, 0x84, 0x8A, 0x8B, 0x8C, 0x8D, 0x20) or self.bios_seen[key] == 1 or d0 in (0x11, 0x12, 0x13, 0x14):
            self.ev(f"sub CDBIOS {d0:#04x} {name} a0={a0:06x}{extra} caller={caller:06x}")
        self._return(uc, carry=carry)

    def _hook_biosjump(self, uc, addr, size, ud):
        """Other entries of the sub BIOS jump table ($5F10 = wait for vsync, $5F16 = backup RAM, ...): logged once, plain return."""
        if addr == 0x5F16:
            self._bram(uc, "sub")
            return
        key = ("biosjump", addr)
        if key not in self.bios_seen:
            self.ev(f"sub BIOS jump-table entry ${addr:04x} d2={uc.reg_read(_m.UC_M68K_REG_D2) & 0xFFFF:04x} caller={self._peek_ret(uc):06x} -> plain rts")
        self.bios_seen[key] = self.bios_seen.get(key, 0) + 1
        self._return(uc, carry=False)

    def _peek_ret(self, uc):
        return struct.unpack(">I", bytes(uc.mem_read(uc.reg_read(UC_M68K_REG_A7), 4)))[0]

    def _return(self, uc, carry=False):
        sp = uc.reg_read(UC_M68K_REG_A7)
        ret = struct.unpack(">I", bytes(uc.mem_read(sp, 4)))[0]
        uc.reg_write(UC_M68K_REG_A7, sp + 4)
        sr = uc.reg_read(UC_M68K_REG_SR) & ~0x1F
        uc.reg_write(UC_M68K_REG_SR, sr | (1 if carry else 0))
        uc.reg_write(UC_M68K_REG_PC, ret)

    def _hook_filelib(self, uc, addr, size, ud):
        """HLE of the SP file library: d0 = function, a0 = name, a1 = destination."""
        d0 = uc.reg_read(UC_M68K_REG_D0) & 0xFFFF
        a0, a1 = uc.reg_read(UC_M68K_REG_A0), uc.reg_read(UC_M68K_REG_A1)
        if d0 == 9:                                  # search file by name
            name = self._cstr(uc, a0)
            self._return(uc, carry=not os.path.exists(os.path.join(FILES, name)))
        elif d0 == 6:                                # read file into a1
            name = self._cstr(uc, a0)
            if getattr(self, "block_data_loads", False) and name.startswith("DATA_"):
                self._return(uc, carry=False)        # (tests that put an overlay in by hand: the running script must not replace it)
                return
            data = open(os.path.join(FILES, name), "rb").read()
            uc.mem_write(a1, data)
            idx = NAMES.index(name) if name in NAMES else -1
            self.loads.append((idx, name, a1, len(data)))
            self.ev(f"sub LOAD #{idx} {name} -> ${a1:06x} ({len(data)} bytes)")
            self._return(uc, carry=False)
        elif d0 == 2:                                # status: idle / transfer finished (d0 = $64)
            uc.reg_write(UC_M68K_REG_D0, 0x64)
            self._return(uc, carry=False)
        else:                                        # 0 init, 1 step, 3/4/5/7/8: not needed with a host-side reader
            self._return(uc, carry=False)

    def sub_call(self, addr, max_insns=100000):
        """Run a subroutine on the sub CPU (jsr semantics) until it returns or max_insns instructions."""
        uc = self.sub
        uc.reg_write(UC_M68K_REG_SR, 0x2000)
        sp = STACK_TOP - 4
        uc.mem_write(sp, struct.pack(">I", RET_SENTINEL))
        uc.reg_write(UC_M68K_REG_A7, sp)
        try:
            uc.emu_start(addr, RET_SENTINEL, count=max_insns)
        except UcError as e:
            self.ev(f"sub UC ERROR {e} at pc={uc.reg_read(UC_M68K_REG_PC):06x}")
            return False
        return uc.reg_read(UC_M68K_REG_PC) == RET_SENTINEL

    # =========================== main CPU ===================================================
    def _build_main(self, bios):
        prg, wrd, ga, ram = self._ptrs
        uc = self.main = Uc(UC_ARCH_M68K, UC_MODE_BIG_ENDIAN)
        uc.ctl_set_cpu_model(UC_CPU_M68K_M68000)
        uc.hook_add(UC_HOOK_INTR, _rte)
        uc.mem_map(0x000000, 0x20000)                 # BIOS ROM
        if os.path.exists(bios):
            uc.mem_write(0, open(bios, "rb").read()[:0x20000])
        uc.mem_map_ptr(0x020000, 0x20000, UC_PROT_ALL, prg)         # PRG-RAM bank 0 (bank switching: see notes)
        uc.mem_map_ptr(0x200000, 0x40000, UC_PROT_ALL, wrd)
        uc.mem_map(0xA00000, 0x2000)                  # Z80 RAM
        uc.mmio_map(0xA04000, 0x1000, self._ym_read, None, self._ym_write, None)
        uc.mmio_map(0xA10000, 0x1000, self._io_read, None, self._io_write, None)
        uc.mmio_map(0xA11000, 0x1000, self._z80_read, None, self._z80_write, None)
        uc.mmio_map(0xA12000, 0x1000, lambda u, o, sz, ud: self._ga_read(o, sz, u), None,
                    lambda u, o, sz, v, ud: self._ga_write("main", u, o, sz, v), None)
        uc.mmio_map(0xC00000, 0x1000, self._vdp_read, None, self._vdp_write, None)
        uc.mem_map_ptr(0xFF0000, 0x10000, UC_PROT_ALL, ram)
        uc.mem_map_ptr(0xFFFF0000, 0x10000, UC_PROT_ALL, ram)        # the IP uses sign-extended $FFFFxxxx addresses
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, lambda *a: self._unmapped("main", *a))
        self.bios_calls = {}
        uc.hook_add(UC_HOOK_CODE, self._main_bios_call, begin=0x000200, end=0x01FFFF)
        uc.hook_add(UC_HOOK_CODE, self._main_bram_call, begin=0xFFFFFDAE, end=0xFFFFFDAE)    # BIOS backup-RAM entry ($FDAE.w)
        uc.hook_add(UC_HOOK_CODE, self._main_bram_call, begin=0xFFFDAE, end=0xFFFDAE)
        self.ym_writes = 0
        self.z80_ram_writes = 0
        uc.hook_add(UC_HOOK_MEM_WRITE, self._z80ram_write, begin=0xA00000, end=0xA01FFF)
        uc.mem_write(IP_BASE, open(SYSAREA, "rb").read()[0x800:0x6800])
        self.main_started = False
        self.int2_pending = False
        self.yield_now = False
        self.lockstep = True
        self.skip_pc = {}
        self.spin = {}

    BRAM_NAMES = {0: "BRMINIT", 1: "BRMSTAT", 2: "BRMSERCH", 3: "BRMREAD", 4: "BRMWRITE", 5: "BRMDEL", 6: "BRMFORMAT", 7: "BRMDIR", 8: "BRMVERIFY"}

    def _main_bram_call(self, uc, addr, size, ud):
        self._bram(uc, "main")

    def _bram(self, uc, who):
        """BIOS backup-RAM service (main $FDAE / sub $5F16): a formatted, empty internal RAM (no files)."""
        d0 = uc.reg_read(UC_M68K_REG_D0) & 0xFFFF
        key = ("bram", who, d0)
        if key not in self.bios_seen:
            self.ev(f"{who} BRAM call d0={d0} {self.BRAM_NAMES.get(d0, '?')} (caller {self._peek_ret(uc):06x})")
        self.bios_seen[key] = self.bios_seen.get(key, 0) + 1
        carry = d0 in (2, 3, 5)                        # search / read / delete: no such file
        if d0 == 0:                                    # BRMINIT: d0 = size of the RAM, d1 = 0
            uc.reg_write(UC_M68K_REG_D0, 0x2000)
            uc.reg_write(UC_M68K_REG_D1, 0)
        elif d0 == 1:                                  # BRMSTAT: d0 = free blocks, d1 = number of files
            uc.reg_write(UC_M68K_REG_D0, 0x40)
            uc.reg_write(UC_M68K_REG_D1, 0)
        elif d0 == 7:                                  # BRMDIR: no entries
            uc.reg_write(UC_M68K_REG_D0, 0)
        self._return(uc, carry=carry)

    def _main_bios_call(self, uc, addr, size, ud):
        """The BIOS ROM is not run: entering it is logged and answered with a plain return (V-int: the IP's own exit path)."""
        if addr == 0x28C:                              # BIOS V-int service: the IP jumps here to restore registers and rte
            uc.reg_write(UC_M68K_REG_PC, IP_BASE + 0x2DE)
            return
        n = self.bios_calls.get(addr, 0)
        self.bios_calls[addr] = n + 1
        if n == 0:
            self.ev(f"main BIOS entry ${addr:06x} (caller {self._peek_ret(uc):06x}) -> plain rts")
        self._return(uc)

    # --- gate-array register file ($A12000 main / $FF8000 sub) -----------------------------------
    def _ga_read(self, off, size, uc=None):
        off &= 0xFFF
        if 0x0E <= off <= 0x2F and self.lockstep and self._should_yield(uc, off):
            uc.emu_stop()                              # a poll of the other CPU's flags / commands: let it run
        return int.from_bytes(self.ga[off:off + size], "big")

    def _should_yield(self, uc, off):
        """Lock-step: a CPU yields to the other at its first access to a comm register from a given instruction.
        unicorn re-executes the stopped instruction, so accesses from the same pc afterwards (the write half of a bset, the
        next turn of a polling loop) proceed without yielding; polling loops are bounded by the scheduler's slice length."""
        pc = uc.reg_read(UC_M68K_REG_PC)
        if self.skip_pc.get(id(uc)) == pc:
            n = self.spin.get(id(uc), 0) + 1           # the same instruction polling again: a wait loop, give the slice away
            self.spin[id(uc)] = 0 if n >= 16 else n
            if n >= 16:
                uc.emu_stop()
            return False
        self.skip_pc[id(uc)] = pc
        self.spin[id(uc)] = 0
        self.yield_now = True
        return True

    def _ga_write(self, who, uc, off, size, value):
        """Each CPU may write only its own bytes: $0E main flags / $0F sub flags, $10-$1F main commands, $20-$2F sub status."""
        off &= 0xFFF
        data = value.to_bytes(size, "big")
        pc = uc.reg_read(UC_M68K_REG_PC)
        again = self.skip_pc.get(id(uc)) == pc   # re-execution of an instruction we already yielded on (or a loop): not logged again
        if off == 0x03 or (off == 0x02 and size == 2):  # Word RAM hand-off (2M mode): main writes DMNA=1 -> sub owns, sub writes RET=1 -> main owns
            b3 = data[-1]
            if who == "main" and b3 & 0x02 and not (self.ga[3] & 0x02):
                self.ga[3] = (self.ga[3] & ~0x01) | 0x02
                self.ev("Word RAM -> sub") if self.trace_wram else None
            elif who == "sub" and b3 & 0x01 and not (self.ga[3] & 0x01):
                self.ga[3] = (self.ga[3] & ~0x02) | 0x01
                self.ev("Word RAM -> main") if self.trace_wram else None
            if off == 0x03:
                data = b""                              # fully handled above (other bits of $A12003 are not needed yet)
            else:
                data = data[:1]
        for k, b in enumerate(data):
            a = off + k
            if a == 0x0E:
                ok = who == "main"
            elif a == 0x0F:
                ok = who == "sub"
            elif 0x10 <= a <= 0x1F:
                ok = who == "main"
            elif 0x20 <= a <= 0x2F:
                ok = who == "sub"
            else:
                ok = True
            if ok:
                self.ga[a] = b
        if 0x0E <= off <= 0x2F:
            if not again:
                self.cmd_log.append((self.frame, who, off, value, size, pc))
            if self.lockstep and self._should_yield(uc, off):
                uc.emu_stop()
        if who == "main" and off == 0 and ((size == 2 and value & 0x8000) or (size == 1 and value & 0x80)):
            self.ga[0] &= 0x7F                         # IFL2: the main CPU raises the sub CPU's level-2 interrupt (self-clearing)
            if not again:
                self.int2_pending = True
                if self._should_yield(uc, off):
                    uc.emu_stop()

    def _z80ram_write(self, uc, access, addr, size, value, ud):
        self.z80_ram_writes += 1

    def _unmapped(self, who, uc, access, addr, size, value, ud):
        page = addr & ~0xFFF
        d = self.unmapped[who]
        if page not in d:
            self.ev(f"{who} unmapped access {addr:08x} size {size} pc={uc.reg_read(UC_M68K_REG_PC):06x} -> mapped as RAM")
            uc.mem_map(page, 0x1000)
        d[page] = d.get(page, 0) + 1
        return True

    def _main_read_bus(self, addr, n):
        try:
            return bytes(self.main.mem_read(addr & 0xFFFFFF, n))
        except UcError:
            self.ev(f"VDP DMA source ${addr:06x} (+{n} bytes) is not mapped: read as zeros")
            return bytes(n)

    # --- main-side peripherals -----------------------------------------------------------------
    def _vdp_read(self, uc, off, size, ud):
        off &= 0x1F
        if off < 4:
            return self.vdp.read_data()
        if off < 8:
            return self.vdp.read_ctrl()
        return self.vdp.read_hv()

    def _vdp_write(self, uc, off, size, value, ud):
        off &= 0x1F
        if off < 4:
            if size == 1:
                value |= value << 8
            self.vdp.write_data(value, 4 if size == 4 else 2)
        elif off < 8:
            if size == 4:
                self.vdp.write_ctrl(value >> 16)
                self.vdp.write_ctrl(value & 0xFFFF)
            else:
                self.vdp.write_ctrl(value & 0xFFFF)
        # $11: PSG, ignored

    def _ym_read(self, uc, off, size, ud):
        return 0                                       # never busy

    def _ym_write(self, uc, off, size, value, ud):
        self.ym_writes += 1

    PAD_BITS = {"UP": 0x01, "DOWN": 0x02, "LEFT": 0x04, "RIGHT": 0x08, "B": 0x10, "C": 0x20, "A": 0x40, "START": 0x80}

    def _io_read(self, uc, off, size, ud):
        if off == 1:
            return 0x81                                 # overseas, NTSC, version 1 (US machine)
        if off in (3, 5):                               # controller port 1 / 2 (3-button pad, active low, TH selects the half)
            latch = self.io_latch.get(off, 0x40)
            p = self.pad if off == 3 else 0
            if latch & 0x40:                            # TH = 1: C B R L D U
                v = 0x40 | ((~p & 0x3F) & 0x3F)
                v = (v & ~0x30) | ((0x30 if not (p & 0x20) else 0) & 0x20) | ((0x10 if not (p & 0x10) else 0))
                v = 0x40 | (0x20 if not p & 0x20 else 0) | (0x10 if not p & 0x10 else 0) | (0x08 if not p & 0x08 else 0)                     | (0x04 if not p & 0x04 else 0) | (0x02 if not p & 0x02 else 0) | (0x01 if not p & 0x01 else 0)
            else:                                       # TH = 0: Start A 0 0 D U
                v = (0x20 if not p & 0x80 else 0) | (0x10 if not p & 0x40 else 0) | (0x02 if not p & 0x02 else 0) | (0x01 if not p & 0x01 else 0)
            return v
        if off == 7:
            return 0xFF
        return 0

    def _io_write(self, uc, off, size, value, ud):
        if off in (3, 5):
            self.io_latch[off] = value & 0xFF

    def _z80_read(self, uc, off, size, ud):
        return 0                                        # bus request granted / reset released immediately

    def _z80_write(self, uc, off, size, value, ud):
        pass

    # --- scheduling ----------------------------------------------------------------------------
    def main_slice(self, n):
        uc = self.main
        self.spin[id(uc)] = 0
        if not self.main_started:
            self.main_started = True
            uc.reg_write(UC_M68K_REG_SR, 0x2700)
            sp = 0xFFFE00
            uc.mem_write(sp - 4, struct.pack(">I", 0x400))          # the BIOS's return address, popped by the IP's first instruction
            uc.reg_write(UC_M68K_REG_A7, sp - 4)
            uc.reg_write(UC_M68K_REG_D1, 0)
            pc = IP_BASE
        else:
            pc = uc.reg_read(UC_M68K_REG_PC)
        try:
            uc.emu_start(pc, 0, count=n)
        except UcError as e:
            self.ev(f"main UC ERROR {e} at pc={uc.reg_read(UC_M68K_REG_PC):06x} a7={uc.reg_read(UC_M68K_REG_A7):08x} a5={uc.reg_read(_m.UC_M68K_REG_A5):08x} sr={uc.reg_read(UC_M68K_REG_SR):04x}")
            return False
        return True

    def main_vint(self):
        uc = self.main
        if not self.main_started:
            return
        sr = uc.reg_read(UC_M68K_REG_SR)
        if (sr & 0x700) >= 0x600:
            return
        sp = uc.reg_read(UC_M68K_REG_A7) - 6
        uc.mem_write(sp, struct.pack(">HI", sr, uc.reg_read(UC_M68K_REG_PC)))
        uc.reg_write(UC_M68K_REG_A7, sp)
        uc.reg_write(UC_M68K_REG_SR, 0x2600)
        uc.reg_write(UC_M68K_REG_PC, IP_VINT)

    # --- sub CPU as a thread: init, then the BIOS-style main loop; INT2 preempts it ----------------
    INT_RET = 0x7F100

    def sub_start(self, addr):
        uc = self.sub
        uc.reg_write(UC_M68K_REG_SR, 0x2000)
        sp = STACK_TOP - 4
        uc.mem_write(sp, struct.pack(">I", RET_SENTINEL))
        uc.reg_write(UC_M68K_REG_A7, sp)
        uc.reg_write(UC_M68K_REG_PC, addr)

    def sub_step(self, n):
        uc = self.sub
        self.spin[id(uc)] = 0
        if self.int2_pending and self.sub_init_done and self.sub_saved is None:
            self.int2_pending = False
            regs = [uc.reg_read(r) for r in SUB_REGS]
            self.sub_saved = regs
            sp = regs[SUB_REGS.index(UC_M68K_REG_A7)] - 4
            uc.mem_write(sp, struct.pack(">I", self.INT_RET))
            uc.reg_write(UC_M68K_REG_A7, sp)
            uc.reg_write(UC_M68K_REG_SR, 0x2200)
            uc.reg_write(UC_M68K_REG_PC, SP_INT2)
        stop_at = self.INT_RET if self.sub_saved is not None else RET_SENTINEL
        try:
            uc.emu_start(uc.reg_read(UC_M68K_REG_PC), stop_at, count=n)
        except UcError as e:
            self.ev(f"sub UC ERROR {e} at pc={uc.reg_read(UC_M68K_REG_PC):06x}")
            self.sub_start(SP_MAIN)
            return
        pc = uc.reg_read(UC_M68K_REG_PC)
        if self.sub_saved is not None and pc == self.INT_RET:
            for r, v in zip(SUB_REGS, self.sub_saved):
                uc.reg_write(r, v)
            self.sub_saved = None
        elif self.sub_saved is None and pc == RET_SENTINEL:
            if not self.sub_init_done:
                self.sub_init_done = True
                self.ev("SP init finished")
            self.sub_start(SP_MAIN)                     # the BIOS calls the SP main routine again and again

    def run(self, frames, rounds=120, chunk=1500):
        self.sub_init_done = False
        self.sub_saved = None
        self.sub_start(SP_INIT)
        self.run_more(frames, rounds, chunk)

    def run_more(self, frames, rounds=120, chunk=1500):
        if not hasattr(self, "sub_init_done"):
            self.sub_init_done = False
            self.sub_saved = None
            self.sub_start(SP_INIT)
        for _ in range(frames):
            self.frame += 1
            self.pad = 0
            for name, f0, f1 in self.presses:
                if f0 <= self.frame <= f1:
                    self.pad |= self.PAD_BITS[name]
            self.main_vint()
            for _ in range(rounds):
                self.yield_now = False
                if not self.main_slice(chunk):
                    return
                self.sub_step(chunk)


def main():
    frames, dump = 60, None
    bios = BIOS_DEFAULT
    av = sys.argv
    for k, a in enumerate(av):
        if a == "--frames":
            frames = int(av[k + 1])
        if a == "--dump":
            dump = av[k + 1]
        if a == "--bios":
            bios = av[k + 1]
    sysm = System(bios=bios, quiet="--quiet" in av)
    shot_every = 0
    for k, a in enumerate(av):
        if a == "--press":                             # --press START:300:305
            n, f0, f1 = av[k + 1].split(":")
            sysm.presses.append((n.upper(), int(f0), int(f1)))
    for k, a in enumerate(av):
        if a == "--shots":                             # --shots N DIR : save a rendered frame every N frames
            shot_every, shot_dir = int(av[k + 1]), av[k + 2]
            os.makedirs(shot_dir, exist_ok=True)
    if shot_every:
        import vdpview
        done = 0
        while done < frames:
            sysm.run_more(min(shot_every, frames - done))
            done += shot_every
            img = vdpview.render(sysm.vdp.vram, sysm.vdp.cram, sysm.vdp.vsram, sysm.vdp.reg)
            img.save(os.path.join(shot_dir, f"f{sysm.frame:05d}.png"))
    else:
        sysm.run_more(frames)
    print("\nloads:", [(i, n, hex(a)) for i, n, a, s in sysm.loads])
    print("VDP data-port writes:", sysm.vdp.writes, "DMAs:", sysm.vdp.dma_count, "YM writes:", sysm.ym_writes, "Z80 RAM writes:", sysm.z80_ram_writes)
    print("main pc: %06x  sub pc: %06x" % (sysm.main.reg_read(UC_M68K_REG_PC), sysm.sub.reg_read(UC_M68K_REG_PC)))
    print("comm log (last 30):")
    for e in sysm.cmd_log[-30:]:
        print("  ", e[0], e[1], f"+{e[2]:02x}", f"{e[3]:x}", f"sz{e[4]}", f"pc={e[5]:06x}")
    if dump:
        os.makedirs(dump, exist_ok=True)
        open(os.path.join(dump, "vram.bin"), "wb").write(sysm.vdp.vram)
        open(os.path.join(dump, "cram.bin"), "wb").write(sysm.vdp.cram)
        open(os.path.join(dump, "vsram.bin"), "wb").write(sysm.vdp.vsram)
        open(os.path.join(dump, "regs.bin"), "wb").write(bytes(sysm.vdp.reg))
        open(os.path.join(dump, "prg.bin"), "wb").write(sysm.prg_m[:])
        open(os.path.join(dump, "wordram.bin"), "wb").write(sysm.wrd_m[:])
        open(os.path.join(dump, "mainram.bin"), "wb").write(sysm.ram_m[:])
        print("dumped to", dump)


if __name__ == "__main__":
    main()
