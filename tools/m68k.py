"""68000 disassembly helper for the Sega CD binaries (capstone M68K underneath).

    python tools/m68k.py <file> <base> [start [end]] [--entry ADDR ...] [--labels]

`file` is a raw binary, `base` its load address (hex), start / end are addresses (hex) to list; default = whole file.
`--entry ADDR` runs a recursive descent from ADDR (follows bra/bsr/jsr/jmp/bcc/dbcc, stops at rts/rte/jmp/bra) and lists only
the reached code, which keeps tables and data out of the listing. Hardware / BIOS addresses are annotated with their names.
"""
import struct
import sys

from capstone import Cs, CS_ARCH_M68K, CS_MODE_M68K_000
from capstone import m68k_const as M

_md = Cs(CS_ARCH_M68K, CS_MODE_M68K_000)
_md.detail = True

# Sega CD sub-CPU (SCPU) / main-CPU (MCPU) addresses worth naming in listings
HW = {
    0xFF8000: "GA_RESET/LED", 0xFF8002: "GA_MEMMODE", 0xFF8004: "GA_CDCMODE", 0xFF8006: "GA_HINT",
    0xFF8008: "GA_CDCHOST", 0xFF800C: "GA_STOPWATCH", 0xFF800E: "GA_COMFLAGS",
    0xFF8010: "GA_COMCMD0", 0xFF801E: "GA_COMCMD7", 0xFF8020: "GA_COMSTAT0", 0xFF802E: "GA_COMSTAT7",
    0xFF8030: "GA_TIMER", 0xFF8032: "GA_INTMASK", 0xFF8034: "GA_FADER",
    0xFF8058: "GA_STAMPSIZE", 0xFF805A: "GA_STAMPMAP", 0xFF805C: "GA_IMGBUF", 0xFF805E: "GA_IMGOFS",
    0xFF8060: "GA_IMGHSIZE", 0xFF8062: "GA_IMGVSIZE", 0xFF8064: "GA_TRACEVEC",
    0xA12000: "MGA_INT", 0xA12002: "MGA_MEMMODE", 0xA12006: "MGA_HINT", 0xA12008: "MGA_CDCHOST",
    0xA1200E: "MGA_COMFLAGS", 0xA12010: "MGA_COMCMD0", 0xA12020: "MGA_COMSTAT0", 0xA12030: "MGA_TIMER",
    0xA10000: "MD_VERSION", 0xA10002: "MD_IODATA1", 0xA11100: "Z80_BUSREQ", 0xA11200: "Z80_RESET",
    0xC00000: "VDP_DATA", 0xC00004: "VDP_CTRL", 0xC00008: "VDP_HV", 0xC00011: "PSG",
    0xA04000: "YM2612_A0", 0xA04001: "YM2612_D0", 0xA04002: "YM2612_A1", 0xA04003: "YM2612_D1",
}


def hw_name(addr):
    if addr in HW:
        return HW[addr]
    if 0xFF8000 <= addr < 0xFF8100:
        return f"GA_{addr & 0xFF:02X}"
    if 0xA12000 <= addr < 0xA12100:
        return f"MGA_{addr & 0xFF:02X}"
    return None


def disasm_one(data, base, addr):
    off = addr - base
    for i in _md.disasm(data[off:off + 12], addr, 1):
        return i
    return None


def fmt(i, data, base):
    raw = data[i.address - base:i.address - base + i.size].hex(" ")
    ops = i.op_str
    note = ""
    # annotate absolute addresses
    for tok in ops.replace(",", " ").split():
        t = tok.strip("()")
        if t.startswith("$") and (t.endswith(".l") or t.endswith(".w")):
            try:
                v = int(t[1:-2], 16)
                if t.endswith(".w") and v & 0x8000:
                    v |= 0xFFFF0000
                n = hw_name(v)
                if n:
                    note = f"  ; {n}"
            except ValueError:
                pass
    return f"{i.address:06x}  {raw:24s} {i.mnemonic} {ops}{note}"


def linear(data, base, start=None, end=None):
    a = base if start is None else start
    e = base + len(data) if end is None else end
    out = []
    while a < e:
        i = disasm_one(data, base, a)
        if i is None:
            out.append(f"{a:06x}  {data[a - base:a - base + 2].hex(' '):24s} .word ${struct.unpack('>H', data[a - base:a - base + 2])[0]:04x}")
            a += 2
        else:
            out.append(fmt(i, data, base))
            a += i.size
    return out


def _targets(i, data, base):
    """(branch targets, falls_through) of an instruction."""
    mn = i.mnemonic
    try:
        ops = i.operands
    except Exception:  # capstone gives no detail for a few opcodes
        return [], mn not in ("rts", "rte", "rtr", "illegal")
    tg = []
    for op in ops:
        if op.type == M.M68K_OP_BR_DISP:
            tg.append(i.address + op.br_disp.disp)
    # absolute jsr/jmp
    if mn in ("jsr", "jmp") and ops:
        o = ops[0]
        if o.type == M.M68K_OP_MEM and o.address_mode in (M.M68K_AM_ABSOLUTE_DATA_LONG, M.M68K_AM_ABSOLUTE_DATA_SHORT):
            tg.append(o.imm & 0xFFFFFFFF if o.address_mode == M.M68K_AM_ABSOLUTE_DATA_LONG else o.imm)
        elif o.type == M.M68K_OP_MEM and o.address_mode == M.M68K_AM_PCI_DISP:
            tg.append(i.address + 2 + o.mem.disp)
    if mn.startswith("db") and ops:
        pass
    ends = mn in ("rts", "rte", "rtr", "jmp", "bra", "illegal", "trap") and not mn.startswith("trapv")
    return tg, not ends


def descend(data, base, entries):
    """Recursive-descent code discovery; returns {addr: capstone insn}."""
    seen, todo = {}, list(entries)
    lo, hi = base, base + len(data)
    while todo:
        a = todo.pop()
        while lo <= a < hi and a not in seen:
            i = disasm_one(data, base, a)
            if i is None:
                break
            seen[a] = i
            tg, fall = _targets(i, data, base)
            todo.extend(t for t in tg if lo <= t < hi and t not in seen)
            if not fall:
                break
            a += i.size
    return seen


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("base", help="load address (hex)")
    ap.add_argument("start", nargs="?", help="first address to list (hex)")
    ap.add_argument("end", nargs="?", help="end address (hex)")
    ap.add_argument("--entry", action="append", default=[], help="recursive descent from this address (hex); repeatable")
    a = ap.parse_args()
    data = open(a.file, "rb").read()
    base = int(a.base, 16)
    if a.entry:
        code = descend(data, base, [int(e, 16) for e in a.entry])
        prev = None
        for ad in sorted(code):
            if prev is not None and ad != prev:
                print("        ...")
            print(fmt(code[ad], data, base))
            prev = ad + code[ad].size
    else:
        print("\n".join(linear(data, base, int(a.start, 16) if a.start else None, int(a.end, 16) if a.end else None)))


if __name__ == "__main__":
    main()
