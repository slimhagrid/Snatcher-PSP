"""Voice clips and PCM sounds -> PSP files.

    python tools/voiceconv.py      writes extracted/psp/snd/voice.idx + voice.dat (MSG ids) and pcm.idx + pcm.dat (PCM ids)

PCMLT_01.BIN holds (a) 2048 eight-byte records indexed by MSG id: `04 type env pan start(u16 sector) length(u16 sectors)`, types 1 (sounds with their own segment headers: u32 size,
$FFFFFFFF, u16 rate in Hz, u16 0, samples, $FFFFFFFF), 2 and $82 (raw samples from byte 0, played at the chip's $0400 delta = 16276 Hz, $FFFFFFFF at the end), (b) at +$4000 a table of 74
sixteen-byte PCM sound records (count byte first): `04 mode env pan fd(u16) 00 05 start(u16) ...` whose samples live in PCMDRMDT.BIN (loaded at $55000), terminated by $FF.
Samples are RF5C164 sign-magnitude bytes (bit 7 set = positive); the output is signed 8 bit.

.idx : 'VIX1', u32 count, then count x { u32 offset, u32 size, u8 env, u8 pan, u8 type, u8 nseg, u8 raw[4] }
.dat : per entry a blob of segments { u16 rate, u16 0, u32 nsamples, int8 samples[nsamples] }
"""
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "extracted", "disc", "files")
OUT = os.path.join(ROOT, "extracted", "psp", "snd")
CHIP_RATE = 32552


def s8(b):
    """sign-magnitude bytes -> signed int8 bytes"""
    out = bytearray(len(b))
    for i, v in enumerate(b):
        m = v & 0x7F
        out[i] = (m if v & 0x80 else (256 - m) & 255) if m else 0
    return bytes(out)


_TAB = bytes(((v & 0x7F) if v & 0x80 else (256 - (v & 0x7F)) & 255) if v & 0x7F else 0 for v in range(256))


def conv(b):
    return b.translate(_TAB)


def seg(rate, data):
    return struct.pack("<HHI", rate, 0, len(data)) + conv(data)


def type1_segments(d):
    """clip with headers: [size u32][FFFFFFFF][rate u16][u16][data size] and an FFFFFFFF between segments"""
    out = []
    p = 0
    while p + 12 <= len(d):
        size = struct.unpack(">I", d[p:p + 4])[0]
        if size == 0 or size > len(d) or d[p + 4:p + 8] != b"\xff\xff\xff\xff":
            q = d.find(b"\xff\xff\xff\xff", p)
            if q < 0 or q + 12 > len(d):
                break
            p = q + 4                       # skip the terminator and try again
            continue
        rate = struct.unpack(">H", d[p + 8:p + 10])[0]
        out.append((rate, d[p + 12:p + 12 + size]))
        p += 12 + size
        while p + 4 <= len(d) and d[p:p + 4] == b"\xff\xff\xff\xff":
            p += 4
            break
    return out


def raw_segment(d):
    end = d.find(b"\xff\xff\xff\xff")
    return [(round(0x400 * CHIP_RATE / 2048), d[:end if end >= 0 else len(d)])]


def write(name, entries):
    idx = bytearray(b"VIX1" + struct.pack("<I", len(entries)))
    dat = bytearray()
    for e in entries:
        if e is None:
            idx += struct.pack("<IIBBBB4s", 0, 0, 0, 0, 0, 0, b"\0\0\0\0")
            continue
        env, pan, typ, segs, raw = e
        blob = b"".join(seg(r, d) for r, d in segs)
        idx += struct.pack("<IIBBBB4s", len(dat), len(blob), env, pan, typ, len(segs), raw[:4].ljust(4, b"\0"))
        dat += blob
    os.makedirs(OUT, exist_ok=True)
    open(os.path.join(OUT, name + ".idx"), "wb").write(idx)
    open(os.path.join(OUT, name + ".dat"), "wb").write(dat)
    return len(dat)


def main():
    lt = open(os.path.join(FILES, "PCMLT_01.BIN"), "rb").read()
    ld = open(os.path.join(FILES, "PCMLD_01.BIN"), "rb")
    dr = open(os.path.join(FILES, "PCMDRMDT.BIN"), "rb").read()
    entries = []
    n_by_type = {}
    for i in range(2048):
        r = lt[8 * i:8 * i + 8]
        typ = r[1]
        if typ not in (1, 2, 0x82):
            entries.append(None)
            continue
        start, length = struct.unpack(">HH", r[4:8])
        ld.seek(start * 2048)
        d = ld.read(length * 2048)
        segs = type1_segments(d) if typ == 1 else raw_segment(d)
        segs = [(rt, data) for rt, data in segs if len(data)]
        entries.append((r[2], r[3], typ, segs, r[:4]))
        n_by_type[typ] = n_by_type.get(typ, 0) + 1
    size = write("voice", entries)
    print("voice: %s, %d bytes" % (n_by_type, size))
    tab = lt[0x4000:]
    cnt = tab[0]
    pcm = [None]
    for i in range(1, cnt):
        r = tab[16 * i:16 * i + 16]
        fd = struct.unpack(">H", r[4:6])[0]
        ptr = struct.unpack(">I", r[6:10])[0]
        rate = round(fd * CHIP_RATE / 2048)
        off = ptr - 0x55000
        if 0 <= off < len(dr):                                   # sample with a segment header inside PCMDRMDT.BIN
            segs = type1_segments(dr[off:off + 0x10000])[:1]
            pcm.append((r[2], r[3], r[1], [(rate, segs[0][1])], r[:4]) if segs else None)
        elif i < 2048 and lt[8 * i + 1] in (1, 2, 0x82):          # streamed: the clip of the same number in the voice table, at this record's rate
            st, ln = struct.unpack(">HH", lt[8 * i + 4:8 * i + 8])
            ld.seek(st * 2048)
            d = ld.read(ln * 2048)
            segs = type1_segments(d) if lt[8 * i + 1] == 1 else raw_segment(d)
            pcm.append((r[2], r[3], lt[8 * i + 1], [(rate, data) for _, data in segs], r[:4]))
        else:
            pcm.append(None)
    print("pcm sounds: %d, %d bytes" % (cnt, write("pcm", pcm)))


if __name__ == "__main__":
    main()
