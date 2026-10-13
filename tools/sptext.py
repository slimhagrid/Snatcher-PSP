"""Text of the SP*.BIN scripts.

Every script file has a *text area* at file offset $3800 (= $1E000 once the file is loaded at $1A800): strings terminated by $FF, in the order the
script uses them (the first ~100 are the alphabetical command words "ABOUT BLASTER", "LOOK", "TALK" ...). SAY (opcodes $43 / $44) names a line by
its byte offset in that area; MSG (opcode $04) by an id (an index into the list in most files).

Control bytes inside a string (meaning inferred from where they occur; the renderer itself was not traced):
    F2 newline            F6 page break (wait for a key, clear the window)       F4 end without waiting (battle shouts)
    F9 end of a styled run / back to normal text           FA FB FC highlight styles 1-3          FE terminal (computer) style
    EC EE F0 inline button pictures (A / B / C / START ...)

    python tools/sptext.py SP06.BIN        transcript of one script on stdout
    python tools/sptext.py --all           write extracted/text/SPxx.txt (transcript), extracted/text/strings.json
"""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sp  # noqa: E402

ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "extracted", "text")
TEXT_BASE = 0x3800

TOKENS = {0xF2: "\n", 0xF6: "{page}", 0xF4: "{auto}", 0xF9: "{/}", 0xFA: "{a}", 0xFB: "{b}", 0xFC: "{c}", 0xFE: "{term}",
          0xEC: "{btn:EC}", 0xEE: "{btn:EE}", 0xF0: "{btn:F0}"}


def decode(raw):
    out = []
    for b in raw:
        if b in TOKENS:
            out.append(TOKENS[b])
        elif 0x20 <= b < 0x7F:
            out.append(chr(b))
        else:
            out.append("{%02X}" % b)
    return "".join(out)


def text_area(d):
    """[(offset relative to the text area, raw bytes)] for a script file's data"""
    out, i = [], TEXT_BASE
    if len(d) <= TEXT_BASE:
        return out
    while i < len(d):
        j = d.find(b"\xff", i)
        j = len(d) if j < 0 else j
        out.append((i - TEXT_BASE, d[i:j]))
        i = j + 1
    return out


def refs(d):
    """(say, msg): SAY nodes (code offset, speaker, text offset) and MSG nodes (code offset, id) of a script"""
    st, _ = sp.parse_file(d)
    say, msg = [], []

    def walk(n):
        if n.op == 0x43 and n.kids and n.kids[0].op == 0x20:
            say.append((n.start, n.kids[0].imm[0], n.kids[0].imm[1]))
        elif n.op == 0x44:
            say.append((n.start, 0, n.imm[0]))
        elif n.op == 0x04:
            msg.append((n.start, n.imm[0]))
        for k in n.kids:
            walk(k)
    for s in st:
        walk(s)
    return sorted(say), sorted(msg)


def transcript(name, d):
    strs = text_area(d)
    by_off = {o: r for o, r in strs}
    idx = [r for _, r in strs]
    say, msg = refs(d)
    lines = [f"# {name}: {len(strs)} strings, {len(say)} SAY, {len(msg)} MSG"]
    events = [(c, "say", a, b) for c, a, b in say] + [(c, "msg", i, None) for c, i in msg]
    for code, kind, a, b in sorted(events):
        if kind == "say":
            raw = by_off.get(b)
            lines.append(f"@{code:04x} SAY  speaker {a}: " + (decode(raw).replace("\n", " / ") if raw is not None else f"<offset {b:#x} is not a string>"))
        else:
            lines.append(f"@{code:04x} MSG  id {a}: " + (decode(idx[a]).replace("\n", " / ") if a < len(idx) else "<id beyond the string list>"))
    return "\n".join(lines) + "\n"


def main():
    if "--all" in sys.argv:
        os.makedirs(OUT, exist_ok=True)
        allj = {}
        tot = [0, 0, 0]
        for fn in sorted(glob.glob(os.path.join(sp.FILES, "SP*.BIN"))):
            name = os.path.basename(fn)[:-4]
            d = open(fn, "rb").read()
            strs = text_area(d)
            say, msg = refs(d)
            open(os.path.join(OUT, name + ".txt"), "w", encoding="utf-8").write(transcript(name, d))
            allj[name] = {"strings": [{"offset": o, "text": decode(r)} for o, r in strs],
                          "say": [{"code": c, "speaker": a, "offset": b} for c, a, b in say],
                          "msg": [{"code": c, "id": i} for c, i in msg]}
            tot[0] += len(strs)
            tot[1] += len(say)
            tot[2] += len(msg)
        json.dump(allj, open(os.path.join(OUT, "strings.json"), "w"), indent=1)
        print(f"{len(allj)} scripts: {tot[0]} strings, {tot[1]} SAY lines, {tot[2]} MSG nodes -> {OUT}")
    else:
        fn = sys.argv[1]
        d = open(fn if os.path.exists(fn) else os.path.join(sp.FILES, fn), "rb").read()
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(transcript(os.path.basename(fn), d))


if __name__ == "__main__":
    main()
