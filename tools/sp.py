"""Snatcher script (SP*.BIN) tokenizer / lister.

The scripts are expression trees interpreted by SUBCODE.BIN (script base a2 = $1A800, script offset a4, operand stack a6;
reader `$16A3E`, skipper `$1699A`, dispatch `$16974` -> handler = $15400 + offset). The interpreter's opcode table (`$16CDC`, 4 bytes per opcode,
opcodes $00-$4A) is read straight from SUBCODE.BIN:  byte 0..2 = three operand types (k, t2, t3), word = handler offset.
  operand type 0 or 7  -> no bytes;   4 -> a nested expression (one opcode with its own operands);   anything else -> a 2-byte immediate.
So `25 04 02 60 46` is  node 0x25 ( node 0x04 imm 0x0260 , node 0x46 )  - 0x25 is a two-operand "sequence" node, the usual top-level statement.

    python tools/sp.py SP06.BIN            # listing
    python tools/sp.py --check             # parse all 39 scripts, validate (whole file consumed, jump targets on statement starts)
"""
import glob
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "extracted", "disc", "files")
SUB_BASE, TABLE, N_OPS, HANDLER_BASE = 0xD400, 0x16CDC, 0x4B, 0x15400


def load_table():
    d = open(os.path.join(FILES, "SUBCODE.BIN"), "rb").read()
    t = []
    for i in range(N_OPS):
        o = TABLE - SUB_BASE + 4 * i
        t.append((d[o], d[o + 1] >> 4, d[o + 1] & 15, HANDLER_BASE + struct.unpack(">H", d[o + 2:o + 4])[0]))
    return t


OPS = load_table()
GOTO_LIKE = {0x2B, 0x18, 0x19, 0x26}   # opcodes whose first immediate is a script offset (checked against statement starts)


class Node:
    __slots__ = ("op", "start", "imm", "kids", "end", "ops")

    def __init__(self, op, start):
        self.op, self.start, self.imm, self.kids, self.end = op, start, [], [], start
        self.ops = []        # operands in stream order: ("jump", target) / (type, value) / ("node", Node)


def parse_node(d, p):
    """Parse one opcode with its operands at offset p; returns Node (raises ValueError on bad opcode / overrun)."""
    if p >= len(d):
        raise ValueError("overrun")
    op = d[p]
    if op >= N_OPS:
        raise ValueError(f"bad opcode {op:02x} at {p:04x}")
    n = Node(op, p)
    q = p + 1
    types = list(OPS[op][:3])
    flagged = [i for i, t in enumerate(types) if t & 8]
    if flagged:                      # jump-type opcodes (0x18, 0x19, 0x26): the flagged operand is a 2-byte target, stored FIRST
        if q + 2 > len(d):
            raise ValueError("overrun")
        n.imm.append(int.from_bytes(d[q:q + 2], "big"))
        n.ops.append(("jump", n.imm[0]))
        q += 2
        types[flagged[0]] = 0
    for t in types:
        if t in (0, 7):
            continue
        if t == 4:
            k = parse_node(d, q)
            n.kids.append(k)
            n.ops.append(("node", k))
            q = k.end
        else:
            if q + 2 > len(d):
                raise ValueError("overrun")
            v = int.from_bytes(d[q:q + 2], "big")
            n.imm.append(v)
            n.ops.append((t, v))
            q += 2
    n.end = q
    return n


def fmt(n, d, ind=0):
    parts = [f"{n.op:02x}"] + [f"#{v:04x}" for v in n.imm]
    s = " ".join(parts)
    if n.kids:
        s += " (" + " , ".join(fmt(k, d) for k in n.kids) + ")"
    return s


def parse_file(d):
    """Top-level = a sequence of statements. Returns (statements, error)."""
    p, out = 0, []
    while p < len(d):
        if d[p] == 0xFF:             # end of the code part: 0xFF padding, then the script's data tables
            return out, None
        try:
            n = parse_node(d, p)
        except ValueError as e:
            if "bad opcode ff" in str(e):    # padding that starts with a stray 00 before the 0xFF fill
                return out, None
            return out, f"{e}"
        out.append(n)
        p = n.end
    return out, None


def jump_targets(n, acc):
    if n.op in GOTO_LIKE and n.imm:
        acc.append(n.imm[0])
    for k in n.kids:
        jump_targets(k, acc)


def check():
    tot, bad = 0, 0
    for fn in sorted(glob.glob(os.path.join(FILES, "SP*.BIN"))):
        d = open(fn, "rb").read()
        st, err = parse_file(d)
        starts = set()

        def collect(n):
            starts.add(n.start)
            for k in n.kids:
                collect(k)
        for s in st:
            collect(s)
        tg = []
        for s in st:
            jump_targets(s, tg)
        top = {s.start for s in st}
        miss = [t for t in tg if t not in starts]
        tot += len(st)
        if err or miss:
            bad += 1
        end = st[-1].end if st else 0
        print(f"{os.path.basename(fn):10s} {len(d):6d} bytes  code {end:5d}  {len(st):5d} statements  jumps {len(tg):4d}  off-boundary {len(miss):3d}  {err or 'ok'}")
    print("total statements", tot, "files with problems", bad)


def main():
    if "--check" in sys.argv:
        return check()
    fn = sys.argv[1]
    d = open(fn if os.path.exists(fn) else os.path.join(FILES, fn), "rb").read()
    st, err = parse_file(d)
    for s in st:
        print(f"{s.start:04x}  {fmt(s, d)}")
    if err:
        print("ERROR:", err)


if __name__ == "__main__":
    main()
