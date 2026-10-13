#ifndef RF5C_H
#define RF5C_H
#include <stdint.h>

/* Ricoh RF5C164 eight channel PCM chip (Sega CD): 64 KB wave RAM, sign-magnitude 8 bit samples, $FF loop marker. 12.5 MHz / 384 = 32552 Hz. */
#define RF5C_RATE 32552

typedef struct {
    uint8_t env, pan;
    uint32_t step;               /* frequency delta, 5.11 fixed point */
    uint32_t start, loop;        /* byte addresses (start = ST << 8) */
    uint32_t addr;               /* 21.11 fixed point byte address */
    int on;
} Rf5cCh;

typedef struct {
    Rf5cCh ch[8];
    uint8_t *ram;                /* 64 KB wave RAM (owned by the caller) */
    int enable, sel, bank;
    uint32_t acc;                /* output / chip rate phase, 16.16 */
    int last_l, last_r, prev_l, prev_r;
} Rf5c;

void rf5c_reset(Rf5c *c, uint8_t *ram);
int rf5c_active(const Rf5c *c);                /* any channel playing */
void rf5c_write(Rf5c *c, int reg, int value);           /* registers 0-8 */
void rf5c_ram_write(Rf5c *c, int index, int value);     /* index = bank * 4096 + offset */
void rf5c_run(Rf5c *c, int out_rate, int32_t *mixl, int32_t *mixr, int n);   /* adds n samples */

#endif
