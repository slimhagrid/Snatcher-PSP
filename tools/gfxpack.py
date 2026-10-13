"""Pack the scene tables of every DATA_*.BIN into PSP-friendly files: extracted/psp/gfx/DATA_xx.sgp  (SGP3, little endian).

The pack carries the raw overlay as the 68000 saw it (loaded at $28000: LZ chunks, frame tables, animation scripts, palette payloads), so the
PSP code (src/snlz.c, src/anim.c) reads the original data with the original addresses, plus a compact table per scene entry:

    header   u32 'SGP3', u32 nentries, u32 entry_offsets, u32 data_offset, u32 data_length
    entry offsets   nentries x u32
    entry    u16 nup, u8 palette status (0 grey, 1 loaded by the entry, 2 inherited from an earlier entry), u8 has_map,
             u8 cram[128]       the entry's final palette (what the still pictures use),
             u8 init_cram[128]  CRAM before the scene starts (the last palette an earlier entry loaded, black before),
             nup x { u16 vram dst, u16 delay (frames), u32 overlay offset of the LZ chunk (u16 raw size + stream) },
             u16 nobj, u16 nlinks, u16 npal, u16 0,
             nobj x { u8 slot, u8 flags, u16 x, u16 y, u32 base address, u32 script address }      (addresses as the game uses them: $28000 + offset)
             nlinks x { u8 parent, u8 child }, padded to 4 bytes,
             npal x u32 address of a palette-queue payload (scene-table record type 0, ids 1-10)
    data     the overlay file

    python tools/gfxpack.py [FILE...]
"""
import glob
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dataconv  # noqa: E402

ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "extracted", "psp", "gfx")


def pack(df):
    crams = dataconv.entry_crams(df)
    inits = dataconv.entry_inits(df)                 # includes the palettes inherited from the scene shown before (tools/palflow.py)
    ents = []
    for ei, ch in enumerate(df.entries):
        ups, objs, links, pals = [], [], [], []
        for r in ch:
            if r["type"] == 0 and r.get("data") and 1 <= int(r["data"][:2], 16) <= 10:
                pals.append(df.base + r["off"] + 2)
            for u in r.get("uploads", []):
                ups.append((u["vram"], u["delay"], u["file_off"]))
            for o in r.get("objects", []):
                objs.append((o["slot"], o["b1"], o["x"], o["y"], o["base"], df.base + o["anim_off"]))
            for p, c in r.get("links", []):
                links.append((p, c))
        cram, status = crams[ei]
        has_map = any(v in (0xC000, 0xE000) for v, _, _ in ups)
        e = struct.pack("<HBB", len(ups), status, int(has_map)) + bytes(cram) + bytes(inits[ei])
        e += b"".join(struct.pack("<HHI", v, dl, fo) for v, dl, fo in ups)
        r16 = dataconv.entry_reg16(ch)
        inh = dataconv.entry_reg16_inh(df.name, ei) if r16 is None else None
        ws = dataconv.entry_win_style(ch)
        flags = (0x100 | r16 if r16 is not None else (0x200 | inh if inh is not None else 0)) | (0x400 | (min(ws, 3) << 12) if ws is not None else 0)     # bit 10 + bits 12-13: dialogue window style ($7893)
        e += struct.pack("<HHHH", len(objs), len(links), len(pals), flags)
        e += b"".join(struct.pack("<BBHHII", *o) for o in objs)
        e += b"".join(struct.pack("<BB", p, c) for p, c in links)
        if len(e) % 4:
            e += b"\0" * (4 - len(e) % 4)
        e += b"".join(struct.pack("<I", p) for p in pals)
        ents.append(e)
    head = 5 * 4 if df.base == dataconv.BASE else 6 * 4           # a pack that is not an overlay at $28000 carries its load address after data_length
    ent_offs = head
    pos = ent_offs + 4 * len(ents)
    offs = []
    for e in ents:
        offs.append(pos)
        pos += len(e)
    data_off = (pos + 15) & ~15
    out = struct.pack("<4sIIII", b"SGP3", len(ents), ent_offs, data_off, len(df.d)) + (struct.pack("<I", df.base) if head == 24 else b"") + b"".join(struct.pack("<I", o) for o in offs) + b"".join(ents)
    out += b"\0" * (data_off - len(out)) + df.d
    return out, len(ents)


ITEMS_TABLE = 0x146CE                    # item pictures (SYS 8): the scene-entry format, in SUBCODE.BIN (loaded at $D400)


def main():
    os.makedirs(OUT, exist_ok=True)
    if not sys.argv[1:]:
        df = dataconv.DataFile(os.path.join(dataconv.FILES, "SUBCODE.BIN"), base=0xD400, table_addr=ITEMS_TABLE, name="ITEMS")
        data, ne = pack(df)
        open(os.path.join(OUT, "ITEMS.sgp"), "wb").write(data)
        print(f"ITEMS.sgp  {ne:4d} entries {len(data):8d} bytes (problems: {df.problems})")
    names = sys.argv[1:] or sorted(os.path.basename(p) for p in glob.glob(os.path.join(dataconv.FILES, "DATA_*.BIN")))
    tot = 0
    for n in names:
        df = dataconv.DataFile(n if os.path.exists(n) else os.path.join(dataconv.FILES, n))
        data, ne = pack(df)
        open(os.path.join(OUT, df.name + ".sgp"), "wb").write(data)
        tot += len(data)
        print(f"{df.name}.sgp  {ne:4d} entries {len(data):8d} bytes")
    print("total", tot, "bytes")


if __name__ == "__main__":
    main()
