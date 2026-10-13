#include "psg.h"
#include <string.h>

static const int vol_tab[16] = { 4000, 3178, 2524, 2005, 1592, 1265, 1005, 798, 634, 503, 400, 317, 252, 200, 159, 0 };   /* 2 dB steps */

void psg_reset(Psg *p)
{
    memset(p, 0, sizeof *p);
    for (int i = 0; i < 4; i++) { p->vol[i] = 15; p->tone[i] = 1; p->out[i] = 1; }
    p->lfsr = 0x8000;
}

void psg_write(Psg *p, int v)
{
    v &= 0xFF;
    if (v & 0x80) {
        p->latch = (v >> 4) & 7;                 /* channel in bits 1-2, type in bit 0 */
        int ch = p->latch >> 1;
        if (p->latch & 1) { p->vol[ch] = v & 15; return; }
        if (ch == 3) { p->tone[3] = v & 7; p->lfsr = 0x8000; }
        else p->tone[ch] = (p->tone[ch] & 0x3F0) | (v & 15);
    } else {
        int ch = p->latch >> 1;
        if (p->latch & 1) { p->vol[ch] = v & 15; return; }
        if (ch == 3) p->tone[3] = v & 7;
        else p->tone[ch] = (p->tone[ch] & 15) | ((v & 0x3F) << 4);
    }
}

static int period(const Psg *p, int ch)
{
    if (ch == 3) {
        int n = p->tone[3] & 3;
        if (n == 3) return p->tone[2] ? p->tone[2] : 0x400;
        return 16 << n;
    }
    return p->tone[ch] ? p->tone[ch] : 0x400;
}

static void tick(Psg *p)
{
    for (int ch = 0; ch < 4; ch++) {
        if (--p->cnt[ch] > 0) continue;
        p->cnt[ch] = period(p, ch);
        if (ch < 3) { p->out[ch] ^= 1; continue; }
        int fb = (p->tone[3] & 4) ? ((p->lfsr ^ (p->lfsr >> 3)) & 1) : (p->lfsr & 1);
        p->lfsr = (p->lfsr >> 1) | (fb << 15);
        p->out[3] = p->lfsr & 1;
    }
}

int psg_active(const Psg *p) { return p->vol[0] != 15 || p->vol[1] != 15 || p->vol[2] != 15 || p->vol[3] != 15; }

void psg_run(Psg *p, int out_rate, int32_t *mix, int n)
{
    if (!psg_active(p)) return;
    uint32_t step = (uint32_t)(((uint64_t)(PSG_CLOCK / 16) << 16) / (uint32_t)out_rate);   /* chip ticks per output sample, 16.16 */
    for (int i = 0; i < n; i++) {
        p->acc += step;
        int ticks = (int)(p->acc >> 16);
        p->acc &= 0xFFFF;
        int sum = 0;
        for (int k = 0; k < ticks; k++) {
            tick(p);
            for (int ch = 0; ch < 4; ch++) sum += p->out[ch] ? vol_tab[p->vol[ch]] : -vol_tab[p->vol[ch]];
        }
        mix[i] += ticks ? sum / ticks : 0;
    }
}
