"""Reference script VM for SP*.BIN: executes the node trees (tools/sp.py, names in tools/spops.py) and returns the scene commands the original
interpreter queues at $9940 (the command ids of the dispatcher at $FFC4).

Command stream format (what the original appends, word by word):
    (0x0D, id) MSG      (0x0C, id) PCM        (0x07, id) MUSIC      (0x0E, track) CDDA     (0x1C, id) SFX
    (0x0F,) scene change, optionally (0x11, 0x28000, file) load the overlay, then (0x12, entry)      -- opcode SCENE
    (0x09, sub, slot) object control (sub 3 = wait)          (0x08, speaker, text offset) SAY
    (0x0A,) wait key   (0x10, n) wait n frames   (0x0B,) wait CD end   (0x13,) wait music   (0x19,) wait sfx
    (0x11, 0x1A800, file) load a script file (GOTO_FILE / CALL_FILE / RET_FILE)
    (0x00,) end of the commands of one top-level statement

The VM is *live mode*: choices (CHOICE) are taken from a list the caller provides, the replay / journal machinery is not modelled.
Verified against the original code: the first 17 commands of SP06 equal what the oracle's queue shows (tests/run_tests.py test_spvm).

    python tools/spvm.py SP06.BIN [max statements]
"""
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sp  # noqa: E402
import spops  # noqa: E402

VAR_BASE = 0x9C60


class Stop(Exception):
    """raised when the VM cannot continue without information it does not have (a menu choice, an unmodelled system call)"""


class VM:
    def __init__(self, files, start_file, overlay_id=0xFF, seed=1, choices=None):
        self.files = files                    # name -> bytes
        self.mem = bytearray(0x400)           # the variable table ($9C60...)
        self.rng = random.Random(seed)
        self.choices = list(choices or [])
        self.cur_scene = 0xFFFF               # $980A
        self.cur_file = start_file            # $980C (index in the file table)
        self.pending = None                   # $9802
        self.call_stack, self.file_stack = [], []
        self.queue = []
        self.trace = []
        self.load(start_file)
        self.pc = 0
        self.poke = {}

    # --- files ---------------------------------------------------------------------------------------
    def load(self, index):
        name = f"SP{index - 57:02d}.BIN"
        self.d = self.files[name]
        self.cache = {}
        self.cur_file = index

    def node_at(self, off):
        n = self.cache.get(off)
        if n is None:
            n = sp.parse_node(self.d, off)
            self.cache[off] = n
        return n

    # --- variables (bit fields) ------------------------------------------------------------------------
    def getvar(self, desc):
        byte, bit, width = desc >> 7, (desc >> 4) & 7, (desc & 15) + 1
        v = int.from_bytes(self.mem[byte:byte + 3].ljust(3, b"\0"), "big") << 8
        return (((v << (bit)) & 0xFFFFFFFF) >> (32 - width)) & ((1 << width) - 1) if False else self._field(byte, bit, width)

    def _field(self, byte, bit, width):
        win = int.from_bytes(bytes(self.mem[byte:byte + 3]).ljust(3, b"\0"), "big")      # 24 bits, MSB first
        return (win >> (24 - bit - width)) & ((1 << width) - 1) if bit + width <= 24 else 0

    def setvar(self, desc, val):
        byte, bit, width = desc >> 7, (desc >> 4) & 7, (desc & 15) + 1
        if bit + width > 24:
            return
        win = int.from_bytes(bytes(self.mem[byte:byte + 3]).ljust(3, b"\0"), "big")
        shift = 24 - bit - width
        mask = ((1 << width) - 1) << shift
        win = (win & ~mask) | ((val << shift) & mask)
        self.mem[byte:byte + 3] = win.to_bytes(3, "big")[:max(0, len(self.mem) - byte)]

    # --- execution -------------------------------------------------------------------------------------
    def enabled(self):
        return self.pending is None

    def emit(self, *words):
        if self.enabled():
            self.queue.append(tuple(words))

    def value(self, kind, v):
        """operand -> number (d5)"""
        if kind == "node":
            return self.run(v)
        if kind == 1:
            return self.getvar(v)
        return v

    def run(self, n):
        """execute node n; expression nodes return their value"""
        op = n.op
        o = n.ops
        V = self.value
        if op == 0x30:
            return self.run(n.kids[0])
        if op in (0x25, 0x27) or op in range(0x1E, 0x25):
            for k in n.kids:
                self.run(k)
            return 0
        if op == 0x26:
            for k in n.kids:
                self.run(k)
            if self.enabled():
                self.run(self.node_at(n.imm[0]))
            return 0
        if op in (0x18, 0x19):                 # IF_ELSE_GOTO target cond then
            tgt = n.imm[0]
            cond = V(*o[1])
            if cond & 0xFFFF:
                self.run(o[2][1]) if o[2][0] == "node" else None
            else:
                self.run(self.node_at(tgt))
            return 0
        if op in (0x1A, 0x1B):
            if V(*o[0]) & 0xFFFF:
                self.run(o[1][1])
            return 0
        if op == 0x2B:
            if self.enabled():
                self.pending = n.imm[0]
            return 0
        if op == 0x2D:
            return 0
        if op == 0x0C:
            if self.enabled():
                self.call_stack.append(self.pc)
                self.run(self.node_at(n.imm[0]))
                self.call_stack.pop()
            return 0
        if op in (0x2C, 0x0B):
            if self.enabled():
                file, off = n.kids[0].imm
                if op == 0x0B:
                    self.file_stack.append((self.cur_file, self.pc))
                if file != self.cur_file:
                    self.queue.append((0x11, 0x1A800, file))
                    self.load(file)
                self.pending = off
            return 0
        if op == 0x3A:
            if self.enabled() and self.file_stack:
                f, off = self.file_stack.pop()
                if f != self.cur_file:
                    self.queue.append((0x11, 0x1A800, f))
                    self.load(f)
                self.pending = off
            return 0
        # variables
        if op in (0x14,):
            if self.enabled():
                self.setvar(o[0][1], 0xFFFF)
            return 0
        if op == 0x13:
            if self.enabled():
                self.setvar(o[0][1], 0)
            return 0
        if op == 0x0E:
            if self.enabled():
                desc = o[0][1]
                mx = (1 << ((desc & 15) + 1)) - 1
                cur = self.getvar(desc)
                if cur != mx:
                    self.setvar(desc, cur + 1)
            return 0
        if op in (0x1C, 0x1D):
            if self.enabled():
                self.setvar(o[0][1], V(*o[1]) & 0xFFFF)
            return 0
        # expressions
        if op in (0x01, 0x02, 0x03):
            return (V(*o[0]) + V(*o[1])) & 0xFFFF
        if op in (0x06, 0x07, 0x08, 0x09):
            return V(*o[0]) & V(*o[1])
        if op in (0x31, 0x32, 0x33):
            return V(*o[0]) | V(*o[1])
        if op in (0x2E, 0x2F):
            return 0xFFFF if not V(*o[0]) else 0
        if op in (0x10, 0x11, 0x12):
            return 0xFFFF if V(*o[0]) == V(*o[1]) else 0
        if op == 0x16:
            return 0xFFFF if V(*o[0]) > V(*o[1]) else 0
        if op == 0x17:
            return 0xFFFF if V(*o[0]) >= V(*o[1]) else 0
        if op in (0x28, 0x29):
            return 0xFFFF if V(*o[0]) < V(*o[1]) else 0
        if op == 0x2A:
            return 0xFFFF if V(*o[0]) <= V(*o[1]) else 0
        if op in (0x34, 0x35):
            if len(o) > 1:
                self.run(o[1][1])
            return 0
        if op == 0x3F:                         # NEXT_OF var items
            desc = o[0][1]
            items = self.items(o[1][1])
            i = self.getvar(desc)
            if self.enabled() and items:
                self.run(items[min(i, len(items) - 1)])
                if i + 1 < len(items):
                    self.setvar(desc, i + 1)
            return 0
        if op == 0x3E:                         # RANDOM_OF var items
            desc = o[0][1]
            items = self.items(o[1][1])
            if self.enabled() and items:
                i = self.rng.randrange(len(items))
                self.setvar(desc, i)
                self.run(items[i])
            return 0
        if op == 0x38:                         # CHOICE n body: live mode takes the answers the caller scripted
            if self.choices and self.choices[0] == n.imm[0]:
                self.choices.pop(0)
                self.run(o[1][1])
                return 0
            raise Stop(f"CHOICE {n.imm[0]:#x} at the live frontier (needs the player's selection)")
        # command emitters
        if op == 0x04:
            self.emit(0x0D, n.imm[0])
        elif op == 0x05:
            self.emit(0x0C, n.imm[0])
        elif op == 0x0A:
            self.emit(0x07, n.imm[0])
        elif op == 0x0D:
            self.emit(0x0E, n.imm[0])
        elif op == 0x0F:
            self.emit(0x1C, n.imm[0])
        elif op == 0x3D:
            w = n.imm[0]
            if self.enabled() and w != self.cur_scene:
                self.queue.append((0x0F,))
                if (w >> 8) != (self.cur_scene >> 8) & 0xFF:
                    self.queue.append((0x11, 0x28000, w >> 8))
                self.queue.append((0x12, w & 0xFF))
                self.cur_scene = w
        elif op == 0x00:
            self.emit(0x09, n.kids[0].imm[1], n.kids[0].imm[0])
        elif op == 0x45:
            self.emit(0x09, 3, n.imm[0])
        elif op == 0x43:
            self.emit(0x08, n.kids[0].imm[0], n.kids[0].imm[1])
        elif op == 0x44:
            self.emit(0x08, 0, n.imm[0])
        elif op == 0x46:
            self.emit(0x0A)
        elif op == 0x47:
            self.emit(0x13)
        elif op == 0x48:
            self.emit(0x0B)
        elif op == 0x49:
            self.emit(0x19)
        elif op == 0x4A:
            self.emit(0x10, n.imm[0])
        elif op in (0x41, 0x42):
            self.syscall(n)
        else:
            raise Stop(f"{spops.name(op)} ({op:#04x}) is not modelled")
        return 0

    def items(self, node):
        """the items of a NEXT_OF / RANDOM_OF: a right-nested SEQ chain"""
        out = []
        while node.op == 0x25 and len(node.kids) == 2:
            out.append(node.kids[0])
            node = node.kids[1]
        out.append(node)
        return out

    def syscall(self, n):
        if n.op == 0x42 and n.kids and n.kids[0].op == 0x23 and n.kids[0].imm[0] == 5:    # PEEK: no hardware here, reads as 0
            return
        if n.op == 0x42 and n.kids and n.kids[0].op == 0x24 and n.kids[0].imm[0] == 6:    # POKE addr value
            return
        raise Stop("SYS call not modelled")

    def step(self):
        """run the top-level statement at self.pc; returns the commands it queued"""
        self.queue = []
        self.pending = None
        n = self.node_at(self.pc)
        self.run(n)
        self.queue.append((0x00,))
        out = self.queue
        if self.pending is not None:
            self.pc = self.pending
        else:
            raise Stop(f"statement at {self.pc:#06x} ended without a jump")
        return out


def load_files():
    return {os.path.basename(fn): open(fn, "rb").read() for fn in __import__("glob").glob(os.path.join(sp.FILES, "SP*.BIN"))}


def main():
    name = sys.argv[1]
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 12
    files = load_files()
    idx = int(name[2:4]) + 57
    vm = VM(files, idx)
    try:
        for _ in range(limit):
            at = vm.pc
            out = vm.step()
            print(f"@{at:04x}: " + " ".join("(" + ",".join(f"{w:x}" for w in c) + ")" for c in out))
    except Stop as e:
        print("stopped:", e)


if __name__ == "__main__":
    main()
