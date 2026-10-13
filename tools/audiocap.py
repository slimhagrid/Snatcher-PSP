"""Capture the chip writes of the original sound drivers for every music and sound-effect id.

The oracle (tools/audiosim.py: both 68000s running the real code, plus the sub CPU's timer interrupt) boots to the title screen with the voice / PCM-sound starts
suppressed (so the PCM wave RAM keeps the drum kit the sub CPU uploads at boot), then each id is requested through the sub CPU's sound entry ($150FA, the call the
script commands MUSIC / SFX end in) and the YM2612 / PSG / RF5C164 writes are logged per 59.92 Hz frame.

    python tools/audiocap.py [ID ...]        ids in hex or decimal (default: music $3F-$7A, sound effects $01-$3E); results in work/snd/cap_XX.pkl

Music is captured until its register stream repeats (loop found) or 5 minutes; effects for 10 s, trimmed to the last write.
"""
import os
import pickle
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import audiosim  # noqa: E402
import sndlog  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn import m68k_const as M  # noqa: E402

OUT = os.path.join(ROOT, "work", "snd")
MUSIC_IDS = list(range(0x3F, 0x7B))
SFX_IDS = list(range(0x01, 0x3F))
CHUNK = 600
MAX_MUSIC = 18000
MAX_SFX = 700


def boot():
    s = audiosim.AudioSystem(quiet=True)

    def skip_ret(uc, addr, size, ud):                      # voice / PCM sound starts do nothing: the chip RAM stays as the boot left it
        a7 = uc.reg_read(M.UC_M68K_REG_A7)
        ret = struct.unpack(">I", bytes(uc.mem_read(a7, 4)))[0]
        uc.reg_write(M.UC_M68K_REG_A7, a7 + 4)
        uc.reg_write(M.UC_M68K_REG_PC, ret)
    for ad in (0x150F4, 0x150EE):
        s.sub.hook_add(UC_HOOK_CODE, skip_ret, begin=ad, end=ad)
    done = 0
    while done < 1500:
        s.run_more(60)
        done += 60
    return s


def request(s, ident, music):
    uc = s.sub
    uc.reg_write(M.UC_M68K_REG_D0, ident)
    uc.reg_write(M.UC_M68K_REG_D1, 1 if music else 0)
    return s.sub_call(0x150FA)


EMPTY = hash(())


def signatures(events_by_frame, n):
    return [hash(tuple(events_by_frame.get(f, ()))) for f in range(n)]


def find_loop(sig):
    """smallest period P whose last two periods are identical -> (start, period) or None"""
    n = len(sig)
    for p in range(30, n // 2 + 1):
        L = 0
        while L < n - p and sig[n - 1 - L] == sig[n - 1 - L - p]:
            L += 1
        if L >= p and sum(1 for v in sig[n - p:] if v != EMPTY) >= 4:      # a silent tail is not a loop
            return n - p - L, p
    return None


def collect(s, t0, i0):
    """events since the capture started: dict frame -> list of event tuples, in write order per device"""
    by = {}
    for f, port, v in s.ym_log[i0["ym"]:]:
        by.setdefault(f - t0, []).append((port, v))
    for f, v in s.psg_log[i0["psg"]:]:
        by.setdefault(f - t0, []).append((4, v))
    for f, reg, v in s.pcm_log[i0["pcm"]:]:
        by.setdefault(f - t0, []).append((5, reg, v))
    return by


def capture(s, ident, music):
    stop_music = lambda: request(s, 0xFF, 1)  # noqa: E731
    i0 = {"ym": len(s.ym_log), "psg": len(s.psg_log), "pcm": len(s.pcm_log), "wave": len(s.wave_log)}
    t0 = s.frame
    if not request(s, ident, music):
        raise RuntimeError("sound request did not return")
    limit = MAX_MUSIC if music else MAX_SFX
    loop = None
    frames = 0
    while frames < limit:
        s.run_more(CHUNK)
        frames += CHUNK
        by = collect(s, t0, i0)
        last = max(by) if by else 0
        if music:
            loop = sndlog.find_note_loop(sndlog.keyons({"ym": s.ym_log[i0["ym"]:]}, t0))
            if loop:
                break
        if frames - last > (150 if not music else 900) and by:
            break
    cap = {"ym": s.ym_log[i0["ym"]:], "psg": s.psg_log[i0["psg"]:], "pcm": s.pcm_log[i0["pcm"]:], "wave": s.wave_log[i0["wave"]:],
           "t0": t0, "frames": frames, "music": music, "loop": loop}
    if music:
        stop_music()
    else:
        request(s, 0x3D, 0)
    s.run_more(180)
    return cap


def main():
    os.makedirs(OUT, exist_ok=True)
    ids = [int(a, 0) for a in sys.argv[1:]] or MUSIC_IDS + SFX_IDS
    s = boot()
    kit = os.path.join(OUT, "kit.bin")
    open(kit, "wb").write(bytes(s.pcm_ram))
    print("booted at frame", s.frame, "kit bytes", sum(1 for b in s.pcm_ram if b))
    for ident in ids:
        path = os.path.join(OUT, "cap_%02x.pkl" % ident)
        if os.path.exists(path) and not os.environ.get("RECAPTURE"):
            continue
        t = time.time()
        music = ident >= 0x3F
        cap = capture(s, ident, music)
        pickle.dump(cap, open(path, "wb"))
        print("id %02x %s: %d frames, ym %d psg %d pcm %d wave %d loop %s  (%.0f s)" % (ident, "music" if music else "sfx", cap["frames"], len(cap["ym"]), len(cap["psg"]),
              len(cap["pcm"]), len(cap["wave"]), cap["loop"], time.time() - t), flush=True)


if __name__ == "__main__":
    main()
