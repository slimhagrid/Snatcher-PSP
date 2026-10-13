"""Snatcher object / animation VM (reference implementation of SUBCODE $F7F0 object update + $EDA0 sprite builder).

Objects are 0x50-byte slots at $7A00 (64 of them). A scene entry (see tools/dataconv.py, record type 2) spawns them; every frame each object
runs its animation script (4-byte entries) and moves by its velocity; the sprite builder then writes the sprite attribute table.

 object fields used here (offsets in the 68000 slot):
   +0 active  +4/+5 draw flags word (a0/a1 commands; byte 5: bit0 flip X, bit1 flip Y, bit2 add camera A, bit3 add camera B)
   +6 x (16.16)  +$A y (16.16)  +$E / +$12 velocity set by commands 86 / 87   +$16 palette override  +$18 tile / priority bits
   +$25 control (bit0 frozen, bit1 hidden / hold, bit2 waits for a CD time)  +$26 run-ahead  +$27 loop counter  +$28 script index
   +$2A frame timer  +$2E base (frame table)  +$32 script  +$36 current frame data  +$40 / +$44 velocity  +$48 parent  +$4A child  +$4C sibling

script entry (4 bytes): byte0 < $80 = frame index (base word table), byte1 0 -> duration = word at +2, else random between bytes 2..3;
byte0 >= $80 = command $80 + n, n = 0..$2F (SUBCODE jump table $F924).

    python tools/animvm.py DATA_H15.BIN 4 [frames]      # print the object state / sprites after N frames of entry 4
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dataconv  # noqa: E402
import snlz  # noqa: E402

SUB_BASE, DATA_BASE = 0xD400, 0x28000
NOOP_CMDS = set()                        # filled while running: commands that were skipped (for the coverage report)


class Mem:
    """The slice of the sub CPU's memory the object code reads: SUBCODE at $D400, the DATA overlay at $28000."""

    def __init__(self, df):
        self.sub = open(os.path.join(dataconv.FILES, "SUBCODE.BIN"), "rb").read()
        self.data = df.d

    def _seg(self, a):
        if DATA_BASE <= a < DATA_BASE + len(self.data):
            return self.data, a - DATA_BASE
        if SUB_BASE <= a < SUB_BASE + len(self.sub):
            return self.sub, a - SUB_BASE
        return None, 0

    def u8(self, a):
        b, o = self._seg(a)
        return b[o] if b is not None else 0

    def u16(self, a):
        b, o = self._seg(a)
        return struct.unpack(">H", b[o:o + 2])[0] if b is not None and o + 2 <= len(b) else 0

    def s16(self, a):
        v = self.u16(a)
        return v - 0x10000 if v & 0x8000 else v

    def u32(self, a):
        return (self.u16(a) << 16) | self.u16(a + 2)


class Obj:
    def __init__(self):
        self.clear()

    def clear(self):
        self.act = 0
        self.w2 = 0
        self.w4 = 0
        self.x = 0           # 16.16 signed
        self.y = 0
        self.e = 0           # velocity values set by commands 86 / 87 (16.16)
        self.r12 = 0
        self.p16 = 0
        self.p18 = 0
        self.f25 = 0
        self.f26 = 0
        self.f27 = 0
        self.i28 = 0xFFFF
        self.t2a = 0
        self.base = 0
        self.script = 0
        self.frame = 0
        self.v40 = 0
        self.v44 = 0
        self.parent = 0
        self.child = 0
        self.sib = 0
        self.f4f = 0
        self.f1c = 0


def s32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


class PalQueue:
    """The palette / fade queue of SUBCODE $E41A (add) and $E4B4 (per-frame consumer): 12 slots working on the 256-byte palette buffer at $B6100.

    slot = [id, delay counter, dest byte offset, count-1, address of the current pointer-list entry, payload address, step counter]
    ids: 1 load (one list entry per step), 2 / 4 fill black / white then fade to the target (id 9), 3 fade down, 5 fade up, 6 looping list,
         7 fade all colours to the first target colour, 8 fade each colour to its grey, 9 fade to the target palette, 10 clear.
    Fades take 8 steps; a step happens every delay+1 frames (delay = payload byte 1)."""

    def __init__(self, mem):
        self.mem = mem
        self.slots = [None] * 12
        self.buf = bytearray(256)
        self.flag = 0                    # $B6404: bit0 = first half changed (the main CPU copies it to CRAM)

    def clear(self):
        self.slots = [None] * 12

    def add(self, payload):
        """$E41A: returns False when every slot is busy"""
        m = self.mem
        for k in range(12):
            if self.slots[k] is None:
                cid = m.u8(payload)
                sl = {"id": cid, "delay": 0, "dest": m.u8(payload + 2), "cnt": m.u8(payload + 3), "ptr": payload + 4, "start": payload, "step": 0}
                if cid >= 0x80:          # exclusive: stop the looping animations first
                    for j in range(12):
                        if self.slots[j] and self.slots[j]["id"] == 6:
                            self.slots[j] = None
                    sl["id"] = cid & 0x7F
                self.slots[k] = sl
                return True
        return False

    # --- helpers ($E528, $E540, $E7FA) ---------------------------------------------------------------
    def gate(self, sl):
        """True = the step runs now (delay elapsed); False = still waiting"""
        if sl["delay"]:
            sl["delay"] -= 1
            return False
        sl["delay"] = self.mem.u8(sl["start"] + 1)
        self.flag |= 2 if sl["dest"] & 0x80 else 1
        return True

    def target(self, sl):
        return self.mem.u32(sl["ptr"]) & 0xFFFFFFFF

    def word(self, o):
        return (self.buf[o] << 8) | self.buf[o + 1] if o + 1 < 256 else 0

    def put(self, o, v):
        if o + 1 < 256:
            self.buf[o] = (v >> 8) & 0xFF
            self.buf[o + 1] = v & 0xFF

    def done(self, sl, k):
        sl["step"] += 1
        if sl["step"] >= 8:
            self.slots[k] = None

    @staticmethod
    def toward(cur, tgt):
        """$E7A8: move each colour component of `cur` one level (2 / $20 / $200) towards `tgt`"""
        out = 0
        for mask, step in ((0xF, 2), (0xF0, 0x20), (0xF00, 0x200)):
            c, t = cur & mask, tgt & mask
            if c > t:
                c -= step
            elif c < t:
                c += step
            out |= c
        return out

    # --- the consumer ----------------------------------------------------------------------------------
    def run(self):
        for k in range(12):
            sl = self.slots[k]
            if sl is not None:
                self.handler(sl, k)

    def handler(self, sl, k):
        cid, cnt, dest = sl["id"], sl["cnt"] + 1, sl["dest"]
        m = self.mem
        if cid in (2, 4):                # fill, then behave as id 9 in the same call
            fill = 0 if cid == 2 else 0x0EEE
            for i in range(cnt):
                self.put(dest + 2 * i, fill)
            sl["id"] = cid = 9
        if not self.gate(sl):
            return
        if cid in (1, 6):
            src = self.target(sl)
            for i in range(cnt):
                self.put(dest + 2 * i, m.u16(src + 2 * i))
            sl["ptr"] += 4
            if m.u16(sl["ptr"]) == 0xFFFF:
                if cid == 1:
                    self.slots[k] = None
                else:
                    sl["ptr"] = sl["start"] + 4            # restart at the first pointer ($E5BA: payload + 4)
        elif cid == 3:
            for i in range(cnt):
                w = self.word(dest + 2 * i)
                b = w >> 8
                if b:
                    b -= 2
                g = w & 0xF0
                if g:
                    g -= 0x20
                r = w & 0x0F
                if r:
                    r -= 2
                self.put(dest + 2 * i, (b << 8) | g | r)
            self.done(sl, k)
        elif cid == 5:
            for i in range(cnt):
                w = self.word(dest + 2 * i)
                b = w >> 8 & 0xF
                if b != 0xE:
                    b += 2
                g = w & 0xF0
                if g != 0xE0:
                    g += 0x20
                r = w & 0x0F
                if r != 0xE:
                    r += 2
                self.put(dest + 2 * i, (b << 8) | g | r)
            self.done(sl, k)
        elif cid == 10:
            for i in range(cnt):
                self.put(dest + 2 * i, 0)
            self.slots[k] = None
        elif cid in (7, 8, 9):
            src = self.target(sl)
            for i in range(cnt):
                if cid == 7:
                    t = m.u16(src)
                elif cid == 8:
                    w = m.u16(src + 2 * i)
                    g = ((w & 0xF) + ((w & 0xF0) >> 4) + ((w & 0xF00) >> 8)) // 3 & 0xFFFE
                    t = g | (g << 4) | (g << 8)
                else:
                    t = m.u16(src + 2 * i)
                self.put(dest + 2 * i, self.toward(self.word(dest + 2 * i), t))
            self.done(sl, k)


STD_COLOURS = (0x000, 0xEEE, 0x0EE, 0x86E, 0xEE0, 0xE42, 0x4E0, 0x000)


def scene_change_palette(buf, flags=(0, 0, 0)):
    """$F560 / $F5F6 on the 256-byte palette buffer. flags = ($7866, $788A, $788B): the scene change keeps colours 0-15 and clears the rest; $A3 ($7866) and $AE
    ($788A bit 1) clear colours 0-15 as well ($A3 then loads the standard text colours), $A4 ($788A bit 0) and a kept object ($9B, $788B) skip the clearing."""
    if not (flags[2] or flags[1] & 1):
        full = bool(flags[1] & 2 or flags[0])
        buf[0 if full else 0x20:0x80] = bytes(0x80 if full else 0x60)
        buf[0xA0:0x100] = bytes(0x60)
    if flags[0]:
        for i, c in enumerate(STD_COLOURS):
            buf[2 * i:2 * i + 2] = bytes((c >> 8, c & 255))


class Scene:
    def __init__(self, df, entry, seed=1, init_cram=None, gate=True, latency=0, snd_bits=3, base_wbuf=None, flags=(0, 0, 0), scroll=None):
        """init_cram: 128 bytes (CRAM before the scene starts) or None = all black; gate=False runs objects from frame 0 (the old behaviour);
        latency: frames the upload consumer waits before the first entry (0 normally; the original needs 2 right after a scene change that left
        DMA work in the queue); snd_bits: the sound driver status byte ($1511E) that command $A9 waits on (bit 1 = a sound is playing)"""
        self.snd_bits = snd_bits
        self.entry_no = entry
        self.cram_shown = self.cram_cur = bytes(128)
        self.applied_hist = []
        self.df = df
        self.mem = Mem(df)
        self.objs = [Obj() for _ in range(64)]
        self.rng_state = seed & 0xFFFFFFFF
        self.cam = {"Ax": 0, "Ay": 0, "Bx": 0, "By": 0}   # GA_26 / GA_28 / GA_2A / GA_2C: what camera-bound sprites add
        self.events = [[0, 0, 0] for _ in range(7)]        # event engine ($8E00, 7 slots): type byte, step, payload pointer
        self.wbuf = [bytearray(base_wbuf[0x2000 * i:0x2000 * (i + 1)]) if base_wbuf else bytearray(0x2000) for i in range(4)]    # Word RAM buffers $B8000 / $BA000 / $BC000 / $BE000 the events work in
        self.vram_patches = []                             # (frame, vram address, bytes): what the events DMA into VRAM
        self.cam_mode_a = self.cam_mode_b = 0                # $8F0A / $8F0B: scroll-effect modes of the main program (command $A8)
        self.cam_word = 0                                  # $8F00: low byte = running, high byte = replace once
        self.cam_jump = [0, 0, 0, 0]                       # $8F18 / $8F1C / $8F28 / $8F2C
        self.cam_vel = [0, 0, 0, 0]                        # $8F02 / $8F04 / $8F06 / $8F08
        self.cam_acc = [0, 0, 0, 0]                        # $8F30 / $8F34 / $8F38 / $8F3C
        self.hs = [0, 0]
        self.vs = [0, 0]
        if scroll is not None:                             # the GA scroll registers survive a scene change: (hs A, hs B, vs A, vs B) as the previous scene left them
            self.hs, self.vs = [scroll[0], scroll[1]], [scroll[2], scroll[3]]
            self.cam = {"Ax": scroll[0], "Ay": -scroll[2], "Bx": scroll[1], "By": -scroll[3]}
        self.frame_no = 0
        self.unimpl = {}
        self.unimpl_args = {}
        self.pal = PalQueue(self.mem)
        if init_cram is not None:
            self.pal.buf[:128] = init_cram
        # flags = ($7866, $788A, $788B) as the previous scene left them
        self.f7866, self.f788a, self.f788b = 0, 0, 0
        scene_change_palette(self.pal.buf, flags)
        self.f78ca = True                      # $78CA: set by the scene change, cleared by the first palette consumer pass; command $88 is ignored meanwhile
        self.uploads = []                      # [(vram dst, overlay offset of the LZ chunk, delay)]
        for r in df.entries[entry]:
            if r["type"] == 0 and "data" in r and r["data"] and r["data"][:2] != "ff":
                if 1 <= int(r["data"][:2], 16) <= 10:
                    self.pal.add(DATA_BASE + r["off"] + 2)
            elif r["type"] == 1:
                self.uploads += [(u["vram"], u["file_off"], u["delay"]) for u in r["uploads"]]
            elif r["type"] == 2:
                for o in r["objects"]:
                    self.spawn(o["slot"], o["b1"], o["x"], o["y"], o["base"], DATA_BASE + o["anim_off"])
            elif r["type"] in (3, 4):
                for p, c in r["links"]:
                    self.link(p, c)
        self.applied = []                      # uploads executed so far, in order (the renderer decodes them into VRAM)
        self.upl_i, self.upl_delay = 0, latency
        self.uploading = bool(self.uploads) and gate
        if not gate:
            self.applied = list(self.uploads)
            self.upl_i = len(self.uploads)

    # --- the event engine ($E81A add, $E846 per frame, handlers $E8F2-$EA88) -----------------------------------------
    # payload = type byte (bits 0-3 handler 1-5, bits 4-5 Word RAM buffer, bit 7 "buffer already loaded", bit 6 unused here), pad byte, then a list of 10 byte
    # entries { u32 source, u16 VRAM destination, u16 buffer offset, u16 length } ended by $FFFF.  Every step the handler fills the buffer and queues a DMA
    # of buffer[offset:offset + length] to the VRAM destination (the main CPU does it in its V-int).
    def start_event(self, a1):
        for ev in self.events:
            if ev[0] == 0:
                ev[0], ev[1], ev[2] = self.mem.u8(a1), 0, a1 + 2
                return True
        return not self.events[6][0] & 0x80              # E81A returns with the N flag of the last slot's type byte; the command retries when it is set

    def ev_decode(self, src, buf):
        off = (src & 0xFFFFFF) - DATA_BASE
        if 0 <= off + 2 < len(self.df.d):
            data, _end = snlz.decompress(self.df.d, off + 2)
            buf[:len(data)] = data[:len(buf)]

    def ev_queue(self, buf, off, dst, ln):
        self.vram_patches.append((self.frame_no, dst & 0xFFFF, bytes(buf[off:off + ln])))

    EV_MASKS = (0x02, 0xF0, 0x03, 0x0F, 0x01, 0xF0, 0x03, 0xF0, 0x00, 0xF0, 0x02, 0x0F, 0x00, 0x0F, 0x01, 0x0F)    # $EA78: byte offset in the row, nibble mask

    def ev_cell(self, step):
        """byte offset inside a tile and AND mask of the pixel the dissolve touches in step `step` ($EA1A-$EA4A)"""
        d1 = step & 7
        d0 = (((step >> 3) * 5) & 7)
        d0 = (d0 + d1) & 7
        return 4 * d1 + self.EV_MASKS[2 * d0], self.EV_MASKS[2 * d0 + 1]

    def event_step(self):
        m = self.mem
        for ev in self.events:
            t = ev[0]
            if not t:
                continue
            idx = (t & 0x30) >> 4
            buf = self.wbuf[idx]
            h = t & 15
            ptr = ev[2]
            src, dst, off, ln = m.u32(ptr), m.u16(ptr + 4), m.s16(ptr + 6), m.u16(ptr + 8)
            if h == 1:
                if not t & 0x80:
                    self.ev_decode(src, buf)
                self.ev_queue(buf, off, dst, ln)
                ev[2] += 10
                if m.u16(ev[2]) == 0xFFFF:
                    ev[0] = 0
            elif h == 2:
                raw = bytes(m.u8((src & 0xFFFFFF) + i) for i in range(ln))
                buf[off:off + ln] = raw
                self.ev_queue(buf, off, dst, ln)
                ev[2] += 10
                if m.u16(ev[2]) == 0xFFFF:
                    ev[0] = 0
            elif h == 3:
                # the first entry is 10 bytes (chunk + one transfer); every following transfer is 6 bytes { dst, offset, length } sharing the decoded chunk,
                # all queued in this one step (the pointer arithmetic of $E9BA-$E9D4: += 10, then -= 4)
                if not t & 0x80:
                    self.ev_decode(src, buf)
                cur = ptr
                while True:
                    self.ev_queue(buf, m.s16(cur + 6), m.u16(cur + 4), m.u16(cur + 8))
                    cur += 10
                    if m.u16(cur) == 0xFFFF:
                        ev[0] = 0
                        break
                    cur -= 4
                ev[2] = cur
            elif h == 4:
                if not t & 0x80:
                    self.ev_decode(src, buf)
                    ev[0] |= 0x80
                cell, mask = self.ev_cell(ev[1])
                base = off + cell
                for k in range(max(ln >> 5, 1)):
                    buf[base + 0x20 * k] &= mask
                self.ev_queue(buf, off, dst, ln)
                ev[1] += 1
                if ev[1] == 0x41:
                    ev[0] = 0
            elif h == 5:
                if ev[1] == 0:
                    buf[0:32] = bytes(32)
                cell, mask = self.ev_cell(ev[1])
                buf[cell] |= (mask ^ 0xFF) & 0x77
                self.ev_queue(buf, 0, 0, 0x20)
                ev[1] += 1
                if ev[1] == 0x41:
                    ev[0] = 0

    def upload_step(self):
        """$E34E: one upload entry per frame once the previous entry's delay has run out; the list end releases objects and palettes"""
        if not self.uploading:
            return
        if self.upl_delay:
            self.upl_delay -= 1
            return
        if self.upl_i < len(self.uploads):
            u = self.uploads[self.upl_i]
            self.applied.append(u)
            self.upl_delay = u[2]
            self.upl_i += 1
        else:
            self.uploading = False

    # --- spawning (F708) ---------------------------------------------------------------------------
    def spawn(self, slot, b1, x, y, base, script):
        o = self.objs[slot]
        if o.act & 0xFF00:
            return
        o.clear()
        o.act = 1
        o.f25 = b1
        o.x = s32((x & 0xFFFF) << 16)
        o.y = s32((y & 0xFFFF) << 16)
        o.base = base
        o.script = script
        o.i28 = 0xFFFF
        a = script
        d0 = self.mem.u8(a)
        while True:                      # the first frame is chosen by peeking at the script (A1 / A7 entries set the palette override)
            if d0 < 0x80:
                o.frame = base + self.mem.u16(base + 2 * d0)
                break
            if d0 in (0xA1, 0xA7):
                o.p16 = self.mem.u8(a + 1)
                d0 = self.mem.u8(a + 4)
                continue
            break

    def link(self, parent, child):
        c, p = self.objs[child], self.objs[parent]
        c.sib = p.child
        p.child = child
        c.parent = parent

    def children(self, o):
        out, k = [], o.child
        seen = 0
        while k and seen < 64:
            out.append(self.objs[k])
            k = self.objs[k].sib
            seen += 1
        return out

    def propagate(self, o, fn):
        for c in self.children(o):
            fn(c)
            self.propagate(c, fn)

    # --- one frame (F7F0 + F850) -------------------------------------------------------------------
    def step(self):
        if not self.uploading:
            self.objects_step()
            self.f78ca = False
            self.pal.run()
            self.event_step()
        self.cam_update()                               # $F446 falls through into $F470 every frame, uploads or not
        self.upload_step()
        self.cram_shown = self.cram_cur                # CRAM is one frame behind the buffer: the buffer is copied by the main CPU afterwards
        self.cram_cur = bytes(self.pal.buf[:128])
        self.applied_hist.append(len(self.applied))
        self.frame_no += 1

    def objects_step(self):
        budget = 1                       # $7868 = $78B2 (GA $18 ticks since the last update, 1 per frame): shared by all objects; $AC "run-ahead" objects only use what is left
        for o in self.objs:
            if o.act != 1:
                continue
            if o.f25 & 4:
                o.f25 &= ~4              # waits for a CD time: treated as already reached
            if o.f25 & 1:
                continue
            while True:
                self.tick(o)
                budget -= 1
                if o.act != 1 or budget <= 0 or not o.f26:
                    break
        for o in self.objs:
            if o.act != 1:
                continue
            a = o.script + 4 * (0 if o.i28 == 0xFFFF else o.i28)
            d0 = self.mem.u8(a)
            if d0 < 0x80:
                o.frame = o.base + self.mem.u16(o.base + 2 * d0)
            if not o.f25 & 1:
                o.x = s32(o.x + o.v40)
                o.y = s32(o.y + o.v44)

    def rand(self, n):
        """0 .. n-1 (same LCG as src/anim.c, so the viewer's frames can be compared with this reference)"""
        self.rng_state = (self.rng_state * 1103515245 + 12345) & 0x7FFFFFFF
        return ((self.rng_state >> 8) & 0xFFFF) * max(0, n) >> 16

    def entry(self, o):
        return o.script + 4 * (o.i28 & 0xFFFF)

    def tick(self, o):
        o.t2a = (o.t2a - 1) & 0xFFFF
        if o.t2a != 0 and not o.t2a & 0x8000:
            if self.mem.u8(self.entry(o)) != 0x97:
                o.f25 &= ~2
            return
        if not o.f4f:
            o.i28 = (o.i28 + 1) & 0xFFFF
        o.f25 &= ~2
        for _ in range(1000):
            a = self.entry(o)
            d0 = self.mem.u8(a)
            if d0 < 0x80:
                if self.mem.u8(a + 1) == 0:
                    o.t2a = self.mem.u16(a + 2)
                else:
                    lo, hi = self.mem.u8(a + 2), self.mem.u8(a + 3)
                    o.t2a = lo + self.rand(hi - lo)
                return
            res = self.command(o, a, d0)
            if res == "stop":
                return
            if res == "again":           # goto: re-fetch without advancing
                o.f25 &= ~2
                continue
            o.i28 = (o.i28 + 1) & 0xFFFF
            o.f25 &= ~2

    # --- commands ------------------------------------------------------------------------------------
    def command(self, o, a, c):
        m = self.mem
        b1, b2, b3 = m.u8(a + 1), m.u8(a + 2), m.u8(a + 3)
        w = m.u16(a + 2)
        n = c - 0x80
        if c == 0x80:                    # clear this object
            o.clear()
            return "stop"
        if c == 0x81:                    # goto entry b1
            o.i28 = b1
            return "again"
        if c in (0x82, 0x83):            # repeat: jump to entry b3 until the counter reaches the limit
            if c == 0x83 and o.f27 == 0:
                lo, hi = b1, b2
                o.f27 = 2 + self.rand(max(1, hi - lo))
            limit = b1 if c == 0x82 else b2
            if limit == o.f27:
                o.f27 = 0
                return None
            o.f27 = (o.f27 + 1) & 0xFF
            o.i28 = b3
            return "again"
        if c in (0x84, 0x85):            # set x / y; linked children move by the same amount
            cur = (o.x if c == 0x84 else o.y) >> 16
            target = m.s16(a + 2)
            delta = target - cur
            if c == 0x84:
                o.x = s32(o.x + (delta << 16))
            else:
                o.y = s32(o.y + (delta << 16))
            o.t2a = 0xFF00 | (o.t2a & 0xFF)
            self.propagate(o, (lambda ch: setattr(ch, "x", s32(ch.x + (delta << 16)))) if c == 0x84 else (lambda ch: setattr(ch, "y", s32(ch.y + (delta << 16)))))
            return None
        if c in (0x86, 0x87):            # velocity: 16.16 value (word, high fraction byte b1)
            val = s32((w << 16) | (b1 << 8))
            if c == 0x86:
                o.e = val
                self.set_vel(o, "v40", "e")
            else:
                o.r12 = val
                self.set_vel(o, "v44", "r12")
            return None
        if c == 0x88:                    # palette queue command stored in the script area
            if not self.f78ca:
                self.pal.add(o.script + m.s16(a + 2))         # signed offset from the script start
            return None
        if c == 0x89:                    # clear the palette queue
            self.pal.clear()
            return None
        if c == 0x8A:                    # start an event-engine event whose payload is at the script base + word
            if self.start_event((o.script + m.s16(a + 2)) & 0xFFFFFF):
                return None
            return "stop"
        if c == 0x8B:                    # nop
            return None
        if c in (0x8C, 0x8D, 0x8E, 0x8F):
            self.scroll(c, b1, m.s16(a + 2))
            return None
        if 0x90 <= c <= 0x93:            # freeze this object and its children
            o.f25 |= 1
            self.propagate(o, lambda ch: setattr(ch, "f25", ch.f25 | 1))
            return None
        if c in (0x94, 0x95, 0x96):      # target slot b1: 94 unfreeze, 95 clear, 96 freeze + hide
            t = self.objs[b1 & 0x3F]
            if c == 0x94:
                t.f25 &= 2
                self.propagate(t, lambda ch: setattr(ch, "f25", ch.f25 & 2))
            elif c == 0x95:
                t.clear()
            else:
                t.f25 = 3
            return None
        if c == 0x97:                    # wait n frames, object hidden
            o.f25 |= 2
            if b1 == 0:
                o.t2a = w
            else:
                o.t2a = b2 + self.rand(b3 - b2)
            return "stop"
        if c in (0x99, 0x9A):
            o.f25 |= 4
            return None
        if c in (0xA5, 0xA6):            # events with fixed payloads in SUBCODE ($FC84 / $FCA2): dissolve to colour 7 / dissolve back, through tile 0
            if self.start_event(0xFC84 if c == 0xA5 else 0xFCA2):
                return None
            return "stop"
        if c in (0xA0, 0xA1):            # draw flags
            o.w4 = w
            return None
        if c == 0xAC:
            o.f26 = 1
            return None
        if c == 0xA3:
            self.f7866 = 1
            return None
        if c == 0xA7:                    # palette override of the object's sprites
            o.p16 = b1
            return None
        if c == 0xA2:                    # wait until the upload list is done
            o.f4f = 0
            if self.uploading:
                o.f4f = 1
                return "stop"
            return None
        if c == 0xA8:                    # $F3F8: camera / scroll mode
            self.cam_command(b1)
            return None
        if c in (0x9D, 0x9E, 0x9F, 0xAA, 0xAB, 0xAD):    # sounds, no visible effect
            return None
        if c == 0xA4:
            self.f788a |= 1
            return None
        if c == 0xAE:
            self.f788a |= 2
            return None
        if c == 0xA9:                    # wait until the sound driver reports bit 1 (a sound has started)
            o.f4f = 0
            if not self.snd_bits & 2:
                o.f4f = 1
                return "stop"
            return None
        if c == 0xAF:
            o.f1c = b1
            return None
        self.unimpl[c] = self.unimpl.get(c, 0) + 1
        self.unimpl_args.setdefault(c, set()).add((b1, b2, b3))
        return None

    def set_vel(self, o, vname, ename):
        base = getattr(o, ename)
        if o.parent:
            base = s32(base + getattr(self.objs[o.parent], vname))
        setattr(o, vname, base)
        self.propagate(o, lambda ch: setattr(ch, vname, s32(getattr(ch, ename) + getattr(self.objs[ch.parent], vname))))

    # camera / scroll (SUBCODE $F3F8 mode, commands $8C-$8F, per-frame update $F470): the four 32 bit accumulators (16.16) become GA $26 / $28 / $2A / $2C, which the
    # main CPU turns into the plane scrolls (hscroll A / B = +x, vscroll A / B = -y) and adds to camera-bound sprites.
    #   8C / 8D (b1 = plane): absolute x / y position (the word is the high half of a jump value), the update replaces the accumulator by the jumps (axes without a
    #   jump this frame become 0) and drops back to the running mode;  8E / 8F: x / y speed (signed 8.8 pixels per frame) in the running mode, which adds
    #   the speeds to the accumulators every frame.  $F560 / scene change resets everything ($F3F8 with $FC).
    CAM_AXES = ("Ax", "Ay", "Bx", "By")

    def scroll(self, c, b1, val):
        side = 1 if b1 else 0
        axis = (0 if c in (0x8C, 0x8E) else 1) + 2 * side              # Ax Ay Bx By
        if c in (0x8C, 0x8D):
            self.cam_word = 0x101                                        # $F3F8 d0 = 1: running, one-shot "replace" flag
            self.cam_jump[axis] = (val & 0xFFFF) << 16
        else:
            self.cam_word = 2                                            # $F3F8 d0 = 2: running, accumulate
            self.cam_vel[axis] = val & 0xFFFF

    def cam_command(self, d):
        """$F3F8 (animation command $A8)"""
        if d in (0xFF, 0xFC):
            self.cam_word = 0
            self.cam_jump, self.cam_vel, self.cam_acc = [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]
            self.hs, self.vs = [0, 0], [0, 0]
            self.cam = {"Ax": 0, "Ay": 0, "Bx": 0, "By": 0}
        elif d == 0xFD or d < 7:
            self.cam_mode_b = d
            self.cam_word = 0x101 if d == 1 else 2 if d == 2 else 0
        else:
            self.cam_mode_a = d

    def cam_update(self):
        """$F470, once per frame after the objects ran"""
        if not self.cam_word:
            return
        d = list(self.cam_jump)
        self.cam_jump = [0, 0, 0, 0]
        if self.cam_word >> 8 == 1:
            self.cam_word &= 0xFF
        else:
            d = [(d[i] + self.cam_acc[i]) & 0xFFFFFFFF for i in range(4)]
        for i in range(4):
            v = self.cam_vel[i]
            v = v - 0x10000 if v & 0x8000 else v
            d[i] = (d[i] + (v << 8)) & 0xFFFFFFFF
        self.cam_acc = d
        pos = [(x >> 16) - 0x10000 if x & 0x80000000 else x >> 16 for x in d]
        for i, name in enumerate(self.CAM_AXES):
            self.cam[name] = pos[i]
        self.hs[0], self.hs[1] = pos[0], pos[2]
        self.vs[0], self.vs[1] = -pos[1], -pos[3]

    # --- sprite builder (EDA0) -----------------------------------------------------------------------
    def sprites(self):
        """[(y, size word, attr, x)] in SAT order (screen coordinates already include the +128 origin)."""
        out = []
        m = self.mem
        for o in self.objs:
            if o.act != 1 or not o.frame or o.f25 & 2:
                continue
            fp = o.frame
            n = m.u16(fp) + 1
            d3 = o.w4 & 0xFF
            xs = o.x + 0x800000
            ys = o.y + 0x800000
            if d3 & 4:
                xs += self.cam["Ax"] << 16
                ys += self.cam["Ay"] << 16
            if d3 & 8:
                xs += self.cam["Bx"] << 16
                ys += self.cam["By"] << 16
            q = o.p18 & 0xFC
            pal = ((q >> 3) | (q << 13)) & 0xFFFF                 # ror.w #3
            flip = (d3 & 3) << 11
            for k in range(n):
                p = fp + 2 + 8 * k
                yo, sz, at, xo = m.s16(p), m.u16(p + 2), m.u16(p + 4), m.s16(p + 6)
                if d3 & 2:
                    yo = -yo - (((sz >> 5) & 0x18) + 8)
                if d3 & 1:
                    xo = -xo - (((sz >> 7) & 0x18) + 8)
                at = ((at | pal) ^ flip) & 0xFFFF
                if o.p16 & 0x80:
                    at = (at & 0x9FFF) | ((o.p16 & 3) << 13)
                out.append(((yo + (ys >> 16)) & 0xFFFF, sz, at, (xo + (xs >> 16)) & 0xFFFF))
                if len(out) >= 64:
                    return out
        return out

    def sat(self):
        """The sprite attribute table bytes (8 per sprite, linked in order) as the game leaves them in the VDP."""
        sp = self.sprites()
        out = bytearray()
        for i, (y, sz, at, x) in enumerate(sp):
            link = i + 1 if i + 1 < len(sp) else 0
            out += struct.pack(">HHHH", y & 0x3FF, (sz & 0xFF00) | link, at, x & 0x1FF)
        return bytes(out)


def main():
    name, entry = sys.argv[1], int(sys.argv[2])
    frames = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    df = dataconv.DataFile(os.path.join(dataconv.FILES, name))
    sc = Scene(df, entry)
    for _ in range(frames):
        sc.step()
    print(f"{name} entry {entry} after {frames} frames: scroll hs {sc.hs} vs {sc.vs}  unimplemented {{{', '.join('%02x:%d' % kv for kv in sorted(sc.unimpl.items()))}}}")
    for i, o in enumerate(sc.objs):
        if o.act:
            print(f"  slot {i:2d} f25={o.f25:02x} x={o.x >> 16:5d} y={o.y >> 16:5d} idx={o.i28:04x} t2a={o.t2a:04x} frame={o.frame:06x} v=({o.v40 / 65536:.2f},{o.v44 / 65536:.2f})")
    sp = sc.sprites()
    print(len(sp), "sprites; first:", [(y - 128, hex(sz >> 8), hex(at), x - 128) for y, sz, at, x in sp[:6]])


if __name__ == "__main__":
    main()
