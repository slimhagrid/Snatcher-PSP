#include "rf5c.h"
#include <string.h>

void rf5c_reset(Rf5c *c, uint8_t *ram)
{
    memset(c, 0, sizeof *c);
    c->ram = ram;
}

void rf5c_ram_write(Rf5c *c, int index, int value) { c->ram[index & 0xFFFF] = (uint8_t)value; }

void rf5c_write(Rf5c *c, int reg, int v)
{
    v &= 0xFF;
    Rf5cCh *ch = &c->ch[c->sel];
    switch (reg) {
    case 0: ch->env = (uint8_t)v; break;
    case 1: ch->pan = (uint8_t)v; break;
    case 2: ch->step = (ch->step & 0xFF00) | (uint32_t)v; break;
    case 3: ch->step = (ch->step & 0x00FF) | ((uint32_t)v << 8); break;
    case 4: ch->loop = (ch->loop & 0xFF00) | (uint32_t)v; break;
    case 5: ch->loop = (ch->loop & 0x00FF) | ((uint32_t)v << 8); break;
    case 6:
        ch->start = (uint32_t)v << 8;
        if (!ch->on) ch->addr = ch->start << 11;
        break;
    case 7:
        c->enable = (v >> 7) & 1;
        if (v & 0x40) c->sel = v & 7; else c->bank = v & 15;
        break;
    case 8:
        for (int i = 0; i < 8; i++) {
            int on = ((~v) >> i) & 1;
            if (!on) c->ch[i].addr = c->ch[i].start << 11;
            c->ch[i].on = on;
        }
        break;
    default: break;
    }
}

static void chip_tick(Rf5c *c)
{
    int l = 0, r = 0;
    if (c->enable) {
        for (int i = 0; i < 8; i++) {
            Rf5cCh *ch = &c->ch[i];
            if (!ch->on) continue;
            int s = c->ram[(ch->addr >> 11) & 0xFFFF];
            if (s == 0xFF) {
                ch->addr = ch->loop << 11;
                s = c->ram[(ch->addr >> 11) & 0xFFFF];
                if (s == 0xFF) continue;
            }
            ch->addr += ch->step;
            int lv = (ch->env * (ch->pan & 15)) >> 5, rv = (ch->env * (ch->pan >> 4)) >> 5;
            int m = s & 0x7F;
            if (s & 0x80) { l += (m * lv) >> 5; r += (m * rv) >> 5; }
            else { l -= (m * lv) >> 5; r -= (m * rv) >> 5; }
        }
    }
    c->prev_l = c->last_l; c->prev_r = c->last_r;
    c->last_l = l * 32; c->last_r = r * 32;                 /* one DAC step of the PCM chip = one of the FM chip's (a step of 32 in the 14 bit FM scale), as for the voices */
}

int rf5c_active(const Rf5c *c)
{
    if (!c->enable) return 0;
    for (int i = 0; i < 8; i++) if (c->ch[i].on) return 1;
    return c->last_l || c->last_r || c->prev_l || c->prev_r;
}

void rf5c_run(Rf5c *c, int out_rate, int32_t *mixl, int32_t *mixr, int n)
{
    if (!rf5c_active(c)) return;
    uint32_t step = (uint32_t)(((uint64_t)RF5C_RATE << 16) / (uint32_t)out_rate);
    for (int i = 0; i < n; i++) {
        c->acc += step;
        while (c->acc >= 65536) { c->acc -= 65536; chip_tick(c); }
        int f = (int)(c->acc >> 8);                          /* 0-255: position between the previous and the last chip sample */
        mixl[i] += c->prev_l + (((c->last_l - c->prev_l) * f) >> 8);
        mixr[i] += c->prev_r + (((c->last_r - c->prev_r) * f) >> 8);
    }
}
