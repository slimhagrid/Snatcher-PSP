#ifndef YM2612_H
#define YM2612_H
#include <stdint.h>

/* YM2612 (OPN2) FM synthesizer, Mega Drive / Genesis. Written from the chip's documented behaviour (phase generator with detune and multiple, 10 bit
 * envelope generator clocked every third sample, log-sine / exponent ROM arithmetic, feedback, 8 algorithms, LFO, DAC, channel 3 special mode);
 * no SSG-EG and no timers (the Snatcher sequencer uses neither).  One call of ym_run produces samples at the native rate (clock / 144). */
#define YM_CLOCK 7670453
#define YM_RATE (YM_CLOCK / 144)                 /* 53267 Hz */

typedef struct {
    uint32_t phase;                              /* 20 bit phase accumulator */
    uint32_t pinc;                               /* current phase increment (before LFO) */
    int dt, mul, tl, ks, ar, d1r, d2r, rr, sl, am;
    int state;                                   /* 0 release finished / idle, 1 attack, 2 decay, 3 sustain, 4 release */
    int att;                                     /* 10 bit attenuation, 0 = loudest */
    int sl_att;
    int env;                                     /* min(1023, att + 8 * tl): refreshed when the envelope steps or TL is written */
    int ksr;                                     /* key scale offset */
    int out;
} YmOp;

typedef struct {
    YmOp op[4];                                  /* in algorithm order: op[0] feeds op[1] in algorithm 0 */
    int fnum, block, kc;                         /* normal frequency */
    int alg, fb, pan, ams, pms;
    int o1[2];                                   /* operator 1 outputs of the last two samples (feedback) */
    int fnum_hi;                                 /* latched by the $A4 write */
} YmCh;

typedef struct {
    YmCh ch[6];
    int addr[2];
    uint8_t reg[2][256];
    int dac_on, dac;
    int lfo_on, lfo_rate, lfo_cnt, lfo_sub, lfo_am, pm_ofs[6];
    int ch3_special;
    int sp_fnum[3], sp_block[3], sp_hi[3];       /* channel 3 per-operator frequencies */
    int eg_sub;                                  /* sample counter modulo 3 */
    uint32_t eg_cnt;
} Ym;

void ym_init(void);                              /* builds the tables once */
void ym_reset(Ym *y);
void ym_write(Ym *y, int port, int value);       /* port 0 / 2: address (bank 0 / 1), 1 / 3: data */
void ym_run(Ym *y, int16_t *out, int n);         /* n stereo frames, interleaved L R */

#endif
