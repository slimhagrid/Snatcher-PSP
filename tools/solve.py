"""Find a way through the whole game on the script level: depth-first search over the menu choices with the faithful interpreter (tools/spvm2.py).

A human finishes Snatcher by exhausting the topics of a scene (every command that sets a progress flag) and then leaving; the search does the same:
at every menu the options are ordered by what they achieve (a run of the statement ahead on a copy of the interpreter): reaching the end of the game
(SYS 9 1) first, then options that set new progress bits, then options that leave the menu loop, then the rest; a state that was seen before is not
entered again; SYS 9 2 (quit to the title) and script errors are dead ends. The shooting stages (SYS 4) are assumed to be won: the variables the scripts read
afterwards ($7908 ...) get the values of PROFILE_GOOD.

    python tools/solve.py [OUT.json] [START_FILE]

OUT.json maps "file:pc:journal" to the choice indices to take, in the order the contexts are visited (tools/game_check.py WALK uses it).
The random numbers are the engine's own generator (src/game.c rnd_cb), so a replay in the game sees the same dialogue variants.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import spvm2  # noqa: E402

PROFILE_GOOD = {0x7908: 40, 0x790A: 0, 0x790C: 36, 0x790E: 0, 0x7910: 0, 0x7916: 0, 0x7918: 0}
MAX_STATEMENTS = 4000          # per run to the next menu (guards against script loops without menus)


class Lcg:
    """src/game.c rnd_cb: x = x * 1103515245 + 12345; 1 + ((x >> 16) & 0x7FFF) % count"""

    def __init__(self, x=0x1234567):
        self.x = x

    def randrange(self, lo, hi):
        self.x = (self.x * 1103515245 + 12345) & 0xFFFFFFFF
        return lo + ((self.x >> 16) & 0x7FFF) % (hi - lo)


# progress flags: the bits scripts set with SET1 / clear with CLR (counters of NEXT_OF / RANDOM_OF are left out of the state key and of the gain)
FLAGMASK = bytearray(0x400)


def _mark(desc):
    byte = (desc >> 7) & 0x1FF
    n = (desc >> 4) & 7
    for j in range(n, n + (desc & 15) + 1):
        if byte + j // 8 < 0x400:
            FLAGMASK[byte + j // 8] |= 0x80 >> (j % 8)


_orig_set1, _orig_clr = spvm2.Interp.h_set1, spvm2.Interp.h_clr


def _set1(self, a3):
    if self.guard():
        _mark(self.w(a3 + 1))
    return _orig_set1(self, a3)


def _clr(self, a3):
    if self.guard():
        _mark(self.w(a3 + 1))
    return _orig_clr(self, a3)


spvm2.HANDLERS[0x17090] = _set1
spvm2.HANDLERS[0x170AA] = _clr


def flags(it):
    return bytes(a & b for a, b in zip(it.mem, FLAGMASK))


def clone(it):
    c = spvm2.Interp.__new__(spvm2.Interp)
    c.__dict__.update(it.__dict__)
    c.mem = bytearray(it.mem)
    c.sysmem = dict(it.sysmem)
    c.pokes = list(it.pokes)
    for name in ("opts", "journal", "topic", "filestk", "hist", "calls"):
        old = getattr(it, name)
        n = spvm2.Lst(old.cap)
        n.a = list(old.a)
        setattr(c, name, n)
    c.rng = Lcg(it.rng.x)
    c.q = []
    c.tr = []
    return c


def popcount(b):
    return sum(bin(x).count("1") for x in b)


CAP = int(os.environ.get("CAP", 4000))      # states entered per script position (file, pc): a limit against flag combinations that lead nowhere


def run_to_menu(it, stats):
    """run statements until the next menu; returns 'menu' (opts in it.opts), 'win', 'dead' or 'loop'"""
    for _ in range(MAX_STATEMENTS):
        try:
            words = it.run_statement()
            for c in spvm2.split(words):
                if c[0] == 0x18:                      # a shooting stage: assume it was won
                    for a, v in PROFILE_GOOD.items():
                        it.sysmem[a] = v
                if c[0] == 0x1E:
                    stats["saves"] += 1
            sub = it.sub_state
            it.sub_state = None
            if sub == 3:
                return "win"
            if sub == 4:
                return "dead"
            opts = it.end_statement()
        except spvm2.Stop as e:
            stats["stop"] = str(e)
            return "dead"
        except Exception as e:  # noqa: BLE001
            stats["stop"] = "%s: %s" % (type(e).__name__, e)
            return "dead"
        stats["statements"] += 1
        if opts:
            return "menu"
        it.settle()
    return "loop"


def ctx_key(it):
    return "%d:%d:%s" % (it.cur_file, it.pc, ",".join("%x" % x for x in it.journal.a))


def state_key(it):
    return (it.cur_file, it.pc, tuple(it.journal.a), tuple(it.opts.a), flags(it), tuple(it.hist.a), tuple(it.calls.a), tuple(it.filestk.a),
            tuple(it.topic.a), tuple(sorted(it.sysmem.items())))


def order(it):
    """the options of the menu `it` stands at, best first"""
    n = len(it.opts.a)
    base_bits = popcount(flags(it))
    res = []
    for i in range(n):
        c = clone(it)
        c.select(i)
        st = {"statements": 0, "saves": 0}
        kind = run_to_menu(c, st)
        gain = popcount(flags(c)) - base_bits
        moved = (c.cur_file, c.pc) != (it.cur_file, it.pc)
        if kind == "win":
            rank = 0
        elif kind in ("dead", "loop"):
            rank = 9
        elif gain > 0:
            rank = 1
        elif moved:
            rank = 2
        else:
            rank = 3
        res.append((rank, -gain, i))
    res.sort()
    return [i for _, _, i in res]


def solve(start_file=63, out=None, budget=float(os.environ.get("BUDGET", 600))):
    files = spvm2.load_files()
    it = spvm2.Interp(files, start_file)
    it.rng = Lcg()
    stats = {"statements": 0, "saves": 0}
    t0 = time.time()
    kind = run_to_menu(it, stats)
    seen = set()
    ctx_n = {}
    path = []                                             # (ctx key, choice) taken so far
    stack = []                                            # (state, remaining options, path length)
    files_seen = {it.cur_file}
    best_depth = 0
    best_tail = None
    last_beat = time.time()
    result = None
    while True:
        if time.time() - t0 > budget:
            print("budget exhausted")
            break
        if time.time() - last_beat > 5:
            last_beat = time.time()
            print("  .. depth %d best %d states %d statements %d file %d pc %04x stack %d" % (len(path), best_depth, len(seen), stats["statements"], it.cur_file, it.pc, len(stack)), flush=True)
        if kind == "win":
            result = list(path)
            break
        if kind == "menu":
            sk = state_key(it)
            site = (it.cur_file, it.pc)
            if sk in seen or ctx_n.get(site, 0) >= CAP:
                kind = "dead"
            else:
                seen.add(sk)
                ctx_n[site] = ctx_n.get(site, 0) + 1
                stack.append((clone(it), order(it), len(path)))
                if it.cur_file not in files_seen:
                    files_seen.add(it.cur_file)
                    if os.environ.get("STOP_AT_FILE") and it.cur_file == int(os.environ["STOP_AT_FILE"]):
                        import pickle
                        pickle.dump((it, path), open("work/solve_state.pkl", "wb"))
                        print("saved state at file", it.cur_file, "depth", len(path))
                        return None
                    print("file %d first at depth %d (%d statements, %d states, %.0fs)" % (it.cur_file, len(path), stats["statements"], len(seen), time.time() - t0))
                if len(path) > best_depth:
                    best_depth = len(path)
                    best_tail = (list(path[-14:]), it.cur_file, it.pc, list(it.opts.a))
        if kind in ("dead", "loop"):
            # backtrack to the newest choice point that still has options
            while stack and not stack[-1][1]:
                stack.pop()
            if not stack:
                print("search space exhausted")
                break
            st, rest, plen = stack[-1]
            del path[plen:]
            i = rest.pop(0)
            it = clone(st)
            path.append((ctx_key(it), i))
            it.select(i)
            kind = run_to_menu(it, stats)
            continue
        # kind == "menu": take its best option
        st, rest, plen = stack[-1]
        i = rest.pop(0)
        path.append((ctx_key(it), i))
        it.select(i)
        kind = run_to_menu(it, stats)
    print("best tail:", best_tail)
    print("done: %s, depth %d, best depth %d, %d statements, %d states, %.0fs, last stop: %s" % ("WIN" if result is not None else "no win", len(path), best_depth, stats["statements"], len(seen), time.time() - t0, stats.get("stop")))
    if result is not None and out:
        table = {}
        for k, i in result:
            table.setdefault(k, []).append(i)
        json.dump(table, open(out, "w"))
        print("wrote", out, len(result), "choices")
    return result


if __name__ == "__main__":
    solve(int(sys.argv[2]) if len(sys.argv) > 2 else 63, sys.argv[1] if len(sys.argv) > 1 else None)
