"""Mega Drive VDP state model (no rendering of its own beyond what tools/vdpview.py adds): VRAM / CRAM / VSRAM, registers, DMA.

Used by tools/scdsim.py to capture what the original program draws, so graphics formats can be recovered from VRAM
instead of by guessing. Bytes are exactly as the real chip would hold them.
"""


class VDP:
    def __init__(self, read_bus):
        self.read_bus = read_bus          # read_bus(addr, nbytes) -> bytes, the main CPU's address space (for DMA)
        self.vram = bytearray(0x10000)
        self.cram = bytearray(0x80)
        self.vsram = bytearray(0x50)
        self.reg = [0] * 24
        self.code = 0
        self.addr = 0
        self.pending = None               # first half of a two-word command
        self.fill_pending = False
        self.status_reads = 0
        self.vblank = False
        self.log = []
        self.dma_count = 0
        self.writes = 0                   # data-port writes (progress indicator)
        self.wram_delay = True

    # --- ports --------------------------------------------------------------------------------
    def write_ctrl(self, v):
        if self.pending is not None:
            first = self.pending
            self.pending = None
            self.addr = (first & 0x3FFF) | ((v & 3) << 14)
            self.code = ((first >> 14) & 3) | ((v >> 2) & 0x3C)
            if self.code & 0x20 and self.reg[1] & 0x10:
                self._dma()
            return
        if (v & 0xC000) == 0x8000:
            r = (v >> 8) & 0x1F
            if r < 24:
                self.reg[r] = v & 0xFF
            return
        self.pending = v

    def read_ctrl(self):
        self.status_reads += 1
        s = 0x3400 | 0x0200                 # fifo empty
        if self.vblank or (self.status_reads % 7) < 3:
            s |= 0x0008                     # vertical blank flag alternates so wait-loops proceed
        return s

    def read_hv(self):
        self.status_reads += 1
        return (self.status_reads * 3) & 0xFFFF

    def write_data(self, v, size=2):
        self.writes += 1
        if size == 4:
            self.write_data(v >> 16)
            self.write_data(v & 0xFFFF)
            return
        if self.fill_pending:
            self.fill_pending = False
            self._fill(v)
            return
        self._store(v)

    def read_data(self):
        c = self.code & 0xF
        if c == 0:
            v = (self.vram[self.addr & 0xFFFF] << 8) | self.vram[(self.addr + 1) & 0xFFFF]
        elif c == 8:
            a = self.addr & 0x7E
            v = (self.cram[a] << 8) | self.cram[a + 1]
        else:
            a = self.addr & 0x7E
            v = (self.vsram[a % 0x50] << 8) | self.vsram[(a + 1) % 0x50]
        self.addr = (self.addr + self.reg[15]) & 0xFFFF
        return v

    # --- storage ------------------------------------------------------------------------------
    def _store(self, v):
        c = self.code & 0xF
        if c == 1:                          # VRAM write: byte-swapped when the address is odd
            a = self.addr & 0xFFFF
            if a & 1:
                self.vram[a - 1] = v & 0xFF
                self.vram[a] = v >> 8
            else:
                self.vram[a] = v >> 8
                self.vram[a + 1] = v & 0xFF
        elif c == 3:                        # CRAM
            a = self.addr & 0x7E
            self.cram[a] = v >> 8
            self.cram[a + 1] = v & 0xFF
        elif c == 5:                        # VSRAM
            a = self.addr & 0x7E
            if a < 0x50:
                self.vsram[a] = v >> 8
                self.vsram[a + 1] = v & 0xFF
        self.addr = (self.addr + self.reg[15]) & 0xFFFF

    def _dma_len(self):
        n = self.reg[19] | (self.reg[20] << 8)
        return n or 0x10000

    def _dma(self):
        self.dma_count += 1
        mode = self.reg[23] >> 6
        n = self._dma_len()
        if mode in (0, 1):                  # 68k -> VDP
            src = ((self.reg[23] & 0x7F) << 17) | (self.reg[22] << 9) | (self.reg[21] << 1)
            self.log.append(f"DMA 68k->VDP code={self.code:02x} dst={self.addr:04x} src={src:06x} words={n}")
            if self.wram_delay and 0x200000 <= src < 0x240000:
                data = self.read_bus(src - 2, n * 2)       # Word RAM DMA arrives one word late on the real hardware
            else:
                data = self.read_bus(src, n * 2)
            for i in range(n):
                self._store((data[2 * i] << 8) | data[2 * i + 1])
        elif mode == 2:                     # VRAM fill: waits for the next data-port write
            self.fill_pending = True
            self.log.append(f"DMA fill dst={self.addr:04x} len={n}")
        else:                               # VRAM copy
            src = self.reg[21] | (self.reg[22] << 8)
            self.log.append(f"DMA copy {src:04x}->{self.addr:04x} len={n}")
            for i in range(n):
                self.vram[(self.addr + i) & 0xFFFF] = self.vram[(src + i) & 0xFFFF]

    def _fill(self, v):
        """VRAM fill: the data-port word is stored normally, then its high byte is written `length` times."""
        n = self._dma_len()
        inc = self.reg[15] or 1
        a = self.addr & 0xFFFF
        self._store(v)
        hi = v >> 8
        for _ in range(n):
            self.vram[a ^ 1] = hi
            a = (a + inc) & 0xFFFF
        self.addr = a

    # --- convenience --------------------------------------------------------------------------
    def palette(self):
        out = []
        for i in range(64):
            w = (self.cram[2 * i] << 8) | self.cram[2 * i + 1]
            out.append((((w >> 1) & 7) * 36, ((w >> 5) & 7) * 36, ((w >> 9) & 7) * 36))
        return out
