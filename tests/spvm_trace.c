/* Differential test of src/spvm.c against tools/spvm2.py: runs a script with scripted menu choices and prints one line per statement. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../src/spvm.h"

static const char *dir;
static uint8_t *cache[64];
static uint32_t clen[64];

static const uint8_t *getfile(void *ud, int idx, uint32_t *len)
{
    (void)ud;
    int n = idx - 57;
    if (n < 0 || n > 38) return 0;
    if (!cache[n]) {
        char path[512];
        snprintf(path, sizeof path, "%s/SP%02d.BIN", dir, n);
        FILE *f = fopen(path, "rb");
        if (!f) return 0;
        fseek(f, 0, SEEK_END);
        clen[n] = (uint32_t)ftell(f);
        fseek(f, 0, SEEK_SET);
        cache[n] = malloc(clen[n]);
        if (fread(cache[n], 1, clen[n], f) != clen[n]) { fclose(f); return 0; }
        fclose(f);
    }
    *len = clen[n];
    return cache[n];
}

static uint32_t lcg_r = 12345, lcg_c = 777;
static int rnd(void *ud, int cnt) { (void)ud; lcg_r = lcg_r * 1103515245u + 12345u; return 1 + (int)(((lcg_r >> 16) & 0x7FFF) % (unsigned)cnt); }
static unsigned pick(unsigned m) { lcg_c = lcg_c * 1103515245u + 12345u; return ((lcg_c >> 16) & 0x7FFF) % m; }

int main(int argc, char **argv)
{
    dir = argv[1];
    int file = atoi(argv[2]);
    int nstat = atoi(argv[3]);
    lcg_r = (uint32_t)atoi(argv[4]);
    lcg_c = lcg_r + 99;
    static SpVm vm;
    spvm_init(&vm, getfile, 0, 57 + file);
    vm.rnd = rnd;
    for (int i = 0; i < nstat; i++) {
        unsigned pc = vm.pc;
        spvm_run_statement(&vm);
        printf("%04x q", pc);
        for (int k = 0; k < vm.nq; k++) printf(" %x", vm.q[k]);
        spvm_end_statement(&vm);
        printf(" | o");
        for (int k = 0; k < vm.opts.n; k++) printf(" %x", vm.opts.a[k]);
        if (vm.error) { printf(" | ERROR\n"); break; }
        if (vm.opts.n) {
            if (vm.journal.n > 0 && pick(100) < 15) { spvm_cancel(&vm); printf(" | cancel"); }
            else { unsigned k = pick((unsigned)vm.opts.n); spvm_select(&vm, (int)k); printf(" | pick %u", k); }
        } else {
            spvm_settle(&vm);
            printf(" | settle");
        }
        uint32_t h = 2166136261u;
        for (int k = 0; k < 0x400; k++) h = (h ^ vm.mem[k]) * 16777619u;
        printf(" | pc %04x j", vm.pc);
        for (int k = 0; k < vm.journal.n; k++) printf(" %x", vm.journal.a[k]);
        printf(" | mem %08x\n", h);
    }
    return 0;
}
