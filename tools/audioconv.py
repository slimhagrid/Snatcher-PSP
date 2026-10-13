"""Convert the CD-audio tracks (extracted/audio/trackNN.wav) to the PSP stream format SAD1 (IMA ADPCM, tools/adpcm_enc.c): extracted/psp/audio/cdNN.sad

    python tools/audioconv.py [NN ...]        default: every track

The encoder is compiled once with gcc (inside WSL on Windows; work/adpcm_enc); WAV files are read from the extracted/audio folder.
"""
import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "extracted", "audio")
OUT = os.path.join(ROOT, "extracted", "psp", "audio")
ENC = os.path.join(ROOT, "work", "adpcm_enc")


WSL = ["wsl", "-d", "Ubuntu", "--"] if os.name == "nt" else []      # on Windows the encoder runs inside WSL; on Linux / WSL it runs directly


def wsl_path(p):
    p = os.path.abspath(p).replace(chr(92), "/")
    return "/mnt/" + p[0].lower() + p[2:] if os.name == "nt" else p


def build_encoder():
    os.makedirs(os.path.dirname(ENC), exist_ok=True)
    if os.path.exists(ENC) and os.path.getmtime(ENC) >= os.path.getmtime(os.path.join(HERE, "adpcm_enc.c")):
        return
    subprocess.check_call(WSL + ["gcc", "-O2", "-o", wsl_path(ENC), wsl_path(os.path.join(HERE, "adpcm_enc.c"))])


def decode_sad(path, max_blocks=None):
    """reference decoder of the SAD1 format (the PSP decoder in src/audio.c is a transliteration): returns (rate, int16 array [frames, channels])"""
    import struct
    import numpy as np
    idx_tab = [-1, -1, -1, -1, 2, 4, 6, 8] * 2
    step_tab = [7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190,
                209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499,
                2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350,
                22385, 24623, 27086, 29794, 32767]
    d = open(path, "rb").read()
    assert d[:4] == b"SAD1"
    rate, = struct.unpack("<I", d[4:8])
    ch = d[8]
    total, nblocks, bb = struct.unpack("<III", d[12:24])
    out = [[] for _ in range(ch)]
    for b in range(min(nblocks, max_blocks or nblocks)):
        blk = d[32 + b * bb:32 + (b + 1) * bb]
        for c in range(ch):
            q = blk[c * 516:(c + 1) * 516]
            pred = struct.unpack("<h", q[:2])[0]
            idx = min(q[2], 88)
            out[c].append(pred)
            for i in range(1, 1024):
                k = i - 1
                code = (q[4 + k // 2] >> 4) if k & 1 else (q[4 + k // 2] & 15)
                step = step_tab[idx]
                vp = step >> 3
                if code & 4:
                    vp += step
                if code & 2:
                    vp += step >> 1
                if code & 1:
                    vp += step >> 2
                pred += -vp if code & 8 else vp
                pred = max(-32768, min(32767, pred))
                idx = max(0, min(88, idx + idx_tab[code]))
                out[c].append(pred)
    return rate, np.array(out, dtype=np.int16).T[:total]


def main():
    os.makedirs(OUT, exist_ok=True)
    build_encoder()
    want = {int(a) for a in sys.argv[1:]}
    tot = 0
    for wav in sorted(glob.glob(os.path.join(SRC, "track*.wav"))):
        n = int(os.path.basename(wav)[5:7])
        if want and n not in want:
            continue
        out = os.path.join(OUT, "cd%02d.sad" % n)
        if os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(wav) and os.path.getmtime(out) >= os.path.getmtime(ENC):
            tot += os.path.getsize(out)
            continue
        r = subprocess.run(WSL + [wsl_path(ENC), wsl_path(wav), wsl_path(out)], capture_output=True, text=True)
        print(r.stderr.strip() or r.stdout.strip())
        tot += os.path.getsize(out)
    print("total %.1f MB" % (tot / 1e6))


if __name__ == "__main__":
    main()
