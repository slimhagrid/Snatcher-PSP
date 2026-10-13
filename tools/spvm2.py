"""Faithful model of the script interpreter in SUBCODE.BIN ($16974 dispatch, handlers $16E08-$17776, outer loop $16814-$16952).

Where tools/spvm.py (the first reference VM) works on parsed node trees and replaces the original's replay machinery by a list of canned choices, this
module reproduces the original code routine by routine, on the raw script bytes: the same node walking ($16A3E types, $1699A skip, $16BE2 / $16C32
element counting and picking), the same variable bit fields ($16B14 / $16B80), the same lists (options $9852, journal $9892, topic stack $9840,
history $98D8, call stack $98E0, file stack $98B2) and the same command guard ($16C90).  The player's menu choice is the only thing that comes from
outside.

    python tools/spvm2.py SP06.BIN            run SP06 from its first statement with the first menu entry picked every time
"""
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sp  # noqa: E402

FILES = sp.FILES
SUBCODE = None


def _tab():
    global SUBCODE
    if SUBCODE is None:
        SUBCODE = open(os.path.join(FILES, "SUBCODE.BIN"), "rb").read()
    return SUBCODE


def optable():
    """[(k, t2, t3, handler address)] for opcodes 0 ... 0x4A, read from the table at $16CDC"""
    d = _tab()
    out = []
    for op in range(0x4B):
        a = 0x16CDC - 0xD400 + 4 * op
        out.append((d[a], d[a + 1] >> 4, d[a + 1] & 15, 0x15400 + (d[a + 2] << 8 | d[a + 3])))
    return out


OPT = optable()
H_SEQ = 0x16E12
H_LABEL = 0x17018
LMASK = [0] + [(1 << w) - 1 for w in range(1, 17)]


class Lst:
    """the byte-count / word-array lists of $10700-$10846 (byte 0 = capacity, byte 1 = count)"""

    def __init__(self, cap):
        self.cap = cap
        self.a = []

    def __len__(self):
        return len(self.a)

    def append(self, v):                       # $10732 / $10806: fails (returns False) when full
        if len(self.a) >= self.cap:
            return False
        self.a.append(v & 0xFFFF)
        return True

    def roll(self, v):                         # $1071e: when full the oldest entry drops out
        if len(self.a) >= self.cap:
            del self.a[0]
        self.a.append(v & 0xFFFF)

    def pop(self):                             # $10778
        if self.a:
            self.a.pop()

    def get(self, i):                          # $107dc: None when out of range (d1 = 0, d7 untouched)
        return self.a[i] if 0 <= i < len(self.a) else None

    def last(self):                            # $107fe
        return self.a[-1] if self.a else None

    def from_end(self, n):                     # $107f4
        i = len(self.a) - n
        return self.get(i)

    def find(self, v):                         # $10788: index search (the CALLER / HIST helpers use the result flag only)
        return v in self.a

    def truncate(self, n):                     # $1082c
        if len(self.a) > n:
            del self.a[n:]
            return True
        return False

    def clear(self):                           # $10840
        self.a = []

    def pop_last(self):                        # $10816: returns the removed element (d7)
        if not self.a:
            return None
        return self.a.pop()


class Stop(Exception):
    """unmodelled situation"""


class Interp:
    def __init__(self, files, start_file=63, seed=1, sysmem=None):
        self.files = files                       # name -> bytes ("SP06.BIN")
        self.rng = random.Random(seed)
        self.mem = bytearray(0x400)              # variable table $9C60...
        self.sysmem = dict(sysmem or {})         # sub-CPU words peeked by SYS 5 (default 0)
        self.pokes = []
        self.q = []                              # command words queued at $9940 by the current statement
        self.opts, self.journal = Lst(31), Lst(15)
        self.topic, self.filestk = Lst(8), Lst(18)
        self.hist, self.calls = Lst(3), Lst(16)
        self.cur_scene = 0xFFFF                  # $980A
        self.cur_file = 0xFFFF                   # $980C
        self.pc = 0                              # $9800
        self.pending = 0xFFFF                    # $9802
        self.depth = 0                           # $9804
        self.f9805 = 0
        self.sub_state = None                    # $9808 written by SYS 9
        self.next_file = None
        self.tr = []
        self.load(start_file, queue=False)
        self.trace = []

    # ------------------------------------------------------------------ files
    def load(self, index, queue=True):
        self.d = self.files["SP%02d.BIN" % (index - 57)]
        if queue:
            self.q += [0x11, 0x1A800 >> 16, 0x1A800 & 0xFFFF, index]
        self.cur_file = index

    def b(self, a):
        return self.d[a] if 0 <= a < len(self.d) else 0

    def w(self, a):
        return (self.b(a) << 8) | self.b(a + 1)

    # ------------------------------------------------------------------ node walking
    def types(self, a):                          # $16A3E -> (k, t2, t3)
        k, t2, t3, _ = OPT[self.b(a) if self.b(a) <= 0x4A else 0]
        return k, t2, t3

    def hand(self, a):
        op = self.b(a)
        return OPT[op][3] if op <= 0x4A else None

    def jflag(self, a):                          # $16A64
        _, t2, t3 = self.types(a)
        return ((t2 | t3) & 8) != 0

    def skip(self, a):                           # $1699A: end of the node at a (follows jumps)
        while self.jflag(a):
            a = self.w(a + 1)
        k, t2, t3 = self.types(a)
        a += 1
        for t in (k, t2, t3):
            if t == 0 or t == 7:
                continue
            if t == 4:
                a = self.skip(a)
            else:
                a += 2
        return a

    def skiphdr(self, a):                        # $16A30
        if self.jflag(a):
            a += 2
        return a + 1

    def is_seq(self, a):                         # $16A6E
        return self.hand(a) == H_SEQ

    def label_first(self, a):                    # $16A8E -> (found, n)
        k, _, _ = self.types(a)
        if k != 4:
            return False, 0
        a = self.skiphdr(a)
        if self.hand(a) == H_LABEL:
            return True, self.w(a + 1)
        return False, 0

    def count(self, a):                          # $16BE2
        n = 1
        while True:
            if not self.is_seq(a):
                return n & 0xFF
            f, d7 = self.label_first(a)
            if f:
                n = (n + ((d7 - 1) & 0xFF)) & 0xFF
            _, t2, _ = self.types(a)
            if t2 == 7:
                return n & 0xFF
            if self.jflag(a):
                a = self.w(a + 1)
            else:
                a = self.skip(a + 1)
            n = (n + 1) & 0xFF

    def element(self, a, idx):                   # $16C32: start of element `idx` (1-based) of the chain at a
        r = idx & 0xFF
        while True:
            if not self.is_seq(a):
                return a
            f, d7 = self.label_first(a)
            if f:
                r = (r - ((d7 - 1) & 0xFF)) & 0xFF
            r = (r - 1) & 0xFF
            sr = r - 256 if r > 127 else r
            if sr <= 0:
                return self.skiphdr(a)
            if self.jflag(a):
                a = self.w(a + 1)
                continue
            k, _, _ = self.types(a)
            if k == 4:
                a = self.skip(a + 1)
            else:
                a += 3

    # ------------------------------------------------------------------ variables
    def getvar(self, desc):                      # $16B14: low word of the result
        byte = (desc >> 7) & 0x1FF
        v = (self.mem[byte] << 24) | (self.mem[byte + 1] << 16) | (self.mem[byte + 2] << 8)
        n = ((desc >> 4) & 7) + (desc & 15) + 1
        v = ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF
        return v & LMASK[(desc & 15) + 1]

    def setvar(self, desc, val):                 # $16B80
        w = (desc & 15) + 1
        m = LMASK[w]
        v = val & m
        n = ((desc >> 4) & 7) + w
        mm = (~m) & 0xFFFFFFFF
        mm = ((mm >> n) | (mm << (32 - n))) & 0xFFFFFFFF
        vv = ((v >> n) | (v << (32 - n))) & 0xFFFFFFFF
        byte = (desc >> 7) & 0x1FF
        cur = (self.mem[byte] << 24) | (self.mem[byte + 1] << 16) | (self.mem[byte + 2] << 8)
        cur = (cur & mm) | vv
        self.mem[byte] = (cur >> 24) & 0xFF
        self.mem[byte + 1] = (cur >> 16) & 0xFF
        self.mem[byte + 2] = (cur >> 8) & 0xFF

    # ------------------------------------------------------------------ the guard
    def guard(self):                             # $16C90: True = the command may act
        if len(self.opts):
            return False
        if self.pending != 0xFFFF:
            return False
        if self.f9805 == 0:
            return self.depth == len(self.journal)
        t = self.topic.last()
        if t is None:
            return True
        return not (t >= self.depth)

    def emit(self, *words):
        self.q += [x & 0xFFFF for x in words]

    # ------------------------------------------------------------------ evaluation
    def eval(self, t, a3):                       # $16ACA -> (d5, end of the operand)
        if t == 3 or t == 5:
            return self.w(a3), a3 + 2
        if t == 1:
            return self.getvar(self.w(a3)), a3 + 2
        d5 = self.exec(a3)                       # 4 and every other type: a nested node
        return d5 & 0xFFFF, self.skip(a3)

    def exec(self, a3):                          # $16974: dispatch, returns d5 (expression value)
        h = self.hand(a3)
        fn = HANDLERS.get(h)
        if fn is None:
            raise Stop("no handler %x at %04x" % (h or 0, a3))
        self.trace_n = getattr(self, "trace_n", 0) + 1
        if self.trace_n > 200000:
            raise Stop("runaway")
        self.tr.append((a3, self.b(a3)))
        r = fn(self, a3)
        return 0 if r is None else r

    # ------------------------------------------------------------------ handlers
    def h_block(self, a3):                       # $16E08
        return self.exec(a3 + 1)

    def h_seq(self, a3):                         # $16E12
        cnt = self.count(a3)
        for i in range(1, cnt + 1):
            a4 = self.element(a3, i)
            self.exec(a4)

    def h_if(self, a3):                          # $16E52
        k, _, _ = self.types(a3)
        d5, a4 = self.eval(k, a3 + 1)
        if d5:
            return self.exec(a4)

    def h_ifelse(self, a3):                      # $16E6E
        k, _, _ = self.types(a3)
        tgt = self.w(a3 + 1)
        d5, a4 = self.eval(k, a3 + 3)
        return self.exec(a4 if d5 else tgt)

    def h_switch(self, a3):                      # $16E96
        sel = self.getvar(self.w(a3 + 1)) & 0xFF
        a4 = a3 + 3
        while True:
            if self.is_seq(a4):
                f, d7 = self.label_first(a4)
                if not f:
                    return
                a4 = self.skiphdr(a4)
                if (d7 & 0xFF) == sel:
                    break
                a4 = self.skip(a4)
            else:
                d7 = self.w(a4 + 1)
                if (d7 & 0xFF) != sel:
                    return
                break
        return self.exec(a4 + 3)

    def h_nextof(self, a3):                      # $16EF0
        cnt = self.count(a3 + 3)
        desc = self.w(a3 + 1)
        cur = self.getvar(desc) & 0xFF
        a4 = self.element(a3 + 3, (cur + 1) & 0xFF)
        self.exec(a4)
        if not len(self.opts):
            nx = (cur + 1) & 0xFF
            if nx != cnt:
                self.setvar(desc, nx)

    def h_randomof(self, a3):                    # $16F4C
        desc = self.w(a3 + 1)
        cnt = self.count(a3 + 3)
        r = self.rng.randrange(1, cnt + 1) if cnt else 1          # $FD8C: random in [1, count]
        a4 = self.element(a3 + 3, r)
        self.exec(a4)
        self.setvar(desc, r)

    def h_choice(self, a3):                      # $16F94
        if self.pending != 0xFFFF:
            return
        n = self.w(a3 + 1)
        if self.depth == len(self.journal):
            self.opts.append(n)                  # frontier: this is one of the choices on offer
            return
        v = self.journal.get(self.depth)
        if v is None or v != n:
            return
        self.depth += 1
        self.exec(a3 + 3)
        if self.depth == len(self.journal) and not len(self.opts):
            self.f9805 = 0xFF
        self.depth -= 1

    def h_label(self, a3):                       # $17018
        _, t2, _ = self.types(a3)
        if t2 == 7:
            return
        return self.exec(a3 + 3)

    def h_ret(self, a3):
        return None

    def h_topic(self, a3):                       # $1702E
        if not self.guard():
            return
        d7 = self.topic.last()
        d7 = 0 if d7 is None else d7
        if d7 >= self.depth:
            return
        self.topic.append(self.depth)
        _, t2, _ = self.types(a3)
        if t2 == 4:
            return self.exec(a3 + 1)

    def h_topic_end(self, a3):                   # $17078
        if self.guard():
            self.topic.pop()

    def h_set1(self, a3):                        # $17090
        if self.guard():
            self.setvar(self.w(a3 + 1), 0xFFFF)

    def h_clr(self, a3):                         # $170AA
        if self.guard():
            self.setvar(self.w(a3 + 1), 0)

    def h_inc(self, a3):                         # $170C4
        if not self.guard():
            return
        desc = self.w(a3 + 1)
        mx = LMASK[(desc & 15) + 1]
        v = self.getvar(desc)
        if v != mx:
            self.setvar(desc, v + 1)

    def h_set(self, a3):                         # $17776
        if not self.guard():
            return
        _, t2, _ = self.types(a3)
        desc = self.w(a3 + 1)
        d5, _ = self.eval(t2, a3 + 3)
        self.setvar(desc, d5)

    def h_goto(self, a3):                        # $170FA (GOTO k=5, GOTO_FILE k=4)
        if not self.guard():
            return
        k, _, _ = self.types(a3)
        a4 = a3 + 1
        if k != 5:
            f = self.w(a4 + 1)
            a4 += 3
            if f != self.cur_file:
                self.q += [0x11, 1, 0xA800, f]
                self.cur_file = f
                self.next_file = f
        self.pending = self.w(a4)

    def h_callfile(self, a3):                    # $17150
        if not self.guard():
            return
        self.filestk.append(self.cur_file)
        k, _, _ = self.types(a3)
        a4 = a3 + 1
        if k != 5:
            f = self.w(a4 + 1)
            self.q += [0x11, 1, 0xA800, f]
            self.cur_file = f
            self.next_file = f
            a4 += 3
        d7 = self.calls.get(0)
        if d7 is None:
            d7 = self.pc
        self.filestk.append(d7)
        self.pending = self.w(a4)

    def h_retfile(self, a3):                     # $171D2
        d7 = self.filestk.pop_last()
        if d7 is not None:
            self.pending = d7
        d7 = self.filestk.pop_last()
        if d7 is not None and d7 != self.cur_file:
            self.q += [0x11, 1, 0xA800, d7]
            self.cur_file = d7
            self.next_file = d7

    def h_call(self, a3):                        # $1720C
        self.calls.append(self.pc)
        self.pc = self.w(a3 + 1)
        self.exec(self.pc)
        d7 = self.calls.pop_last()
        if d7 is not None:
            self.pc = d7

    def h_hist(self, a3):                        # $17248
        d7 = self.hist.from_end(self.w(a3 + 1) & 0xFF)
        return 0xFFFF if d7 is None else d7

    def h_caller(self, a3):                      # $17266
        k, _, _ = self.types(a3)
        if k == 5:
            return 1 if self.calls.find(self.w(a3 + 1)) else 0
        v = self.w(a3 + 1)
        if (v & 0xFF) == 0:
            return self.pc
        d7 = self.calls.from_end(v & 0xFF)
        return 0xFFFF if d7 is None else d7

    # --- command emitters (each starts with the guard)
    def h_say(self, a3):                         # $172C0
        if not self.guard():
            return
        k, _, _ = self.types(a3)
        a4 = a3 + 1
        self.q.append(0x08)
        if k == 4:
            self.q.append(self.w(a4 + 1))
            a4 += 3
        else:
            self.q.append(0)
        self.q.append(self.w(a4))

    def h_scene(self, a3):                       # $17300
        if not self.guard():
            return
        d7 = self.w(a3 + 1)
        if d7 == self.cur_scene:
            return
        if (d7 >> 8) == (self.cur_scene >> 8):
            self.q += [0x0F]
        else:
            self.q += [0x0F, 0x11, 2, 0x8000, d7 >> 8]
        self.q += [0x12, d7 & 0xFF]
        self.cur_scene = d7

    def h_obj(self, a3):                         # $17330
        if self.guard():
            self.q += [0x09, self.w(a3 + 4), self.w(a3 + 2)]

    def h_objwait(self, a3):                     # $17358
        if self.guard():
            self.q += [0x09, 3, self.w(a3 + 1)]

    def _cmd1(code):                             # emitters with one word operand
        def f(self, a3):
            if self.guard():
                self.q += [code, self.w(a3 + 1)]
        return f

    def _cmd0(code):                             # emitters without operand
        def f(self, a3):
            if self.guard():
                self.q += [code]
        return f

    h_sfx = _cmd1(0x1C)
    h_waitsfx = _cmd0(0x19)
    h_msg = _cmd1(0x0D)
    h_pcm = _cmd1(0x0C)
    h_waitkey = _cmd0(0x0A)
    h_music = _cmd1(0x07)
    h_waitmusic = _cmd0(0x13)
    h_cdda = _cmd1(0x0E)
    h_waitcd = _cmd0(0x0B)
    h_wait = _cmd1(0x10)
    del _cmd0, _cmd1

    def h_sys(self, a3):                         # $17460
        if not self.guard():
            return
        k, _, _ = self.types(a3)
        a4 = a3 + 1
        if k == 4:
            a4 += 1
        n = self.w(a4)
        W = self.w
        if n == 0:
            self.q += [0x04]
        elif n == 1:
            self.q += [0x1E, W(a3 + 4)]
            self.save_state()
        elif n == 2:
            self.q += [0x21]
        elif n == 3:
            self.q += [0x1F]
        elif n == 4:
            self.sys4 = W(a3 + 4)
            self.q += [0x18]
        elif n == 5:
            return self.sysmem.get(W(a3 + 4), 0)
        elif n == 6:
            self.pokes.append((W(a3 + 5), W(a3 + 7)))
            self.sysmem[W(a3 + 5)] = W(a3 + 7)
        elif n == 7:
            self.q += [0x1D, 0 if W(a3 + 4) == 0 else 1]
        elif n == 8:
            if W(a3 + 4) != 0:
                self.q += [0x15, W(a3 + 8), W(a3 + 10)]
            else:
                self.q += [0x09, 2, 1]
        elif n == 9:
            self.sub_state = (W(a3 + 4) + 2) & 0xFFFF
        elif n == 10:
            self.sysmem[0x79FE] = W(a3 + 4)
        elif n == 11:
            self.sound_call = W(a3 + 4)
        elif n == 12:                            # clear the progress variables $9C95 ... $9DBF
            self.mem[0x9C95 - 0x9C60] &= 0xF8
            for i in range(0x9C96 - 0x9C60, 0x9C96 - 0x9C60 + 0x12A):
                self.mem[i] = 0
        elif n == 13:
            self.q += [0x1B, W(a3 + 5), W(a3 + 8), W(a3 + 10)]
        else:
            raise Stop("SYS %d" % n)

    def save_state(self):
        self.saved = (self.cur_file, self.calls.get(0) if self.calls.get(0) is not None else self.pc, list(self.hist.a), self.cur_scene,
                      bytes(self.mem))

    # --- arithmetic, comparisons
    def _bin(self, a3, fn):
        k, t2, _ = self.types(a3)
        v1, a4 = self.eval(k, a3 + 1)
        v2, _ = self.eval(t2, a4)
        return fn(v1, v2) & 0xFFFF

    def h_add(self, a3):
        return self._bin(a3, lambda a, b: a + b)

    def h_and(self, a3):
        return self._bin(a3, lambda a, b: a & b)

    def h_or(self, a3):
        return self._bin(a3, lambda a, b: a | b)

    def h_not(self, a3):                         # $176AA
        k, _, _ = self.types(a3)
        v, _ = self.eval(k, a3 + 1)
        return 0xFFFF if v == 0 else 0

    def h_eq(self, a3):
        return self._bin(a3, lambda a, b: 0xFFFF if a == b else 0)

    def h_le(self, a3):
        return self._bin(a3, lambda a, b: 0xFFFF if a <= b else 0)

    def h_lt(self, a3):
        return self._bin(a3, lambda a, b: 0xFFFF if a < b else 0)

    def h_ge(self, a3):
        return self._bin(a3, lambda a, b: 0xFFFF if a >= b else 0)

    def h_gt(self, a3):
        return self._bin(a3, lambda a, b: 0xFFFF if a > b else 0)

    # ------------------------------------------------------------------ outer loop
    def run_statement(self):
        """$16870: run the statement at $9800 and return the command words it queued"""
        self.f9805 = 0
        self.q = []
        self.next_file = None
        self.tr = []
        self.exec(self.pc)
        out = self.q
        self.q = []
        return out

    def end_statement(self):
        """$16892 (after the commands have run): apply a pending jump; returns the options on offer (list of text offsets, [] = none)"""
        if self.next_file is not None:
            self.load_data(self.next_file)
            self.next_file = None
        if self.pending != 0xFFFF:
            self.hist.roll(self.pc)
            self.pc = self.pending
            self.pending = 0xFFFF
        return list(self.opts.a)

    def load_data(self, f):
        self.d = self.files["SP%02d.BIN" % (f - 57)]

    def select(self, index):
        """the player picked entry `index` of the options ($168CA): it joins the journal and the statement runs again"""
        self.journal.append(self.opts.a[index])
        self.opts.clear()

    def cancel(self):
        """the player pressed the cancel button ($168EC): drop the last choice unless it belongs to the topic stack"""
        d7 = self.topic.last()
        d7 = 0 if d7 is None else d7
        if d7 != len(self.journal):
            self.journal.pop()
        self.opts.clear()

    def settle(self):
        """no options after a statement ($16922): the journal falls back to the last topic's depth"""
        d0 = self.topic.last()
        self.journal.truncate(0 if d0 is None else d0)
        self.opts.clear()


HANDLERS = {
    0x16E08: Interp.h_block, 0x16E12: Interp.h_seq, 0x16E52: Interp.h_if, 0x16E6E: Interp.h_ifelse, 0x16E96: Interp.h_switch,
    0x16EF0: Interp.h_nextof, 0x16F4C: Interp.h_randomof, 0x16F94: Interp.h_choice, 0x17018: Interp.h_label, 0x1702C: Interp.h_ret,
    0x1702E: Interp.h_topic, 0x17078: Interp.h_topic_end, 0x17090: Interp.h_set1, 0x170AA: Interp.h_clr, 0x170C4: Interp.h_inc,
    0x170FA: Interp.h_goto, 0x17150: Interp.h_callfile, 0x171D2: Interp.h_retfile, 0x1720C: Interp.h_call, 0x17248: Interp.h_hist,
    0x17266: Interp.h_caller, 0x172C0: Interp.h_say, 0x17300: Interp.h_scene, 0x17330: Interp.h_obj, 0x17358: Interp.h_objwait,
    0x17378: Interp.h_sfx, 0x17394: Interp.h_waitsfx, 0x173A4: Interp.h_msg, 0x173C0: Interp.h_pcm, 0x173DC: Interp.h_waitkey,
    0x173EC: Interp.h_music, 0x17408: Interp.h_waitmusic, 0x17418: Interp.h_cdda, 0x17434: Interp.h_waitcd, 0x17444: Interp.h_wait,
    0x17460: Interp.h_sys, 0x1764A: Interp.h_add, 0x1766A: Interp.h_and, 0x1768A: Interp.h_or, 0x176AA: Interp.h_not, 0x176C2: Interp.h_eq,
    0x176E6: Interp.h_le, 0x1770A: Interp.h_lt, 0x1772E: Interp.h_ge, 0x17752: Interp.h_gt, 0x17776: Interp.h_set,
}

CMD_ARGS = {0x04: 0, 0x07: 1, 0x08: 2, 0x09: 2, 0x0A: 0, 0x0B: 0, 0x0C: 1, 0x0D: 1, 0x0E: 1, 0x0F: 0, 0x10: 1, 0x11: 3, 0x12: 1, 0x13: 0,
            0x15: 2, 0x18: 0, 0x19: 0, 0x1B: 3, 0x1C: 1, 0x1D: 1, 0x1E: 1, 0x1F: 0, 0x21: 0}


def split(words):
    """flat queue words -> [(command, args...)]"""
    out, i = [], 0
    while i < len(words):
        c = words[i]
        n = CMD_ARGS.get(c)
        if n is None:
            raise Stop("unknown command word %#x" % c)
        out.append(tuple(words[i:i + 1 + n]))
        i += 1 + n
    return out


def load_files():
    import glob
    return {os.path.basename(fn): open(fn, "rb").read() for fn in glob.glob(os.path.join(FILES, "SP*.BIN"))}


def main():
    name = sys.argv[1]
    files = load_files()
    vm = Interp(files, int(name[2:4]) + 57)
    for _ in range(int(sys.argv[2]) if len(sys.argv) > 2 else 40):
        at = vm.pc
        words = vm.run_statement()
        opts = vm.end_statement()
        print("@%04x j=%s: %s" % (at, [hex(x) for x in vm.journal.a], " ".join("(" + ",".join("%x" % w for w in c) + ")" for c in split(words))))
        if opts:
            print("   options:", [hex(o) for o in opts])
            vm.select(0)
        else:
            vm.settle()


if __name__ == "__main__":
    main()
