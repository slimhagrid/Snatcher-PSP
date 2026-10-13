"""Readable listing of an SP*.BIN script: opcode names (tools/spops.py), variables decoded, scene / file names and dialogue text filled in.

    python tools/spdis.py SP06.BIN [FROM [TO]]       FROM / TO = code offsets (hex)
    python tools/spdis.py SP06.BIN --flat            one statement per line, nested sequences flattened

Variables print as R0 (the 16-bit register at $9C60) or V<byte>.<bit>/<width>; values as decimal / hex; `->@0123` is a script offset.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sp  # noqa: E402
import spops  # noqa: E402
import sptext  # noqa: E402

ROOT = os.path.dirname(HERE)
SYSAREA = os.path.join(ROOT, "extracted", "disc", "system_area.bin")


def file_names():
    """The SP's file table ($62FA, 16-byte records): index -> name"""
    sysd = open(SYSAREA, "rb").read()
    sp_code = sysd[0x6800:0x8000]
    names, p = [], 0x62FA - 0x6000
    while re.match(rb"[A-Z0-9_]+\.[A-Z]+\x00", sp_code[p:p + 16]):
        names.append(sp_code[p:p + 16].split(b"\0")[0].decode())
        p += 16
    return names


NAMES = file_names()


def var(v):
    """descriptor word -> text. byte offset = v >> 7, bit = (v >> 4) & 7 (MSB first), width = (v & 15) + 1"""
    byte, bit, width = v >> 7, (v >> 4) & 7, (v & 15) + 1
    if byte == 0 and bit == 0 and width == 16:
        return "R0"
    return f"V{byte:x}.{bit}/{width}" if width > 1 else f"V{byte:x}.{bit}"


class Lister:
    def __init__(self, name, d):
        self.name, self.d = name, d
        self.strs = sptext.text_area(d)
        self.by_off = dict(self.strs)
        self.idx = [r for _, r in self.strs]

    def string_at(self, off):
        r = self.by_off.get(off)
        return None if r is None else sptext.decode(r).replace("\n", " / ")

    def operand(self, kind, val):
        if kind == "jump":
            return f"->@{val:04x}"
        if kind == "node":
            return self.node(val)
        if kind == 1:
            return var(val)
        if kind == 3:
            return str(val) if val < 256 else f"{val:#x}"
        return f"{val:#x}"

    def node(self, n):
        op, nm = n.op, spops.OPS[n.op][0]
        if op in (0x43, 0x44):
            a = n.kids[0].imm if n.kids and n.kids[0].op == 0x20 else [0, n.imm[0]]
            t = self.string_at(a[1])
            return f'SAY[{a[0]}] "{t}"' if t is not None else f"SAY[{a[0]}] @{a[1]:#x}"
        if op == 0x04:
            i = n.imm[0]
            t = sptext.decode(self.idx[i]).replace("\n", " / ") if i < len(self.idx) else None
            return f'MSG {i}' + (f' ("{t}")' if t is not None else "")
        if op == 0x3D:
            v = n.imm[0]
            fi = v >> 8
            return f"SCENE {NAMES[fi] if fi < len(NAMES) else fi}[{v & 0xFF}]"
        if op in (0x2C, 0x0B) and n.kids and n.kids[0].op == 0x21:
            f, o = n.kids[0].imm
            sp_name = NAMES[f] if f < len(NAMES) else str(f)
            return f"{nm} {sp_name} @{o:04x}"
        if op == 0x2B:
            return f"GOTO @{n.imm[0]:04x}"
        if op == 0x0C:
            return f"CALL @{n.imm[0]:04x}"
        if op in (0x00, 0x42) and n.kids and n.kids[0].op in (0x23, 0x20):
            return f"{nm}({', '.join(hex(v) for v in n.kids[0].imm)})"
        if op in (0x1C, 0x1D, 0x13, 0x14, 0x0E, 0x12, 0x10, 0x11) and n.ops:
            pass
        args = ", ".join(self.operand(k, v) for k, v in n.ops)
        return f"{nm}({args})" if n.ops else nm


def flatten(n, out):
    """right-nested SEQ chains -> a statement list"""
    if n.op == 0x25 and len(n.kids) == 2:
        out.extend([n.kids[0]])
        flatten(n.kids[1], out)
    else:
        out.append(n)


def main():
    a = sys.argv[1:]
    fn = a[0]
    d = open(fn if os.path.exists(fn) else os.path.join(sp.FILES, fn), "rb").read()
    st, _ = sp.parse_file(d)
    lo = int(a[1], 16) if len(a) > 1 and not a[1].startswith("--") else 0
    hi = int(a[2], 16) if len(a) > 2 and not a[2].startswith("--") else 1 << 30
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ls = Lister(os.path.basename(fn), d)
    for s in st:
        if not lo <= s.start <= hi:
            continue
        if "--flat" in a:
            flat = []
            flatten(s.kids[0] if s.op == 0x30 and s.kids else s, flat)
            print(f"@{s.start:04x}:")
            for f in flat:
                print("    " + ls.node(f))
        else:
            print(f"@{s.start:04x}  {ls.node(s)}")


if __name__ == "__main__":
    main()
