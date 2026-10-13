"""DATA_*.BIN scene-table parser (and, with --out, converter to extracted/gfx/).

A DATA overlay is loaded at $28000. Header: u32 pointers; the long at file offset 4 is the *scene table*:
  table = u16 offsets (relative to the table start), count = lowest offset / 2; entry n -> a chain of records
  record = u8 type, u8 length, payload (length bytes);  chain ends with a type byte >= $80 ($FF,$FF)
Handlers: SUBCODE $F68E (slot 0; $F696 runs the same format from a table inside SUBCODE at $146CE):
  0 sound request          1 VRAM upload list: 8-byte entries  u32 src (24 bit, LZ chunk)  u16 delay (frames)  u16 VRAM dst,  ends with $FFFF
  2 spawn objects: 12-byte entries  u8 slot, u8 ?, u16 x, u16 y, u32 data base, s16 rel. offset (from the end of the field) to the animation script
  3/4 link two object slots (u8, u8 pairs)   5/6/7 u8 param ($7893)   8 u16 param ($B6406, main side)   9 u8 upload mode ($78bc)

    python tools/dataconv.py DATA_H15.BIN           # print the scene table
    python tools/dataconv.py --out [--no-png] [FILE...]   # write extracted/gfx/<name>/ (scene.json, decompressed chunks, preview PNGs), all files by default
"""
import glob
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import snlz  # noqa: E402

ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "extracted", "disc", "files")
BASE = 0x28000
TYPE_NAMES = {0: "sound", 1: "upload", 2: "objects", 3: "link", 4: "link", 5: "param7893", 6: "param7893", 7: "param7893", 8: "param_b6406", 9: "upload_mode"}


class DataFile:
    def __init__(self, path, base=BASE, table_addr=None, name=None):
        """base = load address of the file (SUBCODE.BIN: $D400); table_addr = scene table address when the file has no header pointer"""
        self.path = path
        self.name = name or os.path.basename(path)[:-4]
        self.base = base
        self.d = open(path, "rb").read()
        self.table = (table_addr if table_addr is not None else struct.unpack(">I", self.d[4:8])[0]) - base
        self.problems = []
        w = lambda i: struct.unpack(">H", self.d[self.table + 2 * i:self.table + 2 * i + 2])[0]  # noqa: E731
        n, i = w(0) // 2, 0                  # the table ends where the lowest offset starts; entries are read in order, so
        while i < n:                         # only words inside the (shrinking) table may lower the limit
            v = w(i)
            if v and v // 2 <= i:            # an offset pointing back into the table: chain data starts here
                n = i
            elif v and v // 2 < n:
                n = v // 2
            i += 1
        self.n, self.offsets = n, [w(i) for i in range(n)]
        self.entries = [self.chain(self.table + o) for o in self.offsets]

    def chain(self, p):
        recs = []
        d = self.d
        while True:
            if p >= len(d):
                self.problems.append(f"chain runs off the file at {p:#x}")
                break
            t = d[p]
            if t >= 0x80:
                break
            ln = d[p + 1]
            rec = {"type": t, "off": p, "len": ln}
            body = d[p + 2:p + 2 + ln]
            if t == 1:
                rec["uploads"] = self.uploads(body, p)
            elif t == 2:
                rec["objects"] = self.objects(body, p + 2)
            elif t in (3, 4):
                rec["links"] = [list(body[i:i + 2]) for i in range(0, len(body) - 1, 2)]
            elif t in (5, 6, 7, 9):
                rec["param"] = body[1] if len(body) > 1 else None
            elif t == 8:
                rec["param"] = struct.unpack(">H", body[:2])[0] if len(body) >= 2 else None
            elif t == 0:
                rec["data"] = body.hex()
                pal = self.palette_cmd(body, 0, False)
                if pal:
                    rec["palette"] = pal
            else:
                self.problems.append(f"unknown record type {t} at {p:#x}")
            recs.append(rec)
            p += 2 + ln
        return recs

    def uploads(self, body, p):
        out = []
        for i in range(0, len(body) - 7, 8):
            src, delay, dst = struct.unpack(">IHH", body[i:i + 8])
            if src >> 16 == 0xFFFF:
                break
            foff = (src & 0xFFFFFF) - self.base
            if not 0 <= foff < len(self.d):
                self.problems.append(f"upload source {src:#x} outside the file (record at {p:#x})")
                continue
            out.append({"src": src & 0xFFFFFF, "file_off": foff, "delay": delay, "vram": dst, "flags": src >> 24})
        return out

    def find_chunks(self):
        import scan_lz
        if not hasattr(self, "_chunks"):
            self._chunks = {o: (sz, e) for o, sz, e in scan_lz.scan(self.d, min_size=1)}
        return self._chunks

    def orphan_chains(self):
        """Chains that follow the table back to back but are not referenced by any table entry (walked until the first LZ chunk)."""
        chunks = [o for o in self.find_chunks() if o > self.table]
        stop = min(chunks) if chunks else len(self.d)
        known = {self.table + o for o in self.offsets}
        p = self.table + 2 * self.n
        out = []
        saved = list(self.problems)
        while p < stop - 1:
            if self.d[p] >= 0x80 or self.d[p] > 9:
                break
            ch = self.chain(p)
            if not ch:
                break
            end = ch[-1]["off"] + 2 + ch[-1]["len"]
            if p not in known:
                out.append({"off": p, "records": ch})
            p = end + 2                      # the 0xFFFF terminator
        self.problems = saved
        return out

    def palette_cmd(self, b, i, anim):
        """Palette / fade command, queue slot format of SUBCODE $E41A-$E850: id, delay, dest, count-1, u32 pointer(s) [, $FFFF].
        dest = byte offset into the palette buffer $B6100 (256 bytes; the first 128 bytes are CRAM), count-1 = words.
        ids: 1 load, 2 fill black, 3 fade down, 4 fill white, 5 fade up, 6 looping list of pointers, 7-9 fade to a target, 10 clear.
        Returns a dict for loads (id 1 / 6, or id 2 inside an animation script) that point at valid CRAM words, else None."""
        if i + 8 > len(b):
            return None
        cid = b[i]
        if cid not in ((2,) if anim else (1, 6)):
            return None
        dest, cnt = b[i + 2], b[i + 3] + 1
        if dest + 2 * cnt > 256:
            return None
        ptrs, j = [], i + 4
        while j + 4 <= len(b):
            v = struct.unpack(">I", b[j:j + 4])[0]
            if v >> 16 == 0xFFFF or not (self.base <= v < self.base + len(self.d)) or len(ptrs) >= 64:
                break
            ptrs.append(v - self.base)
            j += 4
            if cid != 6:
                break
        if not ptrs:
            return None
        for p in ptrs:
            if p + 2 * cnt > len(self.d) or any(x & 0xF111 for x in struct.unpack(f">{cnt}H", self.d[p:p + 2 * cnt])):
                return None
        return {"cmd": cid, "delay": b[i + 1], "dest": dest, "count": cnt, "file_off": ptrs[0], "frames": ptrs if cid == 6 else None}

    def anim_palettes(self, off, span=0x40):
        """Palette loads inside an object's animation script (scan the first bytes for `02 x start count-1 ptr`)."""
        out = []
        for i in range(0, span, 2):
            if off + i + 8 > len(self.d):
                break
            p = self.palette_cmd(self.d[off:off + span + 8], i, True)
            if p:
                out.append(p)
        return out

    def objects(self, body, p):
        out = []
        for i in range(0, len(body) - 11, 12):
            slot, b1, x, y, base, rel = struct.unpack(">BBHHIh", body[i:i + 12])
            anim = p + i + 12 + rel          # lea (a5, d0.w) after the 12-byte read: relative to the end of the entry
            out.append({"slot": slot, "b1": b1, "x": x, "y": y, "base": base, "anim_off": anim})
        return out

    def chunk(self, file_off):
        size = struct.unpack(">H", self.d[file_off:file_off + 2])[0]
        out, end = snlz.decompress(self.d, file_off + 2)
        assert len(out) == size
        return bytes(out), end


def describe(df):
    print(f"{df.name}: table at {df.table:#x}, {df.n} entries, {len(df.problems)} problems")
    for i, ch in enumerate(df.entries):
        parts = []
        for r in ch:
            s = TYPE_NAMES.get(r["type"], str(r["type"]))
            if r["type"] == 1:
                s += "[" + ",".join(f"{u['vram']:04x}" for u in r["uploads"]) + "]"
            elif r["type"] == 2:
                s += f"x{len(r['objects'])}"
            parts.append(s)
        print(f"  {i:3d} @{df.offsets[i]:04x}: " + " ".join(parts))


def entry_reg16(ch):
    """VDP register 16 (plane size) the entry selects through its type 8 record ($B6406 = main-side display mode: IP $FF1538 / $FF1540): $FF -> $10 (32 x 64, the
    default), 1 -> $01 (64 x 32); None = the entry does not change it"""
    for r in ch:
        if r["type"] == 8:
            if r.get("param") == 0xFF:
                return 0x10
            if r.get("param") == 1:
                return 0x01
    return None


def entry_win_style(ch):
    """dialogue window style the entry sets (records 5 / 6 / 7: $7893 = payload[1], read by the window code $13784: 0 -> camera mode $0F, 1 -> $14, else $16); None = unchanged"""
    st = None
    for r in ch:
        if r["type"] in (5, 6, 7) and r.get("param") is not None:
            st = r["param"]
    return st


_REG16_INH = None


def entry_reg16_inh(name, e):
    """plane size register an entry inherits (the VDP keeps it from the scene shown before; extracted/psp/gfx_reg16.json from tools/palflow.py) or None"""
    global _REG16_INH
    if _REG16_INH is None:
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "extracted", "psp", "gfx_reg16.json")
        _REG16_INH = json.load(open(path)) if os.path.exists(path) else {}
    return _REG16_INH.get(name, {}).get(str(e))


def entry_palettes(df, ch):
    """Palette loads that belong to a scene entry: its type-0 records, then the animation scripts of its objects."""
    pals = [r["palette"] for r in ch if r.get("palette")]
    for r in ch:
        for o in r.get("objects", []):
            pals += df.anim_palettes(o["anim_off"]) if 0 <= o["anim_off"] < len(df.d) else []
    return pals


DEFAULT_REGS = [0] * 24
DEFAULT_REGS[1], DEFAULT_REGS[2], DEFAULT_REGS[4], DEFAULT_REGS[13], DEFAULT_REGS[16] = 0x64, 0x38, 0x06, 0x3E, 0x10


def default_cram():
    """Grey ramp used when no palette load is known for an entry (the same on the PC and the PSP viewer)."""
    cram = bytearray(128)
    for i in range(64):
        v = min(7, i % 16 // 2)
        cram[2 * i:2 * i + 2] = struct.pack(">H", (v << 9) | (v << 5) | (v << 1))
    return cram


def entry_cram(df, ch):
    """CRAM (128 bytes) after applying the entry's palette loads in order on top of the grey ramp; second value: any load found."""
    cram = default_cram()
    pals = entry_palettes(df, ch)
    found = False
    for p in pals:
        if p["dest"] < 128:                              # the first 128 bytes of the buffer are CRAM
            n = min(p["count"], (128 - p["dest"]) // 2)
            cram[p["dest"]:p["dest"] + 2 * n] = df.d[p["file_off"]:p["file_off"] + 2 * n]
            found = True
    return cram, found, pals


def entry_crams(df):
    """[(cram, status)] per scene entry: 1 = the entry loads a palette itself, 2 = none found, the last palette of an earlier entry is kept
    (CRAM persists between scenes on the hardware), 0 = nothing known yet (grey ramp)."""
    out, prev = [], None
    for ch in df.entries:
        cram, found, _ = entry_cram(df, ch)
        if found:
            prev = cram
            out.append((cram, 1))
        elif prev is not None:
            out.append((prev, 2))
        else:
            out.append((cram, 0))
    return out


_OV = None


def _init_overrides():
    """palettes the entries start from, worked out from the script order (tools/palflow.py -> extracted/psp/gfx_init.json); {} when not built"""
    global _OV
    if _OV is None:
        path = os.path.join(ROOT, "extracted", "psp", "gfx_init.json")
        _OV = json.load(open(path)) if os.path.exists(path) else {}
    return _OV


def entry_inits(df, overrides=True):
    """CRAM (128 bytes) each entry starts from: the final palette of the last earlier entry that loaded one (CRAM persists between scenes), black before;
    entries the scripts reach (palflow) start from the palette of the scene that preceded them there"""
    out, prev = [], bytes(128)
    for cram, status in entry_crams(df):
        out.append(prev)
        if status == 1:
            prev = bytes(cram)
    if overrides:
        for k, v in _init_overrides().get(df.name, {}).items():
            if int(k) < len(out):
                out[int(k)] = bytes.fromhex(v)
    return out


def preview(df, ch, cache, cram=None):
    """Rebuild VRAM / CRAM from an entry's upload lists and palette loads, render planes A+B (256x224, default VDP layout)."""
    import vdpview
    vram = bytearray(0x10000)
    vram[0x1FE0:0x2000] = bytes([0x77]) * 32                      # tile $FF: solid black (see scenerender.fresh_vram)
    has_map = False
    for r in ch:
        for u in r.get("uploads", []):
            data = cache(u["file_off"])
            vram[u["vram"]:u["vram"] + len(data)] = data[:0x10000 - u["vram"]]
            has_map |= u["vram"] in (0xC000, 0xE000)
    cram0, _, pals = entry_cram(df, ch)
    cram = cram0 if cram is None else cram
    if not has_map:
        return None, pals
    return vdpview.render(vram, cram, bytearray(0x50), DEFAULT_REGS, layers="AB"), pals


def convert(df, outdir, png=True):
    os.makedirs(outdir, exist_ok=True)
    seen = {}

    def cache(fo):
        if fo not in seen:
            data, end = df.chunk(fo)
            fn = f"c{fo:05x}.bin"
            open(os.path.join(outdir, fn), "wb").write(data)
            seen[fo] = (fn, data)
        return seen[fo][1]
    meta = {"name": df.name, "table": df.table, "entries": [], "orphan_chains": df.orphan_chains()}
    if png:
        os.makedirs(os.path.join(outdir, "preview"), exist_ok=True)
    crams = entry_crams(df)
    for i, ch in enumerate(df.entries):
        e = {"index": i, "records": ch, "palette_status": crams[i][1]}
        for r in ch:
            for u in r.get("uploads", []):
                cache(u["file_off"])
                u["chunk"] = seen[u["file_off"]][0]
        e["palettes"] = entry_palettes(df, ch)
        if png:
            img, _ = preview(df, ch, cache, crams[i][0])
            if img:
                fn = f"preview/e{i:03d}.png"
                img.save(os.path.join(outdir, fn))
                e["preview"] = fn
        meta["entries"].append(e)
    # chunks nothing in the scene tables loads: written as they are, with the places that point at them
    loose = []
    for o, (size, end) in sorted(df.find_chunks().items()):
        if o in seen:
            continue
        data, _ = df.chunk(o)
        fn = f"loose_c{o:05x}.bin"
        open(os.path.join(outdir, fn), "wb").write(data)
        pat = struct.pack(">I", BASE + o)
        loose.append({"file_off": o, "size": size, "file": fn, "refs": [i for i in range(len(df.d) - 3) if df.d[i:i + 4] == pat]})
    meta["loose_chunks"] = loose
    json.dump(meta, open(os.path.join(outdir, "scene.json"), "w"), indent=1)
    return len(seen), len(loose)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    names = args or sorted(os.path.basename(p) for p in glob.glob(os.path.join(FILES, "DATA_*.BIN")))
    if "--out" in sys.argv:
        tot = bad = 0
        for n in names:
            df = DataFile(n if os.path.exists(n) else os.path.join(FILES, n))
            k, lo = convert(df, os.path.join(ROOT, "extracted", "gfx", df.name), png="--no-png" not in sys.argv)
            tot += k + lo
            bad += len(df.problems)
            print(f"{df.name}: {df.n} scene entries, {k} chunks in upload lists, {lo} loose, {len(df.problems)} problems")
        print("total chunks", tot, "problems", bad)
    else:
        for n in names:
            df = DataFile(n if os.path.exists(n) else os.path.join(FILES, n))
            describe(df)
            for p in df.problems[:10]:
                print("   !", p)


if __name__ == "__main__":
    main()
