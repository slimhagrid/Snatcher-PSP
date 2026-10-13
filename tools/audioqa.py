"""Render every sound log (extracted/psp/snd/XX.snd) with the host renderer and print level statistics: peak, rms, clipped samples, dominant pitch.

    python tools/audioqa.py [ID ...]
"""
import glob
import os
import subprocess
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import sndlog  # noqa: E402

SND = os.path.join(ROOT, "extracted", "psp", "snd")
TMP = os.path.join(ROOT, "work", "qa")


def main():
    os.makedirs(TMP, exist_ok=True)
    want = {int(a, 0) for a in sys.argv[1:]}
    sndlog.build_renderer()
    for p in sorted(glob.glob(os.path.join(SND, "??.snd"))):
        ident = int(os.path.basename(p)[:2], 16)
        if want and ident not in want:
            continue
        wav = os.path.join(TMP, "%02x.wav" % ident)
        info = sndlog.render(p, wav, os.path.join(SND, "kit.bin"), 25)
        w = wave.open(wav)
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, 2).astype(float)
        m = x.mean(axis=1)
        pk = int(np.abs(x).max())
        clip = int((np.abs(x) >= 32767).sum())
        rms = float(np.sqrt((m ** 2).mean())) if len(m) else 0
        flag = "SILENT" if pk < 50 else ("CLIPPING" if clip > len(x) * 0.002 else "")
        print("%02x  %5.1fs  peak %6d  rms %6.0f  clip %6d  %s" % (ident, len(x) / 53267, pk, rms, clip, flag))


if __name__ == "__main__":
    main()
