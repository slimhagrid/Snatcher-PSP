"""Statement trace of tools/spvm2.py in the format of tests/spvm_trace.c (for the differential test of the C port).

    python tools/spvm2_trace.py FILE_NUMBER STATEMENTS SEED
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import spvm2  # noqa: E402


def main():
    fnum, nstat, seed = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    state = {"r": seed & 0xFFFFFFFF, "c": (seed + 99) & 0xFFFFFFFF}

    class Rng:
        @staticmethod
        def randrange(lo, hi):
            state["r"] = (state["r"] * 1103515245 + 12345) & 0xFFFFFFFF
            return lo + ((state["r"] >> 16) & 0x7FFF) % (hi - lo)

    def pick(m):
        state["c"] = (state["c"] * 1103515245 + 12345) & 0xFFFFFFFF
        return ((state["c"] >> 16) & 0x7FFF) % m

    vm = spvm2.Interp(spvm2.load_files(), 57 + fnum)
    vm.rng = Rng
    out = []
    for _ in range(nstat):
        pc = vm.pc
        try:
            words = vm.run_statement()
        except spvm2.Stop:
            out.append("%04x q | o | ERROR" % pc)
            break
        line = "%04x q" % pc + "".join(" %x" % w for w in words)
        opts = vm.end_statement()
        line += " | o" + "".join(" %x" % o for o in opts)
        if opts:
            if len(vm.journal) > 0 and pick(100) < 15:
                vm.cancel()
                line += " | cancel"
            else:
                k = pick(len(opts))
                vm.select(k)
                line += " | pick %d" % k
        else:
            vm.settle()
            line += " | settle"
        h = 2166136261
        for b in vm.mem[:0x400]:
            h = ((h ^ b) * 16777619) & 0xFFFFFFFF
        line += " | pc %04x j" % vm.pc + "".join(" %x" % j for j in vm.journal.a) + " | mem %08x" % h
        out.append(line)
    print("\n".join(out))


if __name__ == "__main__":
    main()
