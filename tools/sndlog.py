"""SND1 sound logs: build a log from captured chip writes (tools/audiocap.py) and render it with the host test renderer.

    events = [(frame, kind, a, b, c), ...]   kind 0-3 YM port, 4 PSG, 5 PCM reg, 6 PCM wave RAM byte
"""
import os
import struct
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RENDER = os.path.join(ROOT, "work", "sndrender")


WSL = ["wsl", "-d", "Ubuntu", "--"] if os.name == "nt" else []      # on Windows the host renderer runs inside WSL; on Linux / WSL directly


def wsl_path(p):
    p = os.path.abspath(p).replace(chr(92), "/")
    return "/mnt/" + p[0].lower() + p[2:] if os.name == "nt" else p


def events_from_capture(cap, t0):
    """cap: dict with ym [(frame, port, value)], psg [(frame, value)], pcm [(frame, reg, value)], wave [(frame, idx, value)] -> sorted event list, frames relative to t0"""
    ev = []
    for f, port, v in cap["ym"]:
        ev.append((f - t0, port, v, 0, 0))
    for f, v in cap["psg"]:
        ev.append((f - t0, 4, v, 0, 0))
    for f, reg, v in cap["pcm"]:
        ev.append((f - t0, 5, reg, v, 0))
    for f, idx, v in cap.get("wave", []):
        ev.append((f - t0, 6, idx & 255, idx >> 8, v))
    ev.sort(key=lambda e: e[0])           # stable: the order within a frame is the order of the writes per device
    return ev


def write_log(path, events, total_frames=None, loop_event=None, loop_frame=0):
    total = total_frames if total_frames is not None else (events[-1][0] + 1 if events else 0)
    out = b"SND1" + struct.pack("<IIII", len(events), 0xFFFFFFFF if loop_event is None else loop_event, total, loop_frame)
    out += b"".join(struct.pack("<HBBBB", f, k, a, b, c) for f, k, a, b, c in events)
    open(path, "wb").write(out)


def build_renderer():
    src = [os.path.join(ROOT, "src", n) for n in ("snd.c", "ym2612.c", "psg.c", "rf5c.c")] + [os.path.join(HERE, "sndrender.c")]
    if os.path.exists(RENDER) and all(os.path.getmtime(RENDER) >= os.path.getmtime(s) for s in src):
        return
    cmd = WSL + ["gcc", "-O2", "-o", wsl_path(RENDER)] + [wsl_path(s) for s in src] + ["-lm"]
    subprocess.check_call(cmd)


def render(log_path, wav_path, ram_path=None, seconds=0):
    build_renderer()
    cmd = WSL + [wsl_path(RENDER), wsl_path(log_path)]
    if ram_path:
        cmd.append(wsl_path(ram_path))
    cmd += [wsl_path(wav_path)]
    if seconds:
        cmd.append(str(seconds))
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.stderr.strip() or r.stdout.strip()


# ---------------------------------------------------------------- loop detection on the notes
def keyons(cap, t0=0):
    """[(frame, token)] for every YM key-on in capture order; token = (channel, fnum + block, operator mask)"""
    la = [0, 0]
    hi = [0] * 6
    lo = [0] * 6
    out = []
    for f, port, v in cap["ym"]:
        b = port >> 1
        if not port & 1:
            la[b] = v
            continue
        r = la[b]
        c = (r & 3) + 3 * b
        if 0xA0 <= r <= 0xA2 and c < 6:
            lo[c] = v
        elif 0xA4 <= r <= 0xA6 and c < 6:
            hi[c] = v
        elif b == 0 and r == 0x28 and v & 0xF0:
            ch = v & 7
            if ch in (3, 7):
                continue
            ch = ch - 1 if ch > 3 else ch
            out.append((f - t0, (ch, (hi[ch] << 8) | lo[ch], v >> 4)))
    return out


def find_note_loop(kons, min_period_frames=120, max_mismatch=0.004):
    """kons: [(frame, token)]. Returns (start_keyon, lag_keyons) of the smallest repetition of the note stream that holds to the end, or None."""
    import numpy as np
    n = len(kons)
    if n < 24:
        return None
    toks = {}
    a = np.array([toks.setdefault(t, len(toks)) for _, t in kons], dtype=np.int64)
    fr = np.array([f for f, _ in kons])
    for k in range(6, n // 2 + 1):
        if fr[-1] - fr[-1 - k] < min_period_frames:
            continue
        bad = (a[k:] != a[:-k]).astype(np.int64)
        m = len(bad)
        if bad[m // 2:].sum() > max_mismatch * (m - m // 2):
            continue                                              # the second half of the stream does not repeat with this lag
        rc = np.cumsum(bad[::-1])[::-1]                           # mismatches from i to the end
        ok = np.nonzero(rc <= max_mismatch * (m - np.arange(m)))[0]
        i0 = int(ok.min()) if len(ok) else m - 1
        if m - i0 >= k:                                           # at least one full verified period after the start
            return i0, k
    return None


def build_music_log(cap, path):
    """capture -> SND1 file; returns a short description"""
    t0 = cap["t0"]
    ev = events_from_capture(cap, t0)
    kons = keyons(cap, t0)
    loop = find_note_loop(kons)
    if loop is None:
        last = ev[-1][0] if ev else 0
        write_log(path, ev, total_frames=last + 60)
        return "once, %d frames, %d events" % (last + 60, len(ev))
    i0, k = loop
    s_frame = kons[i0][0]
    periods = max(1, (len(kons) - 1 - i0) // k)
    end_frame = kons[i0 + k * periods][0] if i0 + k * periods < len(kons) else kons[-1][0]
    p = max(1, round((end_frame - s_frame) / periods))
    total = s_frame + p
    body = [e for e in ev if e[0] < total]
    loop_event = next((i for i, e in enumerate(body) if e[0] >= s_frame), len(body))
    write_log(path, body, total_frames=total, loop_event=loop_event, loop_frame=s_frame)
    return "loop: start frame %d period %d frames (%.1f s), %d events" % (s_frame, p, p / 59.92, len(body))
