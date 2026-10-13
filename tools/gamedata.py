"""Stage the data the game engine (src/game.c) reads next to the scene packs: extracted/psp/

    script/SP00.BIN ... SP38.BIN     the script files, unchanged (the engine's interpreter works on the original bytes)
    files.txt                        the game's file table: one name per line, line number = file index (0 = DATA_A0.BIN ... 96 = SUBCODE.BIN)
    font.bin                         the dialogue font (tools/fontpack.py)
    speakers.txt                     speaker names (SUBCODE $1339F): line k is the name of speaker id k + 2

    python tools/gamedata.py
"""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fontpack  # noqa: E402
import spdis  # noqa: E402

ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "extracted", "disc", "files")
OUT = os.path.join(ROOT, "extracted", "psp")
SEP = bytes([0xFF, 0x32])                  # each name is stored as $FF '2' (a length limit) followed by the text


def main():
    os.makedirs(os.path.join(OUT, "script"), exist_ok=True)
    n = 0
    for i in range(39):
        shutil.copyfile(os.path.join(FILES, "SP%02d.BIN" % i), os.path.join(OUT, "script", "SP%02d.BIN" % i))
        n += 1
    names = spdis.NAMES
    open(os.path.join(OUT, "files.txt"), "w", newline="\n").write("\n".join(names) + "\n")
    fontpack.main()
    sub = open(os.path.join(FILES, "SUBCODE.BIN"), "rb").read()
    blob = sub[sub.index(b"Metal Gear"):sub.index(b"Random") + 6]
    speakers = [x.decode("latin1") for x in blob.split(SEP)]
    open(os.path.join(OUT, "speakers.txt"), "w", newline="\n").write("\n".join(speakers) + "\n")
    print("staged %d scripts, %d file names, %d speakers, font in %s" % (n, len(names), len(speakers), OUT))


if __name__ == "__main__":
    main()
