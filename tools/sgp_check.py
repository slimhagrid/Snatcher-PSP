"""Run the on-device viewer's self-test in PPSSPP and compare what the GE drew with what the PC converter renders from the disc files.

    python tools/sgp_check.py stage [--all | NAME ...]    copy EBOOT.PBP + .sgp packs to the PPSSPP memory stick and arm the self-test
    python tools/sgp_check.py run [--all | NAME ...]      stage, start PPSSPP, wait for the dump, check, close PPSSPP
    python tools/sgp_check.py check                       compare an existing data/out with the reference
    python tools/sgp_check.py shot PACK ENTRY [TILES SCALE ROW FRAMES OUT.png]   interactive screenshot

NAME is a pack such as DATA_H15 (default: a sample of five packs; --all = all 53).
The reference is computed from the DATA_*.BIN files directly (tools/dataconv.py + snlz.py + vdpview.py), not from the packs, so a
mistake in the pack writer, the C decoder or the C renderer shows up as differing pixels.
Memory stick: $PPSSPP_MEMSTICK or C:/Users/<you>/Documents/PPSSPP.   PPSSPP: $PPSSPP_EXE or PPSSPPWindows64.exe.
"""
import glob
import os
import shutil
import subprocess
import sys
import time

import re

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dataconv  # noqa: E402
import ppsspp_cfg  # noqa: E402
import scenerender  # noqa: E402
import animvm  # noqa: E402

ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "extracted", "psp", "gfx")
EBOOT = os.path.join(ROOT, "dist", "SnatcherPSP", "EBOOT.PBP")
STICK = os.environ.get("PPSSPP_MEMSTICK") or os.path.join(os.path.expanduser("~"), "Documents", "PPSSPP")
GAME = os.path.join(STICK, "PSP", "GAME", "SnatcherPSP")
DATA = os.path.join(GAME, "data")
EXE = os.environ.get("PPSSPP_EXE") or "PPSSPPWindows64.exe"
SAMPLE = ["DATA_H15", "DATA_D2", "DATA_Y07", "DATA_B0", "DATA_Q3"]


def stage(names):
    if not os.path.exists(EBOOT):
        sys.exit("build first: bash tools/build.sh")
    os.makedirs(os.path.join(DATA, "gfx"), exist_ok=True)
    shutil.copy(EBOOT, os.path.join(GAME, "EBOOT.PBP"))
    for f in glob.glob(os.path.join(DATA, "gfx", "*.sgp")):
        os.remove(f)
    shutil.rmtree(os.path.join(DATA, "out"), ignore_errors=True)
    for n in names:
        shutil.copy(os.path.join(SRC, n + ".sgp"), os.path.join(DATA, "gfx", n + ".sgp"))
    open(os.path.join(DATA, "auto"), "w").write("self-test\n")
    vm_flag = os.path.join(DATA, "auto_vm")
    if os.environ.get("SGP_VM"):
        open(vm_flag, "w").write("vm dump\n")
    elif os.path.exists(vm_flag):
        os.remove(vm_flag)
    print("staged %d packs + EBOOT.PBP in %s" % (len(names), GAME))


FRAMES = (12, 40, 120)                   # animation steps the viewer's self-test renders (src/main.c AUTO_FRAMES)


def reference(name):
    """({entry: planes-only still}, {(entry, steps): frame through the scene engine}) rendered from DATA_xx.BIN by the PC tools"""
    df = dataconv.DataFile(os.path.join(dataconv.FILES, name + ".BIN"))
    cache = {}

    def get(fo):
        if fo not in cache:
            cache[fo] = df.chunk(fo)[0]
        return cache[fo]
    still, anim = {}, {}
    crams = dataconv.entry_crams(df)
    inits = dataconv.entry_inits(df)
    for i, ch in enumerate(df.entries):
        img, _ = dataconv.preview(df, ch, get, crams[i][0])
        if img is None:
            continue
        still[i] = np.asarray(img)
        sc = animvm.Scene(df, i, init_cram=inits[i])
        steps = 0
        for fr in FRAMES:
            while steps < fr:
                sc.step()
                steps += 1
            anim[(i, fr)] = np.asarray(scenerender.image_of(df, sc, get))
    return still, anim


def check():
    out = os.path.join(DATA, "out")
    files = sorted(glob.glob(os.path.join(out, "*.rgb")))
    bad, packs, refs = [], set(), {}
    for f in files:
        base = os.path.basename(f)[:-4]
        m = re.match(r"(.+)_(\d+)_f(\d+)$", base)
        if m:
            stem, k, fr = m.group(1), int(m.group(2)), int(m.group(3))
        else:
            stem, k = base.rsplit("_", 1)
            k, fr = int(k), None
        if stem not in refs:
            refs[stem] = reference(stem)
        want = refs[stem][0].get(k) if fr is None else refs[stem][1].get((k, fr))
        got = np.frombuffer(open(f, "rb").read(), np.uint8)
        if want is None:
            bad.append((base, "the PC converter shows no picture for this entry"))
            continue
        if got.size != want.size:
            bad.append((base, "size %d, expected %d" % (got.size, want.size)))
            continue
        got = got.reshape(want.shape)
        diff = np.any(got != want, axis=2)
        if diff.any():
            ys, xs = np.nonzero(diff)
            bad.append((base, "%d of %d pixels differ, first at x=%d y=%d: got %s want %s" % (diff.sum(), diff.size, xs[0], ys[0], got[ys[0], xs[0]], want[ys[0], xs[0]])))
        packs.add(stem)
    missing = sum(1 for s, (st, an) in refs.items() for k in st if not os.path.exists(os.path.join(out, "%s_%d.rgb" % (s, k)))) \
        + sum(1 for s, (st, an) in refs.items() for (k, fr) in an if not os.path.exists(os.path.join(out, "%s_%d_f%d.rgb" % (s, k, fr))))
    done = os.path.exists(os.path.join(out, "done.txt"))
    print("%d frames from %d packs compared; %d wrong; %d expected frames missing; viewer finished: %s" %
          (len(files), len(packs), len(bad), missing, "yes (" + open(os.path.join(out, "done.txt")).read().strip() + ")" if done else "NO"))
    for b, why in bad[:15]:
        print("  FAIL", b, why)
    return not bad and done and files and not missing


def run(names):
    stage(names)
    proc = subprocess.Popen([EXE, os.path.join(GAME, "EBOOT.PBP")])
    done = os.path.join(DATA, "out", "done.txt")
    t0 = time.time()
    try:
        while not os.path.exists(done) and time.time() - t0 < 900:
            time.sleep(1)
        time.sleep(1)
    finally:
        proc.terminate()
    print("PPSSPP ran %.0f s" % (time.time() - t0))
    return check()


def shot(args):
    """shot PACK ENTRY [TILES SCALE ROW OUT.png]: start the viewer interactively in that state and save a screenshot of the PPSSPP window"""
    import ctypes
    from ctypes import wintypes
    from PIL import ImageGrab
    pack, entry = args[0], int(args[1])
    tiles, scale, row, pre = (int(x) for x in (args[2:6] + ["0", "0", "0", "0"][len(args[2:6]):]))
    out = args[6] if len(args) > 6 else os.path.join(ROOT, "work", "viewer_%s_%d.png" % (pack, entry))
    stage([pack])
    os.remove(os.path.join(DATA, "auto"))
    open(os.path.join(DATA, "start.txt"), "w").write("%s %d %d %d %d\n" % (pack, entry, tiles, scale, row))
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        pass
    u32 = ctypes.windll.user32
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    proc = subprocess.Popen([EXE, os.path.join(GAME, "EBOOT.PBP")])
    time.sleep(8)
    found = []
    cb = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(lambda h, _: (found.append(h) if _pid(h) == proc.pid and ctypes.windll.user32.IsWindowVisible(h) else None) or True)

    def _pid(h):
        p = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        return p.value
    ctypes.windll.user32.EnumWindows(cb, 0)
    try:
        best = None
        for h in found:
            r = wintypes.RECT()
            ctypes.windll.user32.GetWindowRect(h, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            if best is None or area > best[0]:
                best = (area, (r.left, r.top, r.right, r.bottom))
        if not best:
            sys.exit("no PPSSPP window found")
        ImageGrab.grab(bbox=best[1], all_screens=True).save(out)
        print("saved", out, best[1])
    finally:
        proc.terminate()
        os.remove(os.path.join(DATA, "start.txt"))


def vm_compare():
    """compare the device's sprite table / scroll / CRAM after 40 steps (data/out/*_vm.txt) with tools/animvm.py"""
    out = os.path.join(DATA, "out")
    bad = n = 0
    dfs = {}
    for f in sorted(glob.glob(os.path.join(out, "*_vm.txt"))):
        base = os.path.basename(f)[:-7]
        stem, k = base.rsplit("_", 1)
        df = dfs.setdefault(stem, dataconv.DataFile(os.path.join(dataconv.FILES, stem + ".BIN")))
        sc = animvm.Scene(df, int(k), init_cram=dataconv.entry_inits(df)[int(k)])
        for _ in range(40):
            sc.step()
        sat = sc.sat()
        want = [sc.hs[0], sc.hs[1], sc.vs[0], sc.vs[1]]
        got = open(f).read().split()
        gv = [int(x) for x in got[:4]]
        gc = bytes.fromhex(got[4])
        gs = b"".join(bytes.fromhex(x) for x in got[5:])
        n += 1
        if gv != want or gs != sat or gc != sc.cram_shown:
            bad += 1
            if bad <= 8:
                print("VM DIFF", base, "scroll got", gv, "want", want, "sprites got", len(gs) // 8, "want", len(sat) // 8, "cram equal", gc == sc.cram_shown)
    print(n, "VM dumps compared;", bad, "differ")


def main():
    a = sys.argv[1:]
    if a and a[0] == "vm":
        return vm_compare()
    if a and a[0] == "shot":
        return shot(a[1:])
    if not a:
        sys.exit(__doc__)
    if "--all" in a:
        names = sorted(os.path.basename(p)[:-4] for p in glob.glob(os.path.join(SRC, "*.sgp")))
    else:
        names = [x for x in a[1:] if not x.startswith("--")] or SAMPLE
    if a[0] == "stage":
        stage(names)
    elif a[0] == "check":
        sys.exit(0 if check() else 1)
    elif a[0] == "run":
        with ppsspp_cfg.software_renderer():              # the dumps need PPSSPP's software renderer; the user's setting is put back afterwards
            try:
                ok = run(names)
            finally:                                      # the test flags must not stay behind: the game would start in the viewer's self-test
                for flag in ("auto", "auto_vm", "viewer"):
                    fp = os.path.join(os.path.expanduser("~"), "Documents", "PPSSPP", "PSP", "GAME", "SnatcherPSP", "data", flag)
                    if os.path.exists(fp):
                        os.remove(fp)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
