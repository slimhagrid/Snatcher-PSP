"""Palette inheritance between scenes, from the real script order.

A scene change keeps only colours 0-15 (line 0) of the palette; whatever an entry does not load itself comes from the scene shown before it. The scene tables
cannot tell which that was, the scripts can: random walks of every script with the exact interpreter (work/scene_graph.py -> work/scene_graph.pkl) give for each
(pack, entry) the entries that preceded it. This tool runs the reference animation VM from the most frequent predecessor's final palette (recursively) and writes
the palette every entry starts from: extracted/psp/gfx_init.json, used by tools/gfxpack.py for the viewer (the game itself inherits the real way).

    python tools/palflow.py
"""
import json
import os
import pickle
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import animvm  # noqa: E402
import dataconv  # noqa: E402

GRAPH = os.path.join(ROOT, "work", "scene_graph.pkl")
OUT = os.path.join(ROOT, "extracted", "psp", "gfx_init.json")
_df = {}
_final = {}
_inits = {}


def df_of(pack):
    if pack not in _df:
        _df[pack] = dataconv.DataFile(os.path.join(dataconv.FILES, pack + ".BIN"))
    return _df[pack]


def base_init(pack, e):
    if pack not in _inits:
        _inits[pack] = dataconv.entry_inits(df_of(pack), overrides=False)
    return _inits[pack][e]


def init_of(node, trans, depth):
    preds = trans.get(node)
    if preds and depth < 8:
        best = max((p for p in preds if p != node), key=lambda p: preds[p], default=None)
        if best is not None:
            pal, flags = final_of(best, trans, depth + 1)
            buf = bytearray(pal) + bytearray(128)                  # what the scene change leaves of the previous scene's palette
            animvm.scene_change_palette(buf, flags)
            return bytes(buf[:128])
    return base_init(*node)


def final_of(node, trans, depth=0):
    if node in _final:
        return _final[node]
    _final[node] = (base_init(*node), (0, 0, 0))       # cycle guard
    df = df_of(node[0])
    sc = animvm.Scene(df, node[1], init_cram=init_of(node, trans, depth), snd_bits=3)
    for _ in range(400):
        sc.step()
    _final[node] = (bytes(sc.pal.buf[:128]), (sc.f7866, sc.f788a, 0))
    return _final[node]


_reg = {}


def reg_of(node, trans, depth=0):
    """plane size register in force after the entry: its own, else the one it inherits from its most frequent predecessor"""
    if node in _reg:
        return _reg[node]
    own = dataconv.entry_reg16(df_of(node[0]).entries[node[1]])
    _reg[node] = own
    if own is None:
        preds = trans.get(node)
        if preds and depth < 8:
            best = max((p for p in preds if p != node), key=lambda p: preds[p], default=None)
            if best is not None:
                _reg[node] = reg_of(best, trans, depth + 1)
    return _reg[node]


def main():
    g = pickle.load(open(GRAPH, "rb"))
    trans = {tuple(k): {tuple(p): c for p, c in v.items()} for k, v in g["trans"].items()}
    out = {}
    for node in trans:
        init = init_of(node, trans, 0)
        out.setdefault(node[0], {})[str(node[1])] = bytes(init).hex()
    json.dump(out, open(OUT, "w"))
    inh = {}
    for node in trans:
        if dataconv.entry_reg16(df_of(node[0]).entries[node[1]]) is None:
            r = reg_of(node, trans)
            if r is not None:
                inh.setdefault(node[0], {})[str(node[1])] = r
    json.dump(inh, open(os.path.join(os.path.dirname(OUT), "gfx_reg16.json"), "w"))
    print("inherited plane size for %d entries" % sum(len(v) for v in inh.values()))
    print("palette starts for %d entries of %d packs -> %s" % (sum(len(v) for v in out.values()), len(out), OUT))


if __name__ == "__main__":
    main()
