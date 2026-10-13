#ifndef PSG_H
#define PSG_H
#include <stdint.h>

/* SN76489 programmable sound generator (Mega Drive): three square tones and a noise channel. Clock 3579545 Hz, divided by 16. */
#define PSG_CLOCK 3579545

typedef struct {
    int tone[4];                 /* 10 bit tone dividers (noise: control bits 0-2) */
    int vol[4];                  /* attenuation 0-15 (15 = off) */
    int cnt[4], out[4];
    int latch;                   /* channel and type of the last latch byte */
    int lfsr;
    uint32_t acc;                /* chip ticks owed, 16.16 */
} Psg;

void psg_reset(Psg *p);
int psg_active(const Psg *p);                 /* any channel audible */
void psg_write(Psg *p, int value);
void psg_run(Psg *p, int out_rate, int32_t *mix, int n);   /* adds n mono samples at out_rate Hz to mix[] */

#endif
