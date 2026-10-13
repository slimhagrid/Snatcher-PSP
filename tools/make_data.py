"""Convert your own copy of Snatcher (Sega CD) into the data files the PSP port reads, and generate the few source files that are derived from the game's code.

    python tools/make_data.py "path/to/Snatcher (USA).cue"          everything (about 2 hours, most of it the sound capture)
    python tools/make_data.py CUE --skip-sound-capture               without the FM / PSG sound capture (quick test: the game then has no music / effects)
    python tools/make_data.py CUE --only audio                       only the steps whose name contains "audio"
    python tools/make_data.py --list                                 list the steps

Nothing of the game is shipped with this repository: every file written here comes from the disc image you give it.
  extracted/            the disc taken apart (files, CD audio as WAV)           - git-ignored, never publish it
  extracted/psp/        the converted game data (becomes SnatcherPSP/data/)     - git-ignored, never publish it
  src/spvm_table.h, src/gun_gen.c, src/fx_gen.c   code generated from the game's own program code - git-ignored, never publish them
  work/                 intermediate files (sound capture, scene graph)         - git-ignored

Needs Python 3.9+ with numpy, pillow, unicorn (2.x) and capstone (pip install -r requirements.txt) and gcc (on Windows: inside WSL, see README).
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def py(script, *args):
    return [sys.executable, os.path.join(HERE, script)] + list(args)


def steps(cue):
    return [
        ("extract the disc (files, CD audio)", py("extract_disc.py", cue), False),
        ("script opcode table -> src/spvm_table.h", py("gen_optable.py"), False),
        ("translate the shooting-stage code -> src/gun_gen.c", py("m68k2c.py", os.path.join("src", "gun_gen.c")), False),
        ("translate the scroll-effect code -> src/fx_gen.c", py("m68k2c_main.py", os.path.join("src", "fx_gen.c")), False),
        ("scripts, file table, font, speaker names", py("gamedata.py"), False),
        ("scene graph (random walks of every script)", py("scene_graph.py", "40"), False),
        ("palette inheritance between scenes", py("palflow.py"), False),
        ("scene packs (graphics, animation scripts)", py("gfxpack.py"), False),
        ("voice clips and PCM sounds", py("voiceconv.py"), False),
        ("CD audio -> ADPCM streams (audio)", py("audioconv.py"), False),
        ("sound capture: run the original sound drivers (slow, about 1.5 hours)", py("audiocap.py"), True),
        ("sound logs for the PSP", py("audiobuild.py"), True),
        ("start-up screens movie", py("bootmovie.py"), False),
    ]


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = [a for a in sys.argv[1:] if a.startswith("--")]
    only = None
    if "--only" in flags:
        only = args.pop().lower()
    if "--list" in flags:
        for i, (name, _, slow) in enumerate(steps("CUE")):
            print("%2d  %s" % (i + 1, name))
        return 0
    cue = args[0] if args else os.path.join(ROOT, "Snatcher (USA)", "Snatcher (USA).cue")
    if not os.path.exists(cue):
        print("disc image not found: %s\nusage: python tools/make_data.py \"path/to/Snatcher (USA).cue\"" % cue)
        return 1
    cue = os.path.abspath(cue)
    t_all = time.time()
    for name, cmd, sound in steps(cue):
        if only and only not in name.lower():
            continue
        if sound and "--skip-sound-capture" in flags:
            print("skipped: %s" % name)
            continue
        print("\n=== %s" % name, flush=True)
        t0 = time.time()
        r = subprocess.run(cmd, cwd=ROOT)
        if r.returncode != 0:
            print("FAILED (%d): %s" % (r.returncode, " ".join(cmd)))
            return r.returncode
        print("    done in %.0f s" % (time.time() - t0), flush=True)
    print("\nall steps done in %.0f minutes. Next: bash tools/build.sh" % ((time.time() - t_all) / 60))
    return 0


if __name__ == "__main__":
    sys.exit(main())
