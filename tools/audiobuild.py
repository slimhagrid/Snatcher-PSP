"""Captures (tools/audiocap.py: work/snd/cap_XX.pkl) -> PSP sound logs extracted/psp/snd/XX.snd, kit.bin (the PCM chip RAM the logs start from) and prio.bin.

    python tools/audiobuild.py
"""
import glob
import os
import pickle
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import sndlog  # noqa: E402

SRC = os.path.join(ROOT, "work", "snd")
OUT = os.path.join(ROOT, "extracted", "psp", "snd")


def build_sfx_log(cap, path):
    ev = sndlog.events_from_capture(cap, cap["t0"])
    if not ev:
        return "silent"
    last = ev[-1][0]
    loop = sndlog.find_note_loop(sndlog.keyons(cap, cap["t0"]), min_period_frames=20)
    if loop:
        kons = sndlog.keyons(cap, cap["t0"])
        i0, k = loop
        s_frame = kons[i0][0]
        periods = max(1, (len(kons) - 1 - i0) // k)
        end_frame = kons[i0 + k * periods][0] if i0 + k * periods < len(kons) else kons[-1][0]
        p = max(1, round((end_frame - s_frame) / periods))
        total = s_frame + p
        body = [e for e in ev if e[0] < total]
        loop_event = next((i for i, e in enumerate(body) if e[0] >= s_frame), len(body))
        sndlog.write_log(path, body, total_frames=total, loop_event=loop_event, loop_frame=s_frame)
        return "loop start %d period %d, %d events" % (s_frame, p, len(body))
    sndlog.write_log(path, ev, total_frames=last + 30)
    return "once, %d frames, %d events" % (last + 30, len(ev))


def priorities():
    ip = open(os.path.join(ROOT, "extracted", "disc", "system_area.bin"), "rb").read()[0x800:0x6800]
    tab = 0xFF6142 - 0xFF0600
    return bytes(ip[tab + 8 * i + 3] for i in range(128))


def main():
    os.makedirs(OUT, exist_ok=True)
    lines = []
    for p in sorted(glob.glob(os.path.join(SRC, "cap_*.pkl"))):
        ident = int(os.path.basename(p)[4:6], 16)
        cap = pickle.load(open(p, "rb"))
        out = os.path.join(OUT, "%02x.snd" % ident)
        info = sndlog.build_music_log(cap, out) if ident >= 0x3F else build_sfx_log(cap, out)
        lines.append("%02x %s" % (ident, info))
        print(lines[-1])
    shutil.copy(os.path.join(SRC, "kit.bin"), os.path.join(OUT, "kit.bin"))
    open(os.path.join(OUT, "prio.bin"), "wb").write(priorities())
    open(os.path.join(SRC, "index.txt"), "w").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
