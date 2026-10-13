"""Regression tests for the reverse-engineering tools. Needs the extracted disc (tools/extract_disc.py).

    python tests/run_tests.py            # fast checks (LZ decoder, script grammar)
    python tests/run_tests.py --oracle   # + boot the original code for 3700 frames and expect SP06.BIN to load (about 1 minute)
"""
import os
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))
FILES = os.path.join(ROOT, "extracted", "disc", "files")
PRESS = ["--press", "START:1300:1304", "--press", "START:2400:2404", "--press", "START:2640:2644", "--press", "START:3600:3604"]


def test_lz_h15():
    import snlz
    d = open(os.path.join(FILES, "DATA_H15.BIN"), "rb").read()
    want = {0x1454: 8192, 0x2ca8: 7456, 0x46d4: 5760, 0x562a: 5344, 0x693c: 7104, 0x44c4: 2048, 0xfee: 2048}
    for off, size in want.items():
        assert struct.unpack(">H", d[off:off + 2])[0] == size
        out, end = snlz.decompress(d, off + 2)
        assert len(out) == size, (hex(off), len(out))
    assert d[0x729c:0x72a0] == bytes.fromhex("00000eee")      # palette block (CRAM words) follows the last chunk


def test_lz_coverage():
    import scan_lz
    for name in ("DATA_D2.BIN", "DATA_D1.BIN", "DATA_H01.BIN", "DATA_Y16.BIN"):
        d = open(os.path.join(FILES, name), "rb").read()
        covered = sum(e - o for o, s, e in scan_lz.scan(d))
        assert covered * 100 // len(d) >= 75, (name, covered, len(d))


def test_dataconv():
    import dataconv
    import glob
    n = chunks = 0
    for fn in sorted(glob.glob(os.path.join(FILES, "DATA_*.BIN"))):
        df = dataconv.DataFile(fn)
        assert not df.problems, (fn, df.problems[:3])
        assert df.n > 0, fn
        n += df.n
        chunks += sum(len(r.get("uploads", [])) for ch in df.entries for r in ch)
    assert n >= 1400 and chunks >= 2500, (n, chunks)
    h = dataconv.DataFile(os.path.join(FILES, "DATA_H15.BIN"))
    assert h.n == 5 and [u["vram"] for u in h.entries[0][0]["uploads"]] == [0x2000, 0x4000, 0x6000, 0x8000, 0xA000, 0xC000, 0xE000]


def test_gfxpack():
    import dataconv
    import gfxpack
    df = dataconv.DataFile(os.path.join(FILES, "DATA_H15.BIN"))
    blob, ne = gfxpack.pack(df)
    assert blob[:4] == b"SGP3" and ne == 5, ne
    n, ent_offs, data_off, data_len = struct.unpack_from("<IIII", blob, 4)
    assert blob[data_off:data_off + data_len] == df.d              # the raw overlay is embedded unchanged
    off = struct.unpack_from("<I", blob, ent_offs)[0]
    nup, status, has_map = struct.unpack_from("<HBB", blob, off)
    assert (nup, status, has_map) == (7, 1, 1), (nup, status, has_map)
    nobj, nlinks, npal, _ = struct.unpack_from("<HHHH", blob, off + 4 + 256 + 8 * nup)
    assert (nobj, nlinks, npal) == (8, 0, 0), (nobj, nlinks, npal)


def test_animvm():
    import dataconv
    import animvm
    df = dataconv.DataFile(os.path.join(FILES, "DATA_H15.BIN"))
    sc = animvm.Scene(df, 4)
    seen = {}
    for k in range(1, 91):
        sc.step()
        if k in (7, 8, 11, 19, 27, 90):
            seen[k] = (sc.uploading, bytes(sc.pal.buf[2:8]).hex(), len(sc.sprites()))
    # measured against the original code (work/palcmp.py, objcmp.py, oracle_vs_vm2.py): the 7 uploads release objects and palettes after
    # 8 steps, the fade-in (queue id 2 -> 9, delay 7) brightens every colour by one level every 8 frames, 36 sprites at step 90
    assert seen[7][0] is True and seen[8][0] is False, seen
    assert seen[8][1] == "000000000000" and seen[11][1] == "022200220002", seen
    assert seen[19][1] == "044400440004" and seen[27][1] == "066600660006", seen
    assert seen[90][2] == 36 and sc.vs == [64, 40] and sc.hs == [0, 0], (seen[90], sc.hs, sc.vs)
    sp = sc.sprites()
    assert [(y - 128, x - 128, hex(at)) for y, sz, at, x in sp[:3]] == [(224, 192, "0x6497"), (192, 192, "0x6497"), (160, 192, "0x6497")]
    assert (sc.objs[19].x >> 16, sc.objs[19].y >> 16) == (210, 43), (sc.objs[19].x >> 16, sc.objs[19].y >> 16)
    # a type-0 palette record (id $0A = clear) blacks the palette out at once
    d = dataconv.DataFile(os.path.join(FILES, "DATA_H01.BIN"))
    h = animvm.Scene(d, 1, init_cram=bytes([0x0E, 0xEE]) * 64)
    for _ in range(3):
        h.step()
    assert bytes(h.pal.buf[:128]) == bytes(128)


def test_spops():
    import spops
    import sp
    assert sorted(spops.OPS) == list(range(0x4B))
    for op, (nm, kind, conf, doc) in spops.OPS.items():
        assert nm and kind in ("expr", "cmd", "flow", "data") and conf in "HML" and doc, op
    # the emitters name the original queue commands (verified in the oracle): MSG -> $0D, SCENE -> $0F/$11/$12, WAIT_KEY -> $0A
    assert spops.OPS[0x04][0] == "MSG" and spops.OPS[0x3D][0] == "SCENE" and spops.OPS[0x46][0] == "WAIT_KEY"


def test_sptext():
    import sptext
    import glob
    n = say = bad = 0
    for fn in glob.glob(os.path.join(FILES, "SP*.BIN")):
        d = open(fn, "rb").read()
        starts = {o for o, _ in sptext.text_area(d)}
        s, _ = sptext.refs(d)
        n += len(starts)
        say += len(s)
        bad += sum(1 for _, _, off in s if off not in starts)
    assert (n, say, bad) == (10747, 8844, 0), (n, say, bad)       # every SAY offset is the start of a string
    d = open(os.path.join(FILES, "SP06.BIN"), "rb").read()
    import hashlib
    line = sptext.decode(dict(sptext.text_area(d))[0x320])
    assert (len(line), hashlib.sha1(line.encode()).hexdigest()) == (47, "052e13169205be8feacacc73bc15689562a468d0")      # one known line (checked by digest: no game text in the repository)


def test_spvm():
    import spvm
    files = spvm.load_files()
    vm = spvm.VM(files, 63)                                     # SP06 = file index 63
    got = vm.step() + vm.step()
    # what the original interpreter queued for the first two statements of SP06, read from its command queue ($9940) in the oracle
    want = [(0x0D, 0x22), (0x0A,), (0x0F,), (0x11, 0x28000, 0x16), (0x12, 4), (0x09, 3, 0x1D), (0x00,),
            (0x0F,), (0x11, 0x28000, 9), (0x12, 1), (0x10, 0x1E), (0x0D, 0x37), (0x0A,), (0x09, 0, 0x12), (0x10, 0x64), (0x00,)]
    assert got == want, got


def test_script_grammar():
    import sp
    import glob
    for fn in glob.glob(os.path.join(FILES, "SP*.BIN")):
        st, err = sp.parse_file(open(fn, "rb").read())
        assert err is None and st, (fn, err)


def test_spvm2():
    import spvm2
    vm = spvm2.Interp(spvm2.load_files(), 63)
    w = vm.run_statement()
    assert spvm2.split(w) == [(0x0D, 0x22), (0x0A,), (0x0F,), (0x11, 2, 0x8000, 0x16), (0x12, 4), (0x09, 3, 0x1D)], w
    vm.end_statement()
    assert vm.pc == 0x26
    for _ in range(3):
        vm.run_statement()
        vm.end_statement()
    assert [hex(o) for o in vm.opts.a] == ["0x19a", "0x22f", "0x217"]     # ENTER LOOK INVESTIGATE: the first command menu of Act 1
    assert vm.depth == 0 and len(vm.journal) == 0


def test_spvm2_check():
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "spvm2_check.py"), "150", "1"], capture_output=True, text=True, cwd=ROOT,
                       env=dict(os.environ, CHUNK="60000"))
    assert p.returncode == 0 and " 0 mismatches" in p.stdout, p.stdout[-1500:] + p.stderr[-500:]


def _wsl():
    import shutil
    return shutil.which("wsl") is not None


def test_items_pack():
    import dataconv
    df = dataconv.DataFile(os.path.join(FILES, "SUBCODE.BIN"), base=0xD400, table_addr=0x146CE, name="ITEMS")
    assert df.n == 18 and not df.problems
    for ch in df.entries:
        ups = [u for r in ch for u in r.get("uploads", [])]
        assert len(ups) == 1 and ups[0]["vram"] == 0xD000
        assert len(df.chunk(ups[0]["file_off"])[0]) > 1000


def test_adpcm():
    if not _wsl():
        return
    import wave
    import numpy as np
    import audioconv
    t = np.arange(44100 * 2) / 44100.0
    sig = (9000 * np.sin(2 * np.pi * 440 * t) + 4000 * np.sin(2 * np.pi * 1320 * t)).astype("<i2")
    wav = os.path.join(ROOT, "work", "_t_adpcm.wav")
    w = wave.open(wav, "wb")
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
    w.writeframes(np.stack([sig, sig // 2], axis=1).tobytes())
    w.close()
    audioconv.build_encoder()
    out = os.path.join(ROOT, "work", "_t_adpcm.sad")
    subprocess.check_call(["wsl", "-d", "Ubuntu", "--", audioconv.wsl_path(audioconv.ENC), audioconv.wsl_path(wav), audioconv.wsl_path(out)], stderr=subprocess.DEVNULL)
    rate, x = audioconv.decode_sad(out)
    assert rate == 44100 and x.shape == (88200, 2)
    err = x[:, 0].astype(float) - sig
    assert 10 * np.log10((sig.astype(float) ** 2).mean() / (err ** 2).mean()) > 25


def test_snd_chips():
    if not _wsl():
        return
    import wave
    import numpy as np
    import sndlog

    def ymw(f, reg, val):
        return [(f, 0, reg, 0, 0), (f, 1, val, 0, 0)]
    ev = []
    for r, v in ((0x30, 0x01), (0x40, 0), (0x50, 0x1F), (0x60, 0), (0x70, 0), (0x80, 0x0F), (0xB0, 7), (0xB4, 0xC0), (0xA4, 0x24), (0xA0, 0x3B)):
        ev += ymw(0, r, v)
    ev += ymw(1, 0x28, 0x10) + ymw(60, 0x28, 0)
    path = os.path.join(ROOT, "work", "_t_tone.snd")
    sndlog.write_log(path, sorted(ev, key=lambda e: e[0]), total_frames=120)
    wav = os.path.join(ROOT, "work", "_t_tone.wav")
    sndlog.render(path, wav)
    w = wave.open(wav)
    n = w.getnframes()
    assert abs(n - 120 * 53267 / 59.92) < 200, n                     # frames of 59.92 Hz, partial frames included
    x = np.frombuffer(w.readframes(n), dtype="<i2").reshape(-1, 2)[:, 0].astype(float)[: 50000]
    sp = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    f = np.fft.rfftfreq(len(x), 1.0 / 53267)[int(np.argmax(sp))]
    assert abs(f - 440.1) < 1.0, f                                    # fnum 1083 block 4: 440.1 Hz
    assert np.abs(x).max() > 16000                                    # a full scale single operator


def test_voice_files():
    import struct
    snd = os.path.join(ROOT, "extracted", "psp", "snd")
    if not os.path.exists(os.path.join(snd, "voice.idx")):
        return
    for name in ("voice", "pcm"):
        idx = open(os.path.join(snd, name + ".idx"), "rb").read()
        dat = open(os.path.join(snd, name + ".dat"), "rb").read()
        assert idx[:4] == b"VIX1"
        count = struct.unpack("<I", idx[4:8])[0]
        used = 0
        for i in range(count):
            off, size, env, pan, typ, nseg = struct.unpack("<IIBBBB", idx[8 + 16 * i:8 + 16 * i + 12])
            if not size:
                continue
            used += 1
            p = off
            for _ in range(nseg):
                rate, _z, n = struct.unpack("<HHI", dat[p:p + 8])
                assert 4000 <= rate <= 48000 and n > 0
                p += 8 + n
            assert p == off + size, (name, i)
        assert used > (900 if name == "voice" else 30)


def test_bootmovie():
    path = os.path.join(ROOT, "extracted", "psp", "boot.mov")
    if not os.path.exists(path):
        return
    import vdpview
    d = open(path, "rb").read()
    assert d[:4] == b"BMV1"
    n, _ = struct.unpack("<II", d[4:12])
    p = 12
    vram, cram, vsram, regs = bytearray(0x10000), bytearray(128), bytearray(0x50), bytearray(24)
    shot = None
    for f in range(n):
        if f == 450:
            shot = (bytes(vram), bytes(cram), bytes(vsram), list(regs))
        flags, nb = struct.unpack("<BH", d[p:p + 3])
        p += 3
        for _ in range(nb):
            b = struct.unpack("<H", d[p:p + 2])[0]
            vram[64 * b:64 * b + 64] = d[p + 2:p + 66]
            p += 66
        if flags & 1:
            cram[:] = d[p:p + 128]; p += 128
        if flags & 2:
            vsram[:] = d[p:p + 80]; p += 80
        if flags & 4:
            regs[:] = d[p:p + 24]; p += 24
    assert p == len(d) and n >= 900
    img = vdpview.render(shot[0], shot[1], shot[2], shot[3], layers="ABS")                       # frame 450: the Konami logo, not blank
    assert len(set(img.convert("RGB").getdata())) > 3


def test_camera_and_events():
    """measured against the original in the oracle (work/sweep.py): H15 entry 0 pans (camera speeds, commands 8E / 8F), G0 entry 0 starts two event-engine
    transfers that clear the plane B / A maps ($C800 / $E000), Y15 entry 1 selects 64 x 32 planes (type 8 record)"""
    import animvm
    import dataconv
    df = dataconv.DataFile(os.path.join(FILES, "DATA_H15.BIN"))
    sc = animvm.Scene(df, 0)
    for _ in range(90):
        sc.step()
    assert sc.hs == [0, 0] and sc.vs == [31, 19], (sc.hs, sc.vs)
    df = dataconv.DataFile(os.path.join(FILES, "DATA_G0.BIN"))
    sc = animvm.Scene(df, 0)
    for _ in range(200):
        sc.step()
    assert sorted(d for _, d, _ in sc.vram_patches) == [0xC800, 0xE000], sc.vram_patches
    df = dataconv.DataFile(os.path.join(FILES, "DATA_Y15.BIN"))
    assert dataconv.entry_reg16(df.entries[1]) == 0x01 and dataconv.entry_reg16(df.entries[0]) == 0x10 and dataconv.entry_reg16(df.entries[2]) is None


def test_scene_change_palette():
    """the palette a scene change leaves ($F560 / $F5F6): colours 0-15 survive, $A3 / $AE clear them too, $A4 / $9B skip the clear"""
    import animvm
    full = bytearray(range(256))
    b = bytearray(full)
    animvm.scene_change_palette(b, (0, 0, 0))
    assert b[:0x20] == full[:0x20] and not any(b[0x20:0x80]) and b[0x80:0xA0] == full[0x80:0xA0] and not any(b[0xA0:])
    b = bytearray(full)
    animvm.scene_change_palette(b, (0, 2, 0))
    assert not any(b[:0x80])
    b = bytearray(full)
    animvm.scene_change_palette(b, (1, 0, 0))
    assert b[2:4] == bytes((0x0E, 0xEE)) and not any(b[16:0x80])
    for fl in ((0, 1, 0), (0, 0, 1)):
        b = bytearray(full)
        animvm.scene_change_palette(b, fl)
        assert b == full


def test_gun_gen_current():
    """src/gun_gen.c (the shooting stage module translated to C) is what tools/m68k2c.py makes of SUBCODE.BIN right now; the call-by-call comparison with the
    oracle is work/gun_test.c (see NOTES.md, 'Shooting stages')"""
    out = os.path.join(ROOT, "work", "gun_gen_check.c")
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "m68k2c.py"), out], check=True, capture_output=True, cwd=ROOT)
    assert open(out, "rb").read() == open(os.path.join(ROOT, "src", "gun_gen.c"), "rb").read()


def test_oracle():
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "scdsim.py"), "--frames", "3700"] + PRESS,
                       capture_output=True, text=True, cwd=ROOT)
    assert "LOAD #63 SP06.BIN" in p.stdout, p.stdout[-2000:] + p.stderr[-500:]


def test_palqueue():
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "palq_check.py")], capture_output=True, text=True, cwd=ROOT)
    assert p.returncode == 0 and "0 differ" in p.stdout, p.stdout[-500:] + p.stderr[-500:]


def main():
    tests = [test_lz_h15, test_lz_coverage, test_dataconv, test_gfxpack, test_animvm, test_spops, test_sptext, test_spvm, test_spvm2, test_script_grammar, test_items_pack, test_adpcm, test_snd_chips, test_voice_files, test_bootmovie, test_camera_and_events, test_scene_change_palette, test_gun_gen_current]
    if "--oracle" in sys.argv:
        tests.append(test_oracle)
        tests.append(test_spvm2_check)
        tests.append(test_palqueue)
    bad = 0
    for t in tests:
        try:
            t()
            print("ok  ", t.__name__)
        except Exception as e:  # noqa: BLE001
            bad += 1
            print("FAIL", t.__name__, repr(e)[:300])
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
