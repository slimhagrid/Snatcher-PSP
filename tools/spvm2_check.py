"""Check tools/spvm2.py against the original interpreter running in the oracle (tools/scdsim.py).

The oracle boots the game to the start of SP06, then the real SUBCODE interpreter runs the script.  The command dispatcher is bypassed: after every
statement the harness reads the queue ($9940 ... a5), loads script files itself when the queue asks for one, answers the menu with a scripted
choice (an option index or "cancel") and lets the interpreter go on.  After every statement the model gets the same choice and must agree on
the queued commands, the next statement offset, the options, the journal, the stacks and all variables.

    python tools/spvm2_check.py [STATEMENTS] [SEED]
"""
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scdsim as S  # noqa: E402
import spvm2  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn import m68k_const as M  # noqa: E402

ROOT = os.path.dirname(HERE)


def lst(prg, a):
    cnt = prg[a + 1]
    return [(prg[a + 2 + 2 * i] << 8) | prg[a + 3 + 2 * i] for i in range(cnt)]


def main():
    nstat = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    s = S.System(quiet=True)
    a = open(os.path.join(ROOT, "work", "press2.txt")).read().split()
    for i, t in enumerate(a):
        if t == "--press":
            n, f0, f1 = a[i + 1].split(":")
            s.presses.append((n, int(f0), int(f1)))
    uc = s.sub
    prg = s.prg_m
    files = spvm2.load_files()
    rng = random.Random(seed)
    rstream = random.Random(seed + 1000)

    state = {"wait": True, "stat": 0, "mismatch": 0, "model": None, "cur": None, "rand_log": []}
    log = []

    def rd_w(addr):
        return (prg[addr] << 8) | prg[addr + 1]

    # both sides draw from `rnd_pick`: the oracle at $FD8C, the model in h_randomof; the model runs after the oracle so its draws must be
    # served from the oracle's recorded values
    oracle_draws = []
    model = None

    def h_rand2(uc, addr, size, ud):
        d4 = uc.reg_read(M.UC_M68K_REG_D4) & 0xFFFF
        v = rstream.randrange(1, d4 + 1) if d4 else 1
        oracle_draws.append(v)
        uc.reg_write(M.UC_M68K_REG_D0, v)
        a7 = uc.reg_read(M.UC_M68K_REG_A7)
        ret = struct.unpack(">I", bytes(uc.mem_read(a7, 4)))[0]
        uc.reg_write(M.UC_M68K_REG_A7, a7 + 4)
        uc.reg_write(M.UC_M68K_REG_PC, ret)
    rng_obj = type("R", (), {"randrange": staticmethod(lambda lo, hi: oracle_draws.pop(0))})()

    result = {"stat": 0, "bad": 0}
    ring_ref = [[]]
    pend = {"words": None, "pc_before": None}

    def read_queue():
        a5 = uc.reg_read(M.UC_M68K_REG_A5) & 0xFFFFFF
        n = (a5 - 0x9940) // 2
        return [rd_w(0x9940 + 2 * i) for i in range(n)]

    def compare(tag, got, want):
        if got != want:
            result["bad"] += 1
            if result["bad"] <= 12:
                print("MISMATCH", tag, "stmt", result["stat"], "\n   oracle:", got, "\n   model :", want)
            return False
        return True

    otrace = []

    def h_disp_all(uc, addr, size, ud):
        a3 = uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF
        otrace.append((a3, prg[0x1A800 + a3]))

    def h_clear_trace(uc, addr, size, ud):
        del otrace[:]

    def h_post(uc, addr, size, ud):
        """$16818: the statement has run; the dispatcher would now execute the queue"""
        if model is None:
            return
        words = read_queue()
        pend["words"] = words
        pend["pc_before"] = (rd_w(0x980C), rd_w(0x9800), list(lst(prg, 0x9892)))
        # load the SP file the way the dispatcher's $11 command does
        i = 0
        cmds = spvm2.split([w for w in words])
        for c in cmds:
            if c[0] == 0x11 and c[1] == 1:
                idx = c[3]
                data = files["SP%02d.BIN" % (idx - 57)]
                prg[0x1A800:0x1A800 + len(data)] = data
        # model: same statement
        mw = model.run_statement()
        if otrace != model.tr:
            result["bad"] += 1
            k = next((i for i in range(min(len(otrace), len(model.tr))) if otrace[i] != model.tr[i]), min(len(otrace), len(model.tr)))
            print("TRACE DIVERGES at dispatch", k, "of", len(otrace), "/", len(model.tr), "statement", result["stat"], "journal", lst(prg, 0x9892))
            print("   oracle:", " ".join("%x:%02x" % t for t in otrace[max(0, k - 30):k + 8]))
            print("   model :", " ".join("%x:%02x" % t for t in model.tr[max(0, k - 30):k + 8]))
        compare("queue", words, mw)
        # skip the wait loop
        uc.reg_write(M.UC_M68K_REG_PC, 0x16840)

    def h_menu(uc, addr, size, ud):
        """$16850: options exist: pick one"""
        if model is None:
            return
        opts = lst(prg, 0x9852)
        mo = model.end_statement()
        compare("options", opts, mo)
        compare("pc", rd_w(0x9800), model.pc)
        compare("journal", lst(prg, 0x9892), model.journal.a)
        jl = len(model.journal)
        # choice: mostly a menu entry, sometimes cancel
        if jl > 0 and rng.random() < 0.15:
            prg[0x79F4] = 0x80
            model.cancel()
        else:
            k = rng.randrange(len(opts))
            prg[0x79F4] = k + 1
            model.select(k)
        uc.reg_write(M.UC_M68K_REG_PC, 0x168CA)
        result["stat"] += 1
        sync_check()

    def h_noopt(uc, addr, size, ud):
        """$16922: the statement left no options"""
        if model is None:
            return
        mo = model.end_statement()
        compare("no options", [], mo)
        compare("pc", rd_w(0x9800), model.pc)
        compare("journal", lst(prg, 0x9892), model.journal.a)
        model.settle()
        result["stat"] += 1
        # state compare happens at the next statement start (after the original's own bookkeeping)

    def sync_check():
        pass

    def h_start_stmt(uc, addr, size, ud):
        """$16870: a statement is about to run: compare the whole state"""
        nonlocal model
        if model is None:
            model = spvm2.Interp(files, rd_w(0x980C), seed=1)
            model.pc = rd_w(0x9800)
            model.cur_scene = rd_w(0x980A)
            model.rng = rng_obj
            print("script engine running at frame", s.frame, "file", rd_w(0x980C), "statement", hex(rd_w(0x9800)))
        mem = bytes(prg[0x9C60:0x9C60 + 0x400])
        if mem != bytes(model.mem[:0x400]):
            diffs = [i for i in range(0x400) if mem[i] != model.mem[i]]
            result["bad"] += 1
            if result["bad"] <= 12:
                print("MISMATCH variables stmt", result["stat"], "previous statement (file, pc, journal)", pend["pc_before"], "bytes", [(hex(0x9C60 + i), mem[i], model.mem[i]) for i in diffs[:8]])
        compare("journal@start", lst(prg, 0x9892), model.journal.a)
        compare("topic", lst(prg, 0x9840), model.topic.a)
        compare("hist", lst(prg, 0x98D8), model.hist.a)
        compare("calls", lst(prg, 0x98E0), model.calls.a)
        compare("filestack", lst(prg, 0x98B2), model.filestk.a)
        compare("pc@start", rd_w(0x9800), model.pc)

    def safe(fn):
        def g(*args):
            try:
                fn(*args)
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                result["bad"] += 1000
                result["stat"] = nstat
                args[0].emu_stop()
        return g
    if os.environ.get("WATCH"):
        from unicorn import UC_HOOK_MEM_WRITE
        wa = int(os.environ["WATCH"], 16)

        def h_w(uc, access, address, size, value, ud):
            a3 = uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF
            print("  last dispatches:", " ".join("%x:%02x" % (x, y) for x, y, z in ring_ref[0][-30:]))
            a7 = uc.reg_read(M.UC_M68K_REG_A7)
            print("  stack", [hex(struct.unpack(">I", bytes(uc.mem_read(a7 + 4 * i, 4)))[0]) for i in range(6)], "d7", hex(uc.reg_read(M.UC_M68K_REG_D7)), "a4", hex(uc.reg_read(M.UC_M68K_REG_A4) & 0xFFFF), "d5", hex(uc.reg_read(M.UC_M68K_REG_D5)))
            print("WRITE", hex(address), size, hex(value), "pc", hex(uc.reg_read(M.UC_M68K_REG_PC)), "stmt", result["stat"], "a3", hex(a3), "node", bytes(prg[0x1A800 + a3:0x1A800 + a3 + 8]).hex(), "d0", hex(uc.reg_read(M.UC_M68K_REG_D0) & 0xFFFF), "file", rd_w(0x980C), "9800", hex(rd_w(0x9800)))
        uc.hook_add(UC_HOOK_MEM_WRITE, h_w, begin=wa, end=wa + 1)
        ring = []

        def h_disp(uc, addr, size, ud):
            a3 = uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF
            ring.append((a3, prg[0x1A800 + a3], result["stat"]))
            del ring[:-60]
        uc.hook_add(UC_HOOK_CODE, h_disp, begin=0x16974, end=0x16974)

        def h_if(uc, addr, size, ud):
            a3 = uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF
            if a3 == 0xB0B:
                print("IF at b0b: d1", uc.reg_read(M.UC_M68K_REG_D1) & 0xFF, "d2", uc.reg_read(M.UC_M68K_REG_D2) & 0xFF, "d0", hex(uc.reg_read(M.UC_M68K_REG_D0)), "a4", hex(uc.reg_read(M.UC_M68K_REG_A4) & 0xFFFF))
        uc.hook_add(UC_HOOK_CODE, h_if, begin=0x16e58, end=0x16e58)
        tr = {"on": 0}

        def h_t(uc, addr, size, ud):
            if tr["on"] > 0:
                tr["on"] -= 1
                print("   pc %x a3 %x a4 %x d0 %x d5 %x" % (addr, uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF, uc.reg_read(M.UC_M68K_REG_A4) & 0xFFFF, uc.reg_read(M.UC_M68K_REG_D0) & 0xFFFF, uc.reg_read(M.UC_M68K_REG_D5) & 0xFFFF))
        uc.hook_add(UC_HOOK_CODE, h_t, begin=0x16000, end=0x17800)

        def h_e(uc, addr, size, ud):
            a6 = uc.reg_read(M.UC_M68K_REG_A6) & 0xFFFF
            if result["stat"] == 121:
                print("   el pc %x a4 %x [a6] %02x d0 %x" % (addr, uc.reg_read(M.UC_M68K_REG_A4) & 0xFFFF, prg[a6], uc.reg_read(M.UC_M68K_REG_D0) & 0xFFFF))
        for ad in (0x16c32, 0x16c3a, 0x16c84, 0x16c88, 0x16c58, 0x16c66, 0x16c7c):
            uc.hook_add(UC_HOOK_CODE, h_e, begin=ad, end=ad)

        def h_b0c(uc, addr, size, ud):
            if (uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF) == 0xB0C and not tr.get("b0c"):
                tr["b0c"] = 1
                a7 = uc.reg_read(M.UC_M68K_REG_A7)
                a6 = uc.reg_read(M.UC_M68K_REG_A6) & 0xFFFF
                print("DISPATCH b0c: ret", [hex(struct.unpack(">I", bytes(uc.mem_read(a7 + 4 * i, 4)))[0]) for i in range(8)], "a6", hex(a6), bytes(prg[a6:a6 + 16]).hex(" "), "a4", hex(uc.reg_read(M.UC_M68K_REG_A4) & 0xFFFF))
        uc.hook_add(UC_HOOK_CODE, h_b0c, begin=0x16974, end=0x16974)

        def h_eval(uc, addr, size, ud):
            if (uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF) == 0xB0C and result["stat"] == 121:
                print("EVAL at b0c: d0", hex(uc.reg_read(M.UC_M68K_REG_D0)), "d1", hex(uc.reg_read(M.UC_M68K_REG_D1)), "bytes", bytes(prg[0x1A800 + 0xB0B:0x1A800 + 0xB12]).hex(), "journal", lst(prg, 0x9892), "9800", hex(rd_w(0x9800)))
        uc.hook_add(UC_HOOK_CODE, h_eval, begin=0x16aca, end=0x16aca)

        def h_jmp(uc, addr, size, ud):
            a3 = uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF
            if result["stat"] == 121 and a3 == 0xB0B:
                tr["on"] = 90
            if result["stat"] == 121:
                print("JMP a3 %x op %02x handler %x" % (a3, prg[0x1A800 + a3], 0x15400 + (uc.reg_read(M.UC_M68K_REG_D0) & 0xFFFF)))
        uc.hook_add(UC_HOOK_CODE, h_jmp, begin=0x16980, end=0x16980)

        def h_cc(uc, addr, size, ud):
            if result["stat"] == 121 and (uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF) == 0xB0C:
                print("CMP at %x: d0 %08x sr %04x" % (addr, uc.reg_read(M.UC_M68K_REG_D0), uc.reg_read(M.UC_M68K_REG_SR)))
        for ad in (0x16ace, 0x16ad6, 0x16ad8):
            uc.hook_add(UC_HOOK_CODE, h_cc, begin=ad, end=ad)

        def h_if2(uc, addr, size, ud):
            if (uc.reg_read(M.UC_M68K_REG_A3) & 0xFFFF) == 0xB0B and tr.get("done") is None:
                tr["log"] = 1
                tr["done"] = 1
        uc.hook_add(UC_HOOK_CODE, h_if2, begin=0x16e52, end=0x16e52)
        ring_ref[0] = ring
    uc.hook_add(UC_HOOK_CODE, h_disp_all, begin=0x16974, end=0x16974)
    uc.hook_add(UC_HOOK_CODE, h_clear_trace, begin=0x16870, end=0x16870)
    for fn, ad in ((h_start_stmt, 0x16870), (h_post, 0x16818), (h_menu, 0x16850), (h_noopt, 0x16922), (h_rand2, 0xFD8C)):
        uc.hook_add(UC_HOOK_CODE, safe(fn), begin=ad, end=ad)
    for _ in range(4000):
        s.run_more(50, chunk=int(os.environ.get("CHUNK", "1500")))
        if result["stat"] >= nstat:
            break
    print("%d statements compared, %d mismatches, final file %d statement %#x" % (result["stat"], result["bad"], rd_w(0x980C), rd_w(0x9800)))
    sys.exit(1 if result["bad"] else 0)


if __name__ == "__main__":
    main()
