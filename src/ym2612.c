#include "ym2612.h"
#include <math.h>
#include <string.h>

#define EXP_LEN 6400                              /* log units (1/256 octave): beyond this the output is 0 */

static int s_ready;
static int16_t exp_mant[256];                     /* 8191 * 2^(-i/256); the octave is a shift */
static int16_t logsin[256];                       /* quarter wave, attenuation in 1/256 octave */
static const uint8_t dt_tab[4][32] = {
    { 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 },
    { 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3, 4, 4, 4, 5, 5, 6, 6, 7, 8, 8, 8, 8 },
    { 1, 1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3, 4, 4, 4, 5, 5, 6, 6, 7, 8, 8, 9, 10, 11, 12, 13, 14, 16, 16, 16, 16 },
    { 2, 2, 2, 2, 2, 3, 3, 3, 4, 4, 4, 5, 5, 6, 6, 7, 8, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 20, 22, 22, 22, 22 },
};
static const uint8_t eg_inc[17][8] = {
    { 0, 1, 0, 1, 0, 1, 0, 1 }, { 0, 1, 0, 1, 1, 1, 0, 1 }, { 0, 1, 1, 1, 0, 1, 1, 1 }, { 0, 1, 1, 1, 1, 1, 1, 1 },
    { 1, 1, 1, 1, 1, 1, 1, 1 }, { 1, 1, 1, 2, 1, 1, 1, 2 }, { 1, 2, 1, 2, 1, 2, 1, 2 }, { 1, 2, 2, 2, 1, 2, 2, 2 },
    { 2, 2, 2, 2, 2, 2, 2, 2 }, { 2, 2, 2, 4, 2, 2, 2, 4 }, { 2, 4, 2, 4, 2, 4, 2, 4 }, { 2, 4, 4, 4, 2, 4, 4, 4 },
    { 4, 4, 4, 4, 4, 4, 4, 4 }, { 4, 4, 4, 8, 4, 4, 4, 8 }, { 4, 8, 4, 8, 4, 8, 4, 8 }, { 4, 8, 8, 8, 4, 8, 8, 8 },
    { 8, 8, 8, 8, 8, 8, 8, 8 },
};
static const int lfo_period[8] = { 108, 77, 71, 67, 62, 44, 8, 5 };     /* samples per LFO counter step (128 steps a cycle) */
static const float pms_cents[8] = { 0, 3.4f, 6.7f, 10, 14, 20, 40, 80 };
static const int chain_of_slot[4] = { 0, 2, 1, 3 };                       /* register slot (+0 +4 +8 +12) -> operator in algorithm order */

void ym_init(void)
{
    if (s_ready) return;
    for (int i = 0; i < 256; i++) {
        double s = sin((i + 0.5) * M_PI / 512.0);
        logsin[i] = (int16_t)floor(-log2(s) * 256.0 + 0.5);
    }
    for (int t = 0; t < 256; t++) exp_mant[t] = (int16_t)floor(8191.0 * pow(2.0, -t / 256.0) + 0.5);
    s_ready = 1;
}

static int keycode(int fnum, int block)
{
    int n4 = (fnum >> 10) & 1;
    int n3 = n4 ? (((fnum >> 9) | (fnum >> 8) | (fnum >> 7)) & 1) : (((fnum >> 9) & (fnum >> 8) & (fnum >> 7)) & 1);
    return (block << 2) | (n4 << 1) | n3;
}

static void op_update_ksr(YmOp *o, int kc) { o->ksr = kc >> (3 - o->ks); }

static void op_set_pinc(YmOp *o, int fnum, int block, int kc)
{
    int base = (fnum << block) >> 1;
    int det = dt_tab[o->dt & 3][kc];
    base += (o->dt & 4) ? -det : det;
    base &= 0x1FFFF;
    o->pinc = o->mul ? (uint32_t)base * (uint32_t)o->mul : (uint32_t)base >> 1;
    op_update_ksr(o, kc);
}

static void ch_refresh(Ym *y, int c)
{
    YmCh *ch = &y->ch[c];
    ch->kc = keycode(ch->fnum, ch->block);
    if (c == 2 && y->ch3_special) {
        /* operators in algorithm order take A9 / AA / A8 / the channel frequency */
        static const int src[3] = { 1, 2, 0 };
        for (int i = 0; i < 3; i++) {
            int fn = y->sp_fnum[src[i]], bl = y->sp_block[src[i]];
            op_set_pinc(&ch->op[i], fn, bl, keycode(fn, bl));
        }
        op_set_pinc(&ch->op[3], ch->fnum, ch->block, ch->kc);
    } else {
        for (int i = 0; i < 4; i++) op_set_pinc(&ch->op[i], ch->fnum, ch->block, ch->kc);
    }
}

void ym_reset(Ym *y)
{
    ym_init();
    memset(y, 0, sizeof *y);
    for (int c = 0; c < 6; c++) {
        y->ch[c].pan = 3;
        for (int i = 0; i < 4; i++) {
            y->ch[c].op[i].att = 1023;
            y->ch[c].op[i].env = 1023;
            y->ch[c].op[i].tl = 127;
            y->ch[c].op[i].sl_att = 0;
        }
    }
}

static void key_on(YmOp *o)
{
    if (o->state == 0 || o->state == 4) {
        if (o->state == 0) o->phase = 0;
        int rate = o->ar ? 2 * o->ar + o->ksr : 0;
        if (rate > 63) rate = 63;
        if (rate >= 62) { o->att = 0; o->state = 2; o->env = o->tl << 3; }
        else o->state = 1;
    }
}

static void key_off(YmOp *o)
{
    if (o->state != 0) o->state = 4;
}

void ym_write(Ym *y, int port, int value)
{
    int bank = port >> 1;
    value &= 0xFF;
    if (!(port & 1)) { y->addr[bank] = value; return; }
    int r = y->addr[bank];
    y->reg[bank][r] = (uint8_t)value;
    if (r < 0x30) {
        if (bank) return;
        switch (r) {
        case 0x22: y->lfo_on = (value >> 3) & 1; y->lfo_rate = value & 7; if (!y->lfo_on) { y->lfo_cnt = 0; y->lfo_sub = 0; } break;
        case 0x27: {
            int sp = (value >> 6) != 0;
            if (sp != y->ch3_special) { y->ch3_special = sp; ch_refresh(y, 2); }
            break;
        }
        case 0x28: {
            int c = value & 7;
            if (c == 3 || c == 7) break;
            if (c > 3) c--;
            for (int i = 0; i < 4; i++) {
                YmOp *o = &y->ch[c].op[i];
                if (value & (0x10 << i)) key_on(o); else key_off(o);
            }
            break;
        }
        case 0x2A: y->dac = value; break;
        case 0x2B: y->dac_on = (value >> 7) & 1; break;
        }
        return;
    }
    int c = r & 3;
    if (c == 3) return;
    if (bank) c += 3;
    YmCh *ch = &y->ch[c];
    if (r < 0xA0) {
        YmOp *o = &ch->op[chain_of_slot[(r >> 2) & 3]];
        switch (r & 0xF0) {
        case 0x30: o->dt = (value >> 4) & 7; o->mul = value & 15; ch_refresh(y, c); break;
        case 0x40: o->tl = value & 0x7F; o->env = o->att + (o->tl << 3); if (o->env > 1023) o->env = 1023; break;
        case 0x50: o->ks = (value >> 6) & 3; o->ar = value & 0x1F; op_update_ksr(o, ch->kc); break;
        case 0x60: o->am = (value >> 7) & 1; o->d1r = value & 0x1F; break;
        case 0x70: o->d2r = value & 0x1F; break;
        case 0x80: o->sl = (value >> 4) & 15; o->sl_att = o->sl == 15 ? 992 : o->sl << 5; o->rr = value & 15; break;
        default: break;
        }
        return;
    }
    switch (r & 0xFC) {
    case 0xA0: ch->fnum = ((ch->fnum_hi & 7) << 8) | value; ch->block = (ch->fnum_hi >> 3) & 7; ch_refresh(y, c); break;
    case 0xA4: ch->fnum_hi = value; break;
    case 0xA8: {
        int i = r & 3;
        if (i < 3 && !bank) { y->sp_fnum[i] = ((y->sp_hi[i] & 7) << 8) | value; y->sp_block[i] = (y->sp_hi[i] >> 3) & 7; ch_refresh(y, 2); }
        break;
    }
    case 0xAC: { int i = r & 3; if (i < 3 && !bank) y->sp_hi[i] = value; break; }
    case 0xB0: ch->alg = value & 7; ch->fb = (value >> 3) & 7; break;
    case 0xB4: ch->pan = (value >> 6) & 3; ch->ams = (value >> 4) & 3; ch->pms = value & 7; break;
    default: break;
    }
}

/* ---------------------------------------------------------------- synthesis */
static inline int eg_inc_for(int rate, uint32_t cnt)
{
    if (rate <= 0) return 0;
    int r4 = rate >> 2;
    int shift = r4 >= 11 ? 0 : 11 - r4;
    if (cnt & ((1u << shift) - 1)) return 0;
    int row;
    if (r4 <= 11) row = rate & 3;
    else if (r4 == 12) row = 4 + (rate & 3);
    else if (r4 == 13) row = 8 + (rate & 3);
    else if (r4 == 14) row = 12 + (rate & 3);
    else row = 16;
    return eg_inc[row][(cnt >> shift) & 7];
}

static void eg_step(Ym *y)
{
    uint32_t cnt = y->eg_cnt++;
    for (int c = 0; c < 6; c++) {
        for (int i = 0; i < 4; i++) {
            YmOp *o = &y->ch[c].op[i];
            int rate, inc;
            switch (o->state) {
            case 1:
                rate = o->ar ? 2 * o->ar + o->ksr : 0;
                if (rate > 63) rate = 63;
                inc = eg_inc_for(rate, cnt);
                if (inc) {
                    o->att += ((~o->att) * inc) >> 4;
                    if (o->att <= 0) { o->att = 0; o->state = 2; }
                }
                break;
            case 2:
                rate = o->d1r ? 2 * o->d1r + o->ksr : 0;
                if (rate > 63) rate = 63;
                inc = eg_inc_for(rate, cnt);
                o->att += inc;
                if (o->att >= o->sl_att) { o->state = 3; }
                if (o->att > 1023) o->att = 1023;
                break;
            case 3:
                rate = o->d2r ? 2 * o->d2r + o->ksr : 0;
                if (rate > 63) rate = 63;
                inc = eg_inc_for(rate, cnt);
                o->att += inc;
                if (o->att > 1023) o->att = 1023;
                break;
            case 4:
                rate = 4 * o->rr + 2 + o->ksr;
                if (rate > 63) rate = 63;
                inc = eg_inc_for(rate, cnt);
                o->att += inc;
                if (o->att >= 1023) { o->att = 1023; o->state = 0; }
                break;
            default: break;
            }
            int e = o->att + (o->tl << 3);
            o->env = e > 1023 ? 1023 : e;
        }
    }
}

static inline int op_calc(const YmOp *o, int env, int pm)
{
    if (env >= 1023) return 0;
    int idx = (int)((o->phase >> 10) & 1023);
    int j = (idx + pm) & 1023;
    int q = j & 255;
    int t = logsin[(j & 256) ? 255 - q : q] + (env << 2);
    if (t >= EXP_LEN) return 0;
    int a = exp_mant[t & 255] >> (t >> 8);
    return (j & 512) ? -a : a;
}

static void lfo_step(Ym *y)
{
    if (!y->lfo_on) {
        y->lfo_am = 0;
        for (int c = 0; c < 6; c++) y->pm_ofs[c] = 0;
        return;
    }
    if (++y->lfo_sub < lfo_period[y->lfo_rate]) return;
    y->lfo_sub = 0;
    y->lfo_cnt = (y->lfo_cnt + 1) & 127;
    int cnt = y->lfo_cnt;
    y->lfo_am = (cnt < 64 ? cnt : 127 - cnt) * 2;
    int tri = cnt < 32 ? cnt : cnt < 96 ? 64 - cnt : cnt - 128;       /* -32 .. 32 */
    for (int c = 0; c < 6; c++) {
        int p = y->ch[c].pms;
        y->pm_ofs[c] = p ? (int)((pow(2.0, pms_cents[p] * (tri / 32.0) / 1200.0) - 1.0) * 4096.0) : 0;
    }
}

void ym_run(Ym *y, int16_t *out, int n)
{
    static const int ams_shift[4] = { 8, 3, 1, 0 };
    for (int s = 0; s < n; s++) {
        if (++y->eg_sub >= 3) { y->eg_sub = 0; eg_step(y); }
        lfo_step(y);
        const int am = y->lfo_am;
        const int *pm_ofs = y->pm_ofs;
        int l = 0, r = 0;
        for (int c = 0; c < 6; c++) {
            YmCh *ch = &y->ch[c];
            if (!(ch->op[0].state | ch->op[1].state | ch->op[2].state | ch->op[3].state) && !(c == 5 && y->dac_on)) continue;   /* silent: nothing to compute */
            int env[4];
            int amadd = ch->ams ? am >> ams_shift[ch->ams] : 0;
            for (int i = 0; i < 4; i++) {
                const YmOp *o = &ch->op[i];
#ifdef YM_NOCACHE
                int e = o->att + (o->tl << 3);
                if (e > 1023) e = 1023;
#else
                int e = o->env;
#endif
                if (amadd && o->am) { e += amadd; if (e > 1023) e = 1023; }
                env[i] = e;
            }
            int fbm = ch->fb ? (ch->o1[0] + ch->o1[1]) >> (10 - ch->fb) : 0;
            int o0 = op_calc(&ch->op[0], env[0], fbm), o1, o2, o3, v;
            ch->o1[1] = ch->o1[0];
            ch->o1[0] = o0;
            switch (ch->alg) {
            case 0: o1 = op_calc(&ch->op[1], env[1], o0 >> 1); o2 = op_calc(&ch->op[2], env[2], o1 >> 1); o3 = op_calc(&ch->op[3], env[3], o2 >> 1); v = o3; break;
            case 1: o1 = op_calc(&ch->op[1], env[1], 0); o2 = op_calc(&ch->op[2], env[2], (o0 + o1) >> 1); o3 = op_calc(&ch->op[3], env[3], o2 >> 1); v = o3; break;
            case 2: o1 = op_calc(&ch->op[1], env[1], 0); o2 = op_calc(&ch->op[2], env[2], o1 >> 1); o3 = op_calc(&ch->op[3], env[3], (o0 + o2) >> 1); v = o3; break;
            case 3: o1 = op_calc(&ch->op[1], env[1], o0 >> 1); o2 = op_calc(&ch->op[2], env[2], 0); o3 = op_calc(&ch->op[3], env[3], (o1 + o2) >> 1); v = o3; break;
            case 4: o1 = op_calc(&ch->op[1], env[1], o0 >> 1); o2 = op_calc(&ch->op[2], env[2], 0); o3 = op_calc(&ch->op[3], env[3], o2 >> 1); v = o1 + o3; break;
            case 5: o1 = op_calc(&ch->op[1], env[1], o0 >> 1); o2 = op_calc(&ch->op[2], env[2], o0 >> 1); o3 = op_calc(&ch->op[3], env[3], o0 >> 1); v = o1 + o2 + o3; break;
            case 6: o1 = op_calc(&ch->op[1], env[1], o0 >> 1); o2 = op_calc(&ch->op[2], env[2], 0); o3 = op_calc(&ch->op[3], env[3], 0); v = o1 + o2 + o3; break;
            default: o1 = op_calc(&ch->op[1], env[1], 0); o2 = op_calc(&ch->op[2], env[2], 0); o3 = op_calc(&ch->op[3], env[3], 0); v = o0 + o1 + o2 + o3; break;
            }
            if (c == 5 && y->dac_on) v = (y->dac - 128) << 6;
            if (v > 8191) v = 8191;
            if (v < -8192) v = -8192;
            if (ch->pan & 2) l += v;
            if (ch->pan & 1) r += v;
            for (int i = 0; i < 4; i++) {
                YmOp *o = &ch->op[i];
                uint32_t inc = o->pinc;
                if (pm_ofs[c]) inc = (uint32_t)((int64_t)inc + (((int64_t)inc * pm_ofs[c]) >> 12));
                o->phase = (o->phase + inc) & 0xFFFFF;
            }
        }
        l *= 2; r *= 2;
        out[2 * s] = (int16_t)(l > 32767 ? 32767 : l < -32768 ? -32768 : l);
        out[2 * s + 1] = (int16_t)(r > 32767 ? 32767 : r < -32768 ? -32768 : r);
    }
}
