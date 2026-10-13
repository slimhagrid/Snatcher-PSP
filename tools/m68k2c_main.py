"""(variant of tools/m68k2c.py for the MAIN CPU program, IP at $FF0600; writes src/fx_gen.c)
Static translator: a region of the sub CPU's 68000 code -> C (a `switch (pc)` machine: one case per instruction, registers in a struct, memory through
R8/R16/R32 / W8/W16/W32 macros the including file defines). Used for the shooting / gun module (SUBCODE $11E00-$13400) so that the original logic runs
unchanged on the PSP and can be compared with the oracle call by call.

    python tools/m68k2c.py OUT.c  [--base D400] [--file extracted/disc/files/SUBCODE.BIN]

The translated subset is what that module uses (move, arithmetic, logic, shifts, bit ops, branches, jsr / bsr / jmp / rts, dbra, scc, mul / div, lea / pea,
swap / ext / exg); an instruction outside it makes the generator stop with its address. Calls into the rest of the sub program are left as cases that jump
to `HLE(addr)` (the including file implements them). Computed jumps work because every instruction start of the region is a case label.
"""
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

REGION = (0xFF0AD4, 0xFF3D7E)        # the main program's scroll / raster code: V-int uploads ($FF0AD4), H-int handlers ($FF0C4A-$FF1280), scroll engine ($FF332C), uploader ($FF3CAA)
RNG_RANGE = (0, 0)
SEEDS = [0xFF0AD4, 0xFF332C, 0xFF3CAA]


class Insn:
    def __init__(self, addr):
        self.addr, self.size, self.op = addr, 2, "?"
        self.sz = None            # 'b' 'w' 'l' or None
        self.src = self.dst = None
        self.cond = None
        self.target = None
        self.data = None
        self.text = ""


def s16(v):
    return v - 0x10000 if v & 0x8000 else v


def s8(v):
    return v - 0x100 if v & 0x80 else v


class Dec:
    def __init__(self, mem, base):
        self.m, self.base = mem, base

    def w(self, a):
        o = a - self.base
        return (self.m[o] << 8) | self.m[o + 1]

    def ea(self, mode, reg, sz, pc, ins):
        """decode an effective address at the current extension position; returns operand dict, advances ins.size"""
        a = ins.addr + ins.size
        if mode == 0:
            return {"k": "dn", "r": reg}
        if mode == 1:
            return {"k": "an", "r": reg}
        if mode == 2:
            return {"k": "ind", "r": reg}
        if mode == 3:
            return {"k": "post", "r": reg}
        if mode == 4:
            return {"k": "pre", "r": reg}
        if mode == 5:
            d = s16(self.w(a)); ins.size += 2
            return {"k": "disp", "r": reg, "d": d}
        if mode == 6:
            e = self.w(a); ins.size += 2
            return {"k": "idx", "r": reg, "d": s8(e & 0xFF), "x": (e >> 12) & 7, "xa": bool(e & 0x8000), "xl": bool(e & 0x800)}
        if mode == 7:
            if reg == 0:
                v = self.w(a); ins.size += 2
                return {"k": "abs", "a": (v | 0xFFFF0000) & 0xFFFFFFFF if v & 0x8000 else v}
            if reg == 1:
                v = (self.w(a) << 16) | self.w(a + 2); ins.size += 4
                return {"k": "abs", "a": v}
            if reg == 2:
                d = s16(self.w(a)); ins.size += 2
                return {"k": "abs", "a": (a + d) & 0xFFFFFFFF}                     # pc-relative: fixed address (relative to the extension word)
            if reg == 3:
                e = self.w(a); ins.size += 2
                return {"k": "pci", "base": a + s8(e & 0xFF), "x": (e >> 12) & 7, "xa": bool(e & 0x8000), "xl": bool(e & 0x800)}
            if reg == 4:
                if sz == "l":
                    v = (self.w(a) << 16) | self.w(a + 2); ins.size += 4
                elif sz == "w":
                    v = self.w(a); ins.size += 2
                else:
                    v = self.w(a) & 0xFF; ins.size += 2
                return {"k": "imm", "v": v}
        raise ValueError("bad EA %d %d at %x" % (mode, reg, ins.addr))

    def decode(self, addr):
        ins = Insn(addr)
        op = self.w(addr)
        ins.size = 2
        hi = op >> 12
        sz_map = {0: "b", 1: "w", 2: "l"}

        def ea(mode, reg, sz):
            return self.ea(mode, reg, sz, addr, ins)

        if hi == 0:
            if op & 0x0100:                                          # dynamic bit ops / movep
                if (op >> 3) & 7 == 1:
                    raise ValueError("movep")
                t = (op >> 6) & 3
                ins.op = ("btst", "bchg", "bclr", "bset")[t]
                ins.src = {"k": "dn", "r": (op >> 9) & 7}
                ins.dst = ea((op >> 3) & 7, op & 7, "b")
                ins.sz = "l" if ins.dst["k"] == "dn" else "b"
            elif op & 0x0F00 == 0x0800:                              # static bit ops
                t = (op >> 6) & 3
                ins.op = ("btst", "bchg", "bclr", "bset")[t]
                bit = self.w(addr + 2) & 0xFF
                ins.size += 2
                ins.src = {"k": "imm", "v": bit}
                ins.dst = ea((op >> 3) & 7, op & 7, "b")
                ins.sz = "l" if ins.dst["k"] == "dn" else "b"
            else:
                kind = (op >> 9) & 7
                names = {0: "ori", 1: "andi", 2: "subi", 3: "addi", 5: "eori", 6: "cmpi"}
                if kind not in names:
                    raise ValueError("imm op")
                s = (op >> 6) & 3
                if s == 3:
                    raise ValueError("imm size")
                ins.op, ins.sz = names[kind], sz_map[s]
                if (op & 0x3F) == 0x3C:                              # to CCR / SR
                    v = self.w(addr + 2) & 0xFF
                    ins.size += 2
                    ins.op = ins.op + ("_ccr" if s == 0 else "_sr")
                    ins.src = {"k": "imm", "v": v}
                else:
                    ins.src = ea(7, 4, ins.sz)
                    ins.dst = ea((op >> 3) & 7, op & 7, ins.sz)
        elif hi in (1, 2, 3):
            ins.sz = {1: "b", 3: "w", 2: "l"}[hi]
            ins.src = ea((op >> 3) & 7, op & 7, ins.sz)
            dm, dr = (op >> 6) & 7, (op >> 9) & 7
            ins.dst = ea(dm, dr, ins.sz)
            ins.op = "movea" if dm == 1 else "move"
        elif hi == 4:
            if op == 0x4E75:
                ins.op = "rts"
            elif op == 0x4E71:
                ins.op = "nop"
            elif op == 0x4E73:
                ins.op = "rte"
            elif op & 0xFFC0 == 0x40C0:                                # move from SR
                ins.op = "move_from_sr"; ins.sz = "w"; ins.dst = ea((op >> 3) & 7, op & 7, "w")
            elif op & 0xFFC0 == 0x46C0:                                # move to SR
                ins.op = "move_to_sr"; ins.sz = "w"; ins.src = ea((op >> 3) & 7, op & 7, "w")
            elif op & 0xFB80 == 0x4880 and (op >> 3) & 7 != 0:         # movem
                ins.sz = "l" if op & 0x40 else "w"
                mask = self.w(addr + 2); ins.size += 2
                ins.data = mask
                if op & 0x0400:
                    ins.op = "movem_load"; ins.src = ea((op >> 3) & 7, op & 7, ins.sz)
                else:
                    ins.op = "movem_store"; ins.dst = ea((op >> 3) & 7, op & 7, ins.sz)
            elif op & 0xFFC0 == 0x4EC0:
                ins.op = "jmp"; ins.dst = ea((op >> 3) & 7, op & 7, "l")
            elif op & 0xFFC0 == 0x4E80:
                ins.op = "jsr"; ins.dst = ea((op >> 3) & 7, op & 7, "l")
            elif op & 0xF1C0 == 0x41C0:
                ins.op = "lea"; ins.sz = "l"; ins.src = ea((op >> 3) & 7, op & 7, "l"); ins.dst = {"k": "an", "r": (op >> 9) & 7}
            elif op & 0xFFC0 == 0x4840:
                if (op >> 3) & 7 == 0:
                    ins.op = "swap"; ins.dst = {"k": "dn", "r": op & 7}
                else:
                    ins.op = "pea"; ins.src = ea((op >> 3) & 7, op & 7, "l")
            elif op & 0xFFB8 == 0x4880:
                ins.op = "ext"; ins.sz = "w" if op & 0x40 == 0 else "l"; ins.dst = {"k": "dn", "r": op & 7}
            elif op & 0xFF00 in (0x4200, 0x4400, 0x4600, 0x4A00, 0x4000):
                names = {0x4200: "clr", 0x4400: "neg", 0x4600: "not", 0x4A00: "tst", 0x4000: "negx"}
                s = (op >> 6) & 3
                if s == 3:
                    raise ValueError("scc/move from sr")
                ins.op, ins.sz = names[op & 0xFF00], sz_map[s]
                ins.dst = ea((op >> 3) & 7, op & 7, ins.sz)
            else:
                raise ValueError("group4 %04x" % op)
        elif hi == 5:
            if (op >> 6) & 3 == 3:
                cc = (op >> 8) & 15
                if (op >> 3) & 7 == 1:
                    ins.op = "dbcc"; ins.cond = cc
                    ins.dst = {"k": "dn", "r": op & 7}
                    d = s16(self.w(addr + 2)); ins.size += 2
                    ins.target = addr + 2 + d
                else:
                    ins.op = "scc"; ins.cond = cc; ins.sz = "b"
                    ins.dst = ea((op >> 3) & 7, op & 7, "b")
            else:
                q = (op >> 9) & 7 or 8
                ins.op = "subq" if op & 0x0100 else "addq"
                ins.sz = sz_map[(op >> 6) & 3]
                ins.src = {"k": "imm", "v": q}
                ins.dst = ea((op >> 3) & 7, op & 7, ins.sz)
        elif hi == 6:
            cc = (op >> 8) & 15
            d = op & 0xFF
            if d == 0:
                d = s16(self.w(addr + 2)); ins.size += 2
            elif d == 0xFF:
                raise ValueError("long branch")
            else:
                d = s8(d)
            ins.target = addr + 2 + d
            ins.cond = cc
            ins.op = "bra" if cc == 0 else "bsr" if cc == 1 else "bcc"
        elif hi == 7:
            ins.op = "moveq"; ins.sz = "l"
            ins.src = {"k": "imm", "v": s8(op & 0xFF) & 0xFFFFFFFF}
            ins.dst = {"k": "dn", "r": (op >> 9) & 7}
        elif hi in (8, 9, 0xB, 0xC, 0xD):
            r = (op >> 9) & 7
            mode, reg = (op >> 3) & 7, op & 7
            opm = (op >> 6) & 7
            if hi == 8 and opm in (3, 7):
                ins.op = "divu" if opm == 3 else "divs"; ins.sz = "w"
                ins.src = ea(mode, reg, "w"); ins.dst = {"k": "dn", "r": r}
            elif hi == 0xC and opm in (3, 7):
                ins.op = "mulu" if opm == 3 else "muls"; ins.sz = "w"
                ins.src = ea(mode, reg, "w"); ins.dst = {"k": "dn", "r": r}
            elif hi in (9, 0xD) and opm in (3, 7):
                ins.op = "suba" if hi == 9 else "adda"; ins.sz = "w" if opm == 3 else "l"
                ins.src = ea(mode, reg, ins.sz); ins.dst = {"k": "an", "r": r}
            elif hi == 0xB and opm in (3, 7):
                ins.op = "cmpa"; ins.sz = "w" if opm == 3 else "l"
                ins.src = ea(mode, reg, ins.sz); ins.dst = {"k": "an", "r": r}
            elif hi == 0xC and opm in (4, 5, 6) and mode in (0, 1):
                ins.op = "exg"; ins.src = {"k": "dn" if opm != 6 else "dn", "r": r}
                ins.dst = {"k": "dn" if opm == 4 else "an", "r": reg}
                if opm == 5:
                    ins.src = {"k": "an", "r": r}
                if opm == 6:
                    ins.src = {"k": "dn", "r": r}
            elif hi in (9, 0xD) and opm in (4, 5, 6) and mode in (0, 1):
                raise ValueError("addx/subx")
            else:
                names = {8: "or", 9: "sub", 0xB: "cmp", 0xC: "and", 0xD: "add"}
                if hi == 0xB and opm >= 4:
                    ins.op = "eor"
                else:
                    ins.op = names[hi]
                ins.sz = sz_map[opm & 3]
                if opm & 4 or ins.op == "eor":                       # Dn is the source, EA the destination
                    ins.src = {"k": "dn", "r": r}
                    ins.dst = ea(mode, reg, ins.sz)
                else:
                    ins.src = ea(mode, reg, ins.sz)
                    ins.dst = {"k": "dn", "r": r}
        elif hi == 0xE:
            names = ["as", "ls", "rox", "ro"]
            if (op >> 6) & 3 == 3:                                   # memory shift by 1
                ins.op = names[(op >> 9) & 3] + ("l" if op & 0x100 else "r")
                ins.sz = "w"
                ins.src = {"k": "imm", "v": 1}
                ins.dst = ea((op >> 3) & 7, op & 7, "w")
            else:
                ins.op = names[(op >> 3) & 3] + ("l" if op & 0x100 else "r")
                ins.sz = sz_map[(op >> 6) & 3]
                cnt = (op >> 9) & 7
                if op & 0x20:
                    ins.src = {"k": "dn", "r": cnt}
                else:
                    ins.src = {"k": "imm", "v": cnt or 8}
                ins.dst = {"k": "dn", "r": op & 7}
        else:
            raise ValueError("opcode %04x" % op)
        return ins


# ------------------------------------------------------------------------------------------------------------------
MASK = {"b": 0xFF, "w": 0xFFFF, "l": 0xFFFFFFFF}
SIGN = {"b": 0x80, "w": 0x8000, "l": 0x80000000}
BITS = {"b": 8, "w": 16, "l": 32}
CC = ["T", "F", "(!C&&!Z)", "(C||Z)", "!C", "C", "!Z", "Z", "!V", "V", "!N", "N", "(N==V)", "(N!=V)", "(!Z&&N==V)", "(Z||N!=V)"]


def reg_expr(op, sz):
    r = op["r"]
    if op["k"] == "dn":
        return "(D[%d]&0x%X)" % (r, MASK[sz]) if sz != "l" else "D[%d]" % r
    return "A[%d]" % r


def ea_addr(op, sz, pre):
    """C expression for the address of a memory operand; `pre` collects statements for side effects (post / pre increments) executed in order"""
    k = op["k"]
    inc = {"b": 1, "w": 2, "l": 4}[sz]
    if k == "ind":
        return "A[%d]" % op["r"]
    if k == "post":
        pre.append(("post", op["r"], inc))
        return "A[%d]" % op["r"]
    if k == "pre":
        pre.append(("pre", op["r"], inc))
        return "A[%d]" % op["r"]
    if k == "disp":
        return "(A[%d]+(%d))" % (op["r"], op["d"])
    if k == "idx":
        x = ("A" if op["xa"] else "D") + "[%d]" % op["x"]
        xv = "((int32_t)%s)" % x if op["xl"] else "((int16_t)%s)" % x
        return "(A[%d]+(%d)+%s)" % (op["r"], op["d"], xv)
    if k == "abs":
        return "0x%XU" % op["a"]
    if k == "pci":
        x = ("A" if op["xa"] else "D") + "[%d]" % op["x"]
        xv = "((int32_t)%s)" % x if op["xl"] else "((int16_t)%s)" % x
        return "(0x%XU+%s)" % (op["base"] & 0xFFFFFFFF, xv)
    raise ValueError("ea " + k)


class Emit:
    def __init__(self):
        self.o = []

    def __call__(self, s):
        self.o.append(s)


def gen_read(op, sz, e, tmp="t", ean="ea_"):
    """emit code that reads operand into C variable `tmp` (uint32_t, zero extended)"""
    k = op["k"]
    if k == "dn":
        e("uint32_t %s = %s;" % (tmp, reg_expr(op, sz)))
    elif k == "an":
        e("uint32_t %s = A[%d]%s;" % (tmp, op["r"], "" if sz == "l" else " & 0x%X" % MASK[sz]))
    elif k == "imm":
        e("uint32_t %s = 0x%XU;" % (tmp, op["v"] & MASK[sz]))
    else:
        pre = []
        a = ea_addr(op, sz, pre)
        for p in pre:
            if p[0] == "pre":
                e("A[%d] -= %d;" % (p[1], p[2]))
        e("uint32_t %s = %s;" % (ean, a))
        e("uint32_t %s = R%s(%s);" % (tmp, {"b": "8", "w": "16", "l": "32"}[sz], ean))
        for p in pre:
            if p[0] == "post":
                e("A[%d] += %d;" % (p[1], p[2]))
    return


def gen_write(op, sz, e, val):
    """emit code that stores `val` (C expression, uint32_t) to operand; for memory operands the address variable ea_ must exist (from gen_read) or is computed here"""
    k = op["k"]
    if k == "dn":
        if sz == "l":
            e("D[%d] = %s;" % (op["r"], val))
        else:
            e("D[%d] = (D[%d] & ~0x%XU) | ((%s) & 0x%XU);" % (op["r"], op["r"], MASK[sz], val, MASK[sz]))
    elif k == "an":
        if sz == "w":
            e("A[%d] = (uint32_t)(int32_t)(int16_t)(%s);" % (op["r"], val))
        else:
            e("A[%d] = %s;" % (op["r"], val))
    else:
        e("W%s(ea_, %s);" % ({"b": "8", "w": "16", "l": "32"}[sz], val))


def gen_ea_only(op, sz, e):
    """compute ea_ for a memory operand (no read)"""
    pre = []
    a = ea_addr(op, sz, pre)
    for p in pre:
        if p[0] == "pre":
            e("A[%d] -= %d;" % (p[1], p[2]))
    e("uint32_t ea_ = %s;" % a)
    return pre


def post_inc(pre, e):
    for p in pre:
        if p[0] == "post":
            e("A[%d] += %d;" % (p[1], p[2]))


def nz(sz, v, e):
    e("N = ((%s) & 0x%XU) != 0; Z = ((%s) & 0x%XU) == 0;" % (v, SIGN[sz], v, MASK[sz]))


def is_mem(op):
    return op["k"] not in ("dn", "an", "imm")


def translate(ins, e, region):
    op, sz = ins.op, ins.sz
    nxt = ins.addr + ins.size
    S, Dst = ins.src, ins.dst

    def goto(t):
        e("pc = 0x%X; continue;" % t)

    if op == "nop":
        return
    if op == "rts":
        e("pc = R32(A[7]) & 0xFFFFFF; A[7] += 4; continue;")
        return
    if op == "rte":
        e("A[7] += 2; pc = R32(A[7]) & 0xFFFFFF; A[7] += 4; continue;")
        return
    if op in ("ori_sr", "andi_sr"):
        return
    if op == "move_from_sr":
        e("A[7] -= 2; W16(A[7], 0);")
        return
    if op == "move_to_sr":
        e("A[7] += 2;")
        return
    if op == "movem_store":                                          # only the (A7) stack forms are used
        assert Dst["k"] == "pre" and Dst["r"] == 7 and sz == "l"
        regs = [i for i in range(16) if ins.data & (1 << i)]            # predecrement mask: bit 0 = A7 ... bit 15 = D0
        e("{")
        for i in regs:
            n = 15 - i
            e("A[7] -= 4; W32(A[7], %s[%d]);" % ("A" if n >= 8 else "D", n & 7))
        e("}")
        return
    if op == "movem_load":
        assert Dst is None and S["k"] == "post" and S["r"] == 7 and sz == "l"
        regs = [i for i in range(16) if ins.data & (1 << i)]            # mask: bit 0 = D0 ... bit 15 = A7
        e("{")
        for i in regs:
            e("%s[%d] = R32(A[7]); A[7] += 4;" % ("A" if i >= 8 else "D", i & 7))
        e("}")
        return
    if op in ("bra",):
        goto(ins.target)
        return
    if op == "bsr":
        e("A[7] -= 4; W32(A[7], 0x%X); pc = 0x%X; continue;" % (nxt, ins.target))
        return
    if op == "bcc":
        e("if (%s) { pc = 0x%X; continue; }" % (CC[ins.cond], ins.target))
        return
    if op == "dbcc":
        r = Dst["r"]
        cond = CC[ins.cond] if ins.cond != 1 else "0"
        if ins.cond == 0:
            cond = "1"
        e("if (!(%s)) { uint16_t c_ = (uint16_t)(D[%d] - 1); D[%d] = (D[%d] & 0xFFFF0000U) | c_; if (c_ != 0xFFFF) { pc = 0x%X; continue; } }" % (cond, r, r, r, ins.target))
        return
    if op in ("jmp", "jsr"):
        pre = []
        a = ea_addr(Dst, "l", pre)
        e("{ uint32_t tgt_ = (%s) & 0xFFFFFFU;" % (a if Dst["k"] in ("abs", "pci", "disp", "idx", "ind") and Dst["k"] != "ind" else "A[%d]" % Dst["r"]))
        if op == "jsr":
            e("A[7] -= 4; W32(A[7], 0x%X);" % nxt)
        e("pc = tgt_; continue; }")
        return
    if op == "moveq":
        e("D[%d] = 0x%XU; N = (D[%d] & 0x80000000U) != 0; Z = D[%d] == 0; V = C = 0;" % (Dst["r"], S["v"], Dst["r"], Dst["r"]))
        return
    if op in ("move", "movea"):
        e("{")
        gen_read(S, sz, e, "t", "sea_")
        if op == "movea":
            gen_write(Dst, "w" if sz == "w" else "l", e, "t")
        else:
            if is_mem(Dst):
                pre = gen_ea_only(Dst, sz, e)
            gen_write(Dst, sz, e, "t")
            if is_mem(Dst):
                post_inc(pre, e)
            nz(sz, "t", e)
            e("V = C = 0;")
        e("}")
        return
    if op == "lea":
        pre = []
        a = ea_addr(S, "l", pre)
        e("A[%d] = %s;" % (Dst["r"], a))
        return
    if op == "pea":
        pre = []
        a = ea_addr(S, "l", pre)
        e("A[7] -= 4; W32(A[7], %s);" % a)
        return
    if op == "clr":
        e("{")
        if is_mem(Dst):
            pre = gen_ea_only(Dst, sz, e)
        gen_write(Dst, sz, e, "0")
        if is_mem(Dst):
            post_inc(pre, e)
        e("N = 0; Z = 1; V = C = 0; }")
        return
    if op == "tst":
        e("{")
        gen_read(Dst, sz, e, "t")
        nz(sz, "t", e)
        e("V = C = 0; }")
        return
    if op == "swap":
        r = Dst["r"]
        e("D[%d] = (D[%d] << 16) | (D[%d] >> 16); N = (D[%d] & 0x80000000U) != 0; Z = D[%d] == 0; V = C = 0;" % (r, r, r, r, r))
        return
    if op == "ext":
        r = Dst["r"]
        if sz == "w":
            e("D[%d] = (D[%d] & 0xFFFF0000U) | (uint16_t)(int16_t)(int8_t)D[%d]; N = (D[%d] & 0x8000) != 0; Z = (D[%d] & 0xFFFF) == 0; V = C = 0;" % (r, r, r, r, r))
        else:
            e("D[%d] = (uint32_t)(int32_t)(int16_t)D[%d]; N = (D[%d] & 0x80000000U) != 0; Z = D[%d] == 0; V = C = 0;" % (r, r, r, r))
        return
    if op == "exg":
        a = ("D" if S["k"] == "dn" else "A") + "[%d]" % S["r"]
        b = ("D" if Dst["k"] == "dn" else "A") + "[%d]" % Dst["r"]
        e("{ uint32_t t = %s; %s = %s; %s = t; }" % (a, a, b, b))
        return
    if op in ("add", "sub", "addi", "subi", "addq", "subq", "cmp", "cmpi", "neg", "negx"):
        is_add = op in ("add", "addi", "addq")
        is_cmp = op in ("cmp", "cmpi")
        if Dst is not None and Dst["k"] == "an" and op in ("addq", "subq"):
            e("A[%d] %s= %d;" % (Dst["r"], "+" if is_add else "-", S["v"]))
            return
        m, sg = MASK[sz], SIGN[sz]
        e("{")
        if op in ("neg", "negx"):
            gen_read(Dst, sz, e, "d_")
            e("uint32_t s_ = d_, r_; d_ = 0;")
            if op == "negx":
                e("r_ = (d_ - s_ - X) & 0x%XU;" % m)
            else:
                e("r_ = (d_ - s_) & 0x%XU;" % m)
            e("N = (r_ & 0x%XU) != 0; %s; V = ((d_ ^ s_) & (d_ ^ r_) & 0x%XU) != 0; C = X = ((uint64_t)s_ + %s) > (uint64_t)d_;" %
              (sg, "if (r_ != 0) Z = 0" if op == "negx" else "Z = r_ == 0", sg, "X" if op == "negx" else "0"))
            gen_write(Dst, sz, e, "r_")
            e("}")
            return
        gen_read(S, sz, e, "s_", "sea_")
        if is_mem(Dst):
            pre = gen_ea_only(Dst, sz, e)
            e("uint32_t d_ = R%s(ea_);" % {"b": "8", "w": "16", "l": "32"}[sz])
        else:
            gen_read(Dst, sz, e, "d_")
            pre = []
        if is_add:
            e("uint32_t r_ = (d_ + s_) & 0x%XU;" % m)
            e("N = (r_ & 0x%XU) != 0; Z = r_ == 0; V = (~(d_ ^ s_) & (d_ ^ r_) & 0x%XU) != 0; C = ((uint64_t)d_ + s_) > 0x%XU;" % (sg, sg, m))
            if op != "addq" or Dst["k"] != "an":
                pass
        else:
            e("uint32_t r_ = (d_ - s_) & 0x%XU;" % m)
            e("N = (r_ & 0x%XU) != 0; Z = r_ == 0; V = ((d_ ^ s_) & (d_ ^ r_) & 0x%XU) != 0; C = s_ > d_;" % (sg, sg))
        if not is_cmp:
            e("X = C;")
            if Dst["k"] == "an":                                        # addq / subq to An: no flags, full width
                e("A[%d] = %s;" % (Dst["r"], "A[%d] + s_" % Dst["r"] if is_add else "A[%d] - s_" % Dst["r"]))
            else:
                gen_write(Dst, sz, e, "r_")
                if is_mem(Dst):
                    post_inc(pre, e)
        elif is_mem(Dst):
            post_inc(pre, e)
        if Dst["k"] == "an" and not is_cmp:
            e("(void)r_;")
        e("}")
        if Dst["k"] == "an" and not is_cmp:
            pass
        return
    if op in ("adda", "suba", "cmpa"):
        e("{")
        gen_read(S, sz, e, "s_", "sea_")
        if sz == "w":
            e("s_ = (uint32_t)(int32_t)(int16_t)s_;")
        if op == "adda":
            e("A[%d] += s_;" % Dst["r"])
        elif op == "suba":
            e("A[%d] -= s_;" % Dst["r"])
        else:
            e("{ uint32_t d_ = A[%d], r_ = d_ - s_; N = (r_ & 0x80000000U) != 0; Z = r_ == 0; V = ((d_ ^ s_) & (d_ ^ r_) & 0x80000000U) != 0; C = s_ > d_; }" % Dst["r"])
        e("}")
        return
    if op in ("and", "or", "eor", "andi", "ori", "eori", "not"):
        m = MASK[sz]
        e("{")
        if op == "not":
            gen_read(Dst, sz, e, "d_")
            e("uint32_t r_ = ~d_ & 0x%XU;" % m)
            gen_write(Dst, sz, e, "r_")
        else:
            gen_read(S, sz, e, "s_", "sea_")
            if is_mem(Dst):
                pre = gen_ea_only(Dst, sz, e)
                e("uint32_t d_ = R%s(ea_);" % {"b": "8", "w": "16", "l": "32"}[sz])
            else:
                gen_read(Dst, sz, e, "d_")
                pre = []
            sym = {"and": "&", "andi": "&", "or": "|", "ori": "|", "eor": "^", "eori": "^"}[op]
            e("uint32_t r_ = (d_ %s s_) & 0x%XU;" % (sym, m))
            gen_write(Dst, sz, e, "r_")
            if is_mem(Dst):
                post_inc(pre, e)
        nz(sz, "r_", e)
        e("V = C = 0; }")
        return
    if op in ("andi_ccr", "ori_ccr", "eori_ccr"):
        v = S["v"]
        sym = {"andi_ccr": "&", "ori_ccr": "|", "eori_ccr": "^"}[op]
        e("{ uint32_t ccr_ = (X<<4)|(N<<3)|(Z<<2)|(V<<1)|C; ccr_ = (ccr_ %s 0x%X) & 0x1F; X = (ccr_>>4)&1; N = (ccr_>>3)&1; Z = (ccr_>>2)&1; V = (ccr_>>1)&1; C = ccr_&1; }" % (sym, v))
        return
    if op in ("btst", "bchg", "bclr", "bset"):
        e("{")
        gen_read(S, "l" if S["k"] == "dn" else "b", e, "b_", "sea_")
        if Dst["k"] == "dn":
            e("b_ &= 31;")
            e("uint32_t d_ = D[%d]; Z = ((d_ >> b_) & 1) == 0;" % Dst["r"])
            if op != "btst":
                nv = {"bchg": "d_ ^ (1U << b_)", "bclr": "d_ & ~(1U << b_)", "bset": "d_ | (1U << b_)"}[op]
                e("D[%d] = %s;" % (Dst["r"], nv))
        else:
            e("b_ &= 7;")
            pre = gen_ea_only(Dst, "b", e)
            e("uint32_t d_ = R8(ea_); Z = ((d_ >> b_) & 1) == 0;")
            if op != "btst":
                nv = {"bchg": "d_ ^ (1U << b_)", "bclr": "d_ & ~(1U << b_)", "bset": "d_ | (1U << b_)"}[op]
                e("W8(ea_, %s);" % nv)
            post_inc(pre, e)
        e("}")
        return
    if op in ("mulu", "muls"):
        r = Dst["r"]
        e("{")
        gen_read(S, "w", e, "s_", "sea_")
        if op == "mulu":
            e("D[%d] = (D[%d] & 0xFFFF) * s_;" % (r, r))
        else:
            e("D[%d] = (uint32_t)((int32_t)(int16_t)D[%d] * (int32_t)(int16_t)s_);" % (r, r))
        e("N = (D[%d] & 0x80000000U) != 0; Z = D[%d] == 0; V = C = 0; }" % (r, r))
        return
    if op in ("divu", "divs"):
        r = Dst["r"]
        e("{")
        gen_read(S, "w", e, "s_", "sea_")
        e("if (s_ == 0) { DIV0(); } else {")
        if op == "divu":
            e("uint32_t q_ = D[%d] / s_, rem_ = D[%d] %% s_;" % (r, r))
            e("if (q_ > 0xFFFF) { V = 1; N = 1; } else { D[%d] = (rem_ << 16) | q_; V = 0; N = (q_ & 0x8000) != 0; Z = q_ == 0; } C = 0;" % r)
        else:
            e("int32_t dd_ = (int32_t)D[%d]; int32_t ss_ = (int16_t)s_; int32_t q_ = dd_ / ss_, rem_ = dd_ %% ss_;" % r)
            e("if (q_ > 32767 || q_ < -32768) { V = 1; N = 1; } else { D[%d] = ((uint32_t)(rem_ & 0xFFFF) << 16) | (uint16_t)q_; V = 0; N = (q_ & 0x8000) != 0; Z = q_ == 0; } C = 0;" % r)
        e("} }")
        return
    if op in ("asl", "asr", "lsl", "lsr", "rol", "ror", "roxl", "roxr"):
        m, sg, nb = MASK[sz], SIGN[sz], BITS[sz]
        e("{")
        if S["k"] == "imm":
            e("unsigned n_ = %d;" % S["v"])
        else:
            e("unsigned n_ = D[%d] & 63;" % S["r"])
        if is_mem(Dst):
            gen_ea_only(Dst, sz, e)
            e("uint32_t v_ = R%s(ea_);" % {"b": "8", "w": "16", "l": "32"}[sz])
        else:
            gen_read(Dst, sz, e, "v_")
        left = op.endswith("l")
        kind = op[:-1]
        e("uint32_t o_ = v_; unsigned k_;")
        if kind in ("as", "ls"):
            e("C = 0; V = 0;")
            if kind == "as" and left:
                e("for (k_ = 0; k_ < n_; k_++) { C = (v_ & 0x%XU) != 0; v_ = (v_ << 1) & 0x%XU; if (((o_ ^ v_) & 0x%XU)) V = 1; o_ = v_; } if (n_) X = C;" % (sg, m, sg))
            elif left:
                e("for (k_ = 0; k_ < n_; k_++) { C = (v_ & 0x%XU) != 0; v_ = (v_ << 1) & 0x%XU; } if (n_) X = C;" % (sg, m))
            elif kind == "as":
                e("for (k_ = 0; k_ < n_; k_++) { C = v_ & 1; v_ = (v_ >> 1) | (v_ & 0x%XU); } if (n_) X = C;" % sg)
            else:
                e("for (k_ = 0; k_ < n_; k_++) { C = v_ & 1; v_ >>= 1; } if (n_) X = C;")
        elif kind == "ro":
            e("C = 0;")
            if left:
                e("for (k_ = 0; k_ < n_; k_++) { C = (v_ & 0x%XU) != 0; v_ = ((v_ << 1) | C) & 0x%XU; }" % (sg, m))
            else:
                e("for (k_ = 0; k_ < n_; k_++) { C = v_ & 1; v_ = (v_ >> 1) | (C ? 0x%XU : 0); }" % sg)
            e("V = 0;")
        else:
            if left:
                e("for (k_ = 0; k_ < n_; k_++) { unsigned c2_ = (v_ & 0x%XU) != 0; v_ = ((v_ << 1) | X) & 0x%XU; X = c2_; } C = X; V = 0;" % (sg, m))
            else:
                e("for (k_ = 0; k_ < n_; k_++) { unsigned c2_ = v_ & 1; v_ = (v_ >> 1) | (X ? 0x%XU : 0); X = c2_; } C = X; V = 0;" % sg)
        e("v_ &= 0x%XU;" % m)
        if is_mem(Dst):
            e("W%s(ea_, v_);" % {"b": "8", "w": "16", "l": "32"}[sz])
        else:
            gen_write(Dst, sz, e, "v_")
        nz(sz, "v_", e)
        e("}")
        return
    if op == "scc":
        e("{")
        if is_mem(Dst):
            gen_ea_only(Dst, "b", e)
        gen_write(Dst, "b", e, "((%s) ? 0xFF : 0)" % (CC[ins.cond] if ins.cond != 1 else "0"))
        e("}")
        return
    raise ValueError("unhandled op %s at %x" % (op, ins.addr))


def inreg(a):
    return REGION[0] <= a < REGION[1] or RNG_RANGE[0] <= a < RNG_RANGE[1]


def find_code(mem, base, region, seeds):
    """recursive descent: addresses of instructions reached from the seeds (branches, calls, jump tables of the movea.l X(pc,Dn),A / jmp (A) idiom)"""
    dec = Dec(mem, base)
    seen, work = {}, list(seeds)
    tables = set()
    while work:
        a = work.pop()
        while inreg(a) and a not in seen:
            try:
                ins = dec.decode(a)
            except (ValueError, IndexError):
                break
            seen[a] = ins
            nxt = a + ins.size
            if ins.op in ("rts", "rte"):
                break
            if ins.op in ("bra", "bsr", "bcc", "dbcc"):
                work.append(ins.target)
                if ins.op == "bra":
                    break
            elif ins.op == "jmp" and ins.dst["k"] == "pci":              # word offset table: jmp T(pc,Dn) after move.w T(pc,Dn),Dn
                tb = ins.dst["base"]
                targets, n = [], 0
                while True:
                    after = [t for t in targets if t > tb]
                    lo = min(after) if after else 1 << 30
                    if tb + 2 * n >= lo:
                        break
                    t = tb + s16(dec.w(tb + 2 * n))
                    if not inreg(t) or t % 2:
                        break
                    targets.append(t)
                    n += 1
                work.extend(targets)
                break
            elif ins.op == "jmp":
                d = ins.dst
                if d["k"] == "abs":
                    work.append(d["a"] & 0xFFFFFF)
                elif d["k"] == "ind":                                 # jmp (aN): look back for the table idiom
                    p = a - 4
                    for back in range(0, 12, 2):
                        try:
                            prev = dec.decode(a - 4 - back)
                        except (ValueError, IndexError):
                            continue
                        if prev.op == "movea" and prev.dst["r"] == d["r"] and prev.src["k"] == "pci" and prev.addr + prev.size == a - back:
                            tables.add(prev.src["base"])
                    break
                else:
                    break
            elif ins.op == "jsr":
                d = ins.dst
                if d["k"] == "abs":
                    work.append(d["a"] & 0xFFFFFF)
                elif d["k"] == "ind":
                    for back in range(0, 12, 2):
                        try:
                            prev = dec.decode(a - 4 - back)
                        except (ValueError, IndexError):
                            continue
                        if prev.op == "movea" and prev.dst["r"] == d["r"] and prev.src["k"] == "pci" and prev.addr + prev.size == a - back:
                            tables.add(prev.src["base"])
            a = nxt
    for t in sorted(tables):                                          # long tables of code addresses
        o = t
        while True:
            v = ((dec.w(o) << 16) | dec.w(o + 2)) & 0xFFFFFF
            if not inreg(v):
                break
            if v not in seen:
                work2 = [v]
                seen2 = find_code(mem, base, region, work2)[0]
                seen.update(seen2)
            o += 4
    return seen, tables


def main():
    out = sys.argv[1]
    base = 0xFF0600
    mem = open(os.path.join(ROOT, "extracted", "disc", "system_area.bin"), "rb").read()[0x800:]
    dec = Dec(mem, base)
    seeds = list(SEEDS)
    seen, tables = find_code(mem, base, REGION, seeds)
    # iterate: the table idiom can reveal more code
    for _ in range(3):
        before = len(seen)
        for t in sorted(tables):
            o = t
            while True:
                v = ((dec.w(o) << 16) | dec.w(o + 2)) & 0xFFFFFF
                if not inreg(v):
                    break
                s2, t2 = find_code(mem, base, REGION, [v])
                seen.update(s2)
                tables |= t2
                o += 4
        if len(seen) == before:
            break
    # H-int handlers: the engine stores their addresses with move.w #$xxxx,$e032.w (the value later written to the gate array's H-int vector register)
    for _ in range(6):
        extra = [0xFF0000 | ins.src["v"] for ins in seen.values()
                 if ins.op == "move" and ins.sz == "w" and ins.src["k"] == "imm" and ins.dst["k"] == "abs" and (ins.dst["a"] & 0xFFFF) == 0xE032]
        extra = [a for a in extra if a not in seen]
        if not extra:
            break
        for a in extra:
            s2, t2 = find_code(mem, base, REGION, [a])
            seen.update(s2)
            tables |= t2
            hv = sorted(x for x in seen if False)
    HINT_VECTORS = sorted({0xFF0000 | ins.src["v"] for ins in seen.values()
                           if ins.op == "move" and ins.sz == "w" and ins.src["k"] == "imm" and ins.dst["k"] == "abs" and (ins.dst["a"] & 0xFFFF) == 0xE032})
    print("H-int vectors:", " ".join("%X" % v for v in HINT_VECTORS))
    addrs = sorted(seen)
    lines = []
    e_ = Emit()
    ext = set()
    for a in addrs:
        ins = seen[a]
        e_ = Emit()
        try:
            translate(ins, e_, REGION)
        except ValueError as ex:
            raise SystemExit("cannot translate %x: %s" % (a, ex))
        if ins.op in ("bsr", "bra", "bcc", "dbcc") and not inreg(ins.target):
            ext.add(ins.target)
        if ins.op in ("jsr", "jmp") and ins.dst["k"] == "abs" and not inreg(ins.dst["a"] & 0xFFFFFF):
            ext.add(ins.dst["a"] & 0xFFFFFF)
        lines.append("    case 0x%X: /* %s */\n        GTRACE(0x%X);\n        %s" % (a, ins.op, a, "\n        ".join(e_.o)))
        nxt = a + ins.size
        if nxt not in seen and ins.op not in ("rts", "bra", "jmp"):
            lines.append("        pc = 0x%X; continue; /* falls into data / not translated */" % nxt)
    with open(out, "w", newline="\n") as f:
        f.write("/* generated by tools/m68k2c_main.py from the main program (IP) %X-%X: do not edit */\n" % REGION)
        f.write("#define FX_CODE_FIRST 0x%XU\n#define FX_CODE_LAST 0x%XU\n" % (addrs[0], addrs[-1]))
        f.write("static void fx_translated(Cpu *cpu)\n{\n    uint32_t *D = cpu->d, *A = cpu->a, pc = cpu->pc;\n    unsigned X = cpu->x, N = cpu->n, Z = cpu->z, V = cpu->v, C = cpu->c;\n    for (;;) {\n        switch (pc) {\n")
        f.write("\n".join(lines))
        f.write("\n        default:\n            cpu->pc = pc; cpu->x = X; cpu->n = N; cpu->z = Z; cpu->v = V; cpu->c = C;\n            if (!HLE(cpu, pc)) return;\n            pc = cpu->pc; X = cpu->x; N = cpu->n; Z = cpu->z; V = cpu->v; C = cpu->c;\n            continue;\n        }\n    }\n}\n")
    img = mem[REGION[0] - base:REGION[1] - base]
    with open(out, "a", newline="\n") as f:
        f.write("\n#define FX_IMAGE_BASE 0x%XU\nstatic const uint8_t fx_image[%d] = {" % (REGION[0], len(img)))
        for i in range(0, len(img), 24):
            f.write("\n    " + ",".join("0x%02X" % b for b in img[i:i + 24]) + ",")
        f.write("\n};\n")
        f.write("static const uint16_t fx_hint_vectors[] = { %s };\n" % ", ".join("0x%X" % (v & 0xFFFF) for v in HINT_VECTORS))
    print("external targets (HLE):", " ".join("%X" % x for x in sorted(ext)))
    print("%d instructions, %d jump tables, %d bytes of C" % (len(addrs), len(tables), os.path.getsize(out)))
    print("entry points:", [hex(s) for s in seeds])


if __name__ == "__main__":
    main()
