"""Headless run of the game engine in PPSSPP: stage the build and the converted data, run N frames with the CROSS button pressed periodically,
and convert the dumped frames to PNG (work/game_out/) plus a contact sheet.

    python tools/game_check.py FRAMES DUMP_EVERY [PRESS_EVERY] [--start]   e.g.  python tools/game_check.py 1800 60 40 --start   (--start skips title + cinematic)
    python tools/game_check.py shot FRAMES                           interactive start, screenshot of the PPSSPP window after FRAMES / 60 s

Environment: ITEM_TEST="entry pos"  shows an item picture (queue command $15) at frame 100;  AUDIO=1  real audio (the CD clock then follows the audio thread; the
default runs silent with the frame-count clock);  SAVE_AT=N  saves slot 1 at game frame N (then run again without --start: the title offers CONTINUE);  AUDIO_TEST="60 m 0x40;600 v 77"  plays sounds at game frames (m music, s sfx, v voice, p pcm sound, c CD track),
implies AUDIO=1 and copies the first 40 s of the mix (raw stereo s16, 44.1 kHz) to work/audio_dump.raw.
"""
import glob
import os
import shutil
import subprocess
import sys
import time

import numpy as np
from PIL import Image

import ppsspp_cfg

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
ROOT = os.path.dirname(HERE)
EBOOT = os.path.join(ROOT, "dist", "SnatcherPSP", "EBOOT.PBP")
STICK = os.environ.get("PPSSPP_MEMSTICK") or os.path.join(os.path.expanduser("~"), "Documents", "PPSSPP")
GAME = os.path.join(STICK, "PSP", "GAME", "SnatcherPSP")
DATA = os.path.join(GAME, "data")
EXE = os.environ.get("PPSSPP_EXE") or "PPSSPPWindows64.exe"
OUT = os.path.join(ROOT, "work", "game_out")


def stage():
    os.makedirs(DATA, exist_ok=True)
    shutil.copy(EBOOT, os.path.join(GAME, "EBOOT.PBP"))
    src = os.path.join(ROOT, "extracted", "psp")
    for dirpath, _, files in os.walk(src):
        rel = os.path.relpath(dirpath, src)
        os.makedirs(os.path.join(DATA, rel), exist_ok=True)
        for f in files:
            s, d = os.path.join(dirpath, f), os.path.join(DATA, rel, f)
            if not os.path.exists(d) or os.path.getmtime(s) > os.path.getmtime(d) or os.path.getsize(s) != os.path.getsize(d):
                shutil.copy(s, d)
    shutil.rmtree(os.path.join(DATA, "out"), ignore_errors=True)
    for f in ("auto_game", "viewer", "auto", "auto_vm", "start_game", "item_test", "no_audio", "audio_test", "audio_dump", "save_at", "gun_test", "walk", "ending_test", "cine_log"):
        p = os.path.join(DATA, f)
        if os.path.exists(p):
            os.remove(p)


def run(frames, dump_every, press_every, skip_start=False):
    stage()
    if skip_start:
        open(os.path.join(DATA, "start_game"), "w").write("go")
    if os.environ.get("AUDIO_TEST"):                      # lines "FRAME KIND ID" (m music, s sfx, v voice, p pcm, c cd): plays them and dumps the mix to work/game_out/audio.raw
        open(os.path.join(DATA, "audio_test"), "w").write(os.environ["AUDIO_TEST"].replace(";", chr(10)))
        open(os.path.join(DATA, "audio_dump"), "w").write("1")
        os.environ["AUDIO"] = "1"
    if not os.environ.get("AUDIO"):                       # AUDIO=1: real audio (the CD clock then follows the audio thread, which runs in wall-clock time)
        open(os.path.join(DATA, "no_audio"), "w").write("1")
    if os.environ.get("SAVE_AT"):                         # frame number: save the interpreter state to slot 1 then (the slot file stays on the memory stick: PPSSPP/PSP/GAME/SnatcherPSP/saves)
        open(os.path.join(DATA, "save_at"), "w").write(os.environ["SAVE_AT"])
    if os.environ.get("GUN_TEST"):                        # "FILE PC DATA_xx.BIN ENTRY": start at that script statement and shoot with an autoplayer, e.g. "63 0x16f9 DATA_H06.BIN 0"
        open(os.path.join(DATA, "gun_test"), "w").write(os.environ["GUN_TEST"])
    if os.environ.get("WALK"):                            # max game frames: unattended playthrough (use with --start); the log is copied to work/walk.log; TURBO=n game frames per display frame; TIMEOUT=seconds
        open(os.path.join(DATA, "walk"), "w").write(os.environ["WALK"])
    if os.environ.get("CINE_LOG"):                        # any value: the opening cinematics log their scene changes to data/cine.log (copied to work/cine_port.log)
        open(os.path.join(DATA, "cine_log"), "w").write("1")
    if os.environ.get("ENDING_TEST"):                     # any value: start the ending sequence (DATA_Y16) at once
        open(os.path.join(DATA, "ending_test"), "w").write("go")
    if os.environ.get("ITEM_TEST"):                       # "entry pos": show an item picture at frame 100
        open(os.path.join(DATA, "item_test"), "w").write(os.environ["ITEM_TEST"])
    open(os.path.join(DATA, "auto_game"), "w").write("%d %d %d %s\n" % (frames, dump_every, press_every, os.environ.get("TURBO", "1")))
    proc = subprocess.Popen([EXE, os.path.join(GAME, "EBOOT.PBP")])
    done = os.path.join(DATA, "out", "game_done.txt")
    t0 = time.time()
    try:
        while not os.path.exists(done) and time.time() - t0 < float(os.environ.get("TIMEOUT", 1200)):
            time.sleep(1)
        time.sleep(1)
    finally:
        proc.terminate()
        for flag in ("auto_game", "start_game", "item_test", "no_audio", "audio_test", "audio_dump", "save_at", "gun_test", "walk", "ending_test", "cine_log"):
            p = os.path.join(DATA, flag)                  # the test flags must never stay behind: the same folder is the real install, and the game would start in test mode
            if os.path.exists(p):
                os.remove(p)
    print("PPSSPP ran %.0f s" % (time.time() - t0))
    if os.path.exists(done):
        print(open(done).read().strip())
    raw = os.path.join(DATA, "out", "audio.raw")
    if os.path.exists(raw):
        shutil.copy(raw, os.path.join(ROOT, "work", "audio_dump.raw"))
    cl = os.path.join(DATA, "cine.log")
    if os.path.exists(cl):
        shutil.copy(cl, os.path.join(ROOT, "work", "cine_port.log"))
        os.remove(cl)
    wl = os.path.join(DATA, "out", "walk.log")
    if os.path.exists(wl):
        shutil.copy(wl, os.path.join(ROOT, "work", "walk.log"))
    for flag in ("item_test", "no_audio", "audio_test", "audio_dump", "save_at", "gun_test", "walk", "ending_test", "cine_log"):
        if os.path.exists(os.path.join(DATA, flag)):
            os.remove(os.path.join(DATA, flag))
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT, exist_ok=True)
    files = sorted(glob.glob(os.path.join(DATA, "out", "game_*.rgb")))
    ims = []
    for f in files:
        a = np.frombuffer(open(f, "rb").read(), np.uint8)
        if a.size != 256 * 224 * 3:
            continue
        im = Image.fromarray(a.reshape(224, 256, 3))
        name = os.path.basename(f)[:-4]
        im.save(os.path.join(OUT, name + ".png"))
        ims.append((name, im))
    print(len(ims), "frames dumped to", OUT)
    if ims:
        cols = 4
        rows = (len(ims) + cols - 1) // cols
        sheet = Image.new("RGB", (256 * cols, 224 * rows))
        for i, (_, im) in enumerate(ims):
            sheet.paste(im, ((i % cols) * 256, (i // cols) * 224))
        sheet.save(os.path.join(OUT, "sheet.png"))
        print("sheet:", os.path.join(OUT, "sheet.png"), [n[5:] for n, _ in ims])


def main():
    a = sys.argv[1:]
    if len(a) < 2:
        sys.exit(__doc__)
    skip = "--start" in a
    a = [x for x in a if x != "--start"]
    with ppsspp_cfg.software_renderer():              # the frame dumps need PPSSPP's software renderer; the user's setting is put back afterwards
        run(int(a[0]), int(a[1]), int(a[2]) if len(a) > 2 else 0, skip)


if __name__ == "__main__":
    main()
