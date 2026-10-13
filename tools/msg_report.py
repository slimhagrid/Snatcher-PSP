"""Which voiced lines (MSG nodes) have text? Static check of all scripts with the rule the engine uses (game.c msg_text): the string at index `id` of the
script's text area, shown only when it contains a lowercase letter.   python tools/msg_report.py   -> extracted/text/msg_report.txt + a summary"""
import json, os, collections
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
j = json.load(open(os.path.join(ROOT, "extracted", "text", "strings.json")))
out, tot = [], collections.Counter()
rows = []
for name, v in sorted(j.items()):
    strs = [s["text"] for s in v["strings"]]
    c = collections.Counter(); lines = []
    for m in sorted(v["msg"], key=lambda m: m["code"]):
        i = m["id"]
        if i >= len(strs): st, t = "NO TEXT (id beyond the list of %d)" % len(strs), ""
        elif not any("a" <= ch <= "z" for ch in strs[i]): st, t = "NO TEXT (command word)", strs[i]
        else: st, t = "text", strs[i].replace("\n", " / ")
        k = "text" if st == "text" else ("cmd" if "command" in st else "beyond")
        c[k] += 1; tot[k] += 1
        lines.append("  @%04x id %4d  %-34s %s" % (m["code"], i, st, t))
    if lines:
        out.append("%s: %d voiced nodes: %d with text, %d command word, %d beyond the list" % (name, len(v["msg"]), c["text"], c["cmd"], c["beyond"]))
        out += lines; out.append("")
        rows.append((name, len(v["msg"]), c["text"], c["cmd"], c["beyond"]))
summary = ["%-5s %5s %5s %5s %7s" % ("file", "MSG", "text", "cmd", "beyond")] + ["%-5s %5d %5d %5d %7d" % r for r in rows]
summary.append("%-5s %5d %5d %5d %7d" % ("all", sum(tot.values()), tot["text"], tot["cmd"], tot["beyond"]))
open(os.path.join(ROOT, "extracted", "text", "msg_report.txt"), "w", encoding="utf-8").write("\n".join(summary) + "\n\n" + "\n".join(out))
print("\n".join(summary))
