"""Random walks of every script with the exact interpreter; collect the scene entries shown ($12 after $11 2 = overlay load) and who follows whom.

    python tools/scene_graph.py [WALKS_PER_SCRIPT [STATEMENTS_PER_WALK]]      -> work/scene_graph.pkl (read by tools/palflow.py)
"""
import os, sys, collections, pickle
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
sys.path.insert(0, "tools")
import spvm2
names = [l.strip() for l in open("extracted/psp/files.txt")]
files = spvm2.load_files()
trans = collections.defaultdict(collections.Counter)      # (pack, entry) -> Counter of predecessors
first = collections.Counter()
seen = collections.Counter()
for fnum in range(39):
    for seed in range(int(sys.argv[1]) if len(sys.argv) > 1 else 8):
        st = {"r": seed * 7919 + fnum + 1, "c": seed * 104729 + fnum + 7}
        class Rng:
            @staticmethod
            def randrange(lo, hi):
                st["r"] = (st["r"] * 1103515245 + 12345) & 0xFFFFFFFF
                return lo + ((st["r"] >> 16) & 0x7FFF) % (hi - lo)
        def pick(m):
            st["c"] = (st["c"] * 1103515245 + 12345) & 0xFFFFFFFF
            return ((st["c"] >> 16) & 0x7FFF) % m
        vm = spvm2.Interp(files, 57 + fnum)
        vm.rng = Rng
        pack = None; prev = None
        for _ in range(int(sys.argv[2]) if len(sys.argv) > 2 else 500):
            try:
                words = vm.run_statement()
            except spvm2.Stop:
                break
            for cmd in spvm2.split(words):
                if cmd[0] == 0x11 and cmd[1] == 2:
                    pack = names[cmd[3]] if cmd[3] < len(names) else None
                elif cmd[0] == 0x12 and pack and pack.startswith("DATA_"):
                    cur = (pack[:-4], cmd[1])
                    seen[cur] += 1
                    if prev is not None:
                        trans[cur][prev] += 1
                    else:
                        first[cur] += 1
                    prev = cur
            opts = vm.end_statement()
            if opts:
                if len(vm.journal) > 0 and pick(100) < 15: vm.cancel()
                else: vm.select(pick(len(opts)))
            else:
                vm.settle()
os.makedirs("work", exist_ok=True)
pickle.dump({"trans": dict((k, dict(v)) for k, v in trans.items()), "first": dict(first), "seen": dict(seen)}, open("work/scene_graph.pkl", "wb"))
print("entries seen:", len(seen), "with predecessor:", len(trans))
