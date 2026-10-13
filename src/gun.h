#ifndef GUN_H
#define GUN_H
#include <stdint.h>
#include "anim.h"

/* The shooting stages (script call SYS 4 n, queue command $18) and their clean-up (SYS 3, $1F): the original sub CPU module $11E00-$13400, translated
 * to C by tools/m68k2c.py (src/gun_gen.c) and run here on a small memory image. The objects it moves are the scene's own (anim.c); the sub CPU
 * variables it and the scripts share (SYS 5 / SYS 6: $7908 ... $7918, $7972 ...) live in `ram`, a 64 KB big-endian image of the sub CPU's low RAM. */
typedef struct {
    uint8_t held;          /* $7990: logical pad bits held: 0 up, 1 down, 2 left, 3 right, 4 B, 5 C (fire), 6 A (draw / holster), 7 START */
    uint8_t press;         /* $7991 / $7985: bits that went down this frame */
    int gun_x, gun_y;      /* $798A / $798B: aim position (screen x 0-255, picture row 0-127) when the Justifier flag $7972 is set */
} GunInput;

void gun_set_subcode(const uint8_t *image, uint32_t len);        /* SUBCODE.BIN as loaded at $D400: the stage tables are read from it */
void gun_begin(Scene *sc, uint8_t *ram, int mode);               /* SYS 4 n: $78E0 = n ..., the module runs from the next frame */
int gun_frame(Scene *sc, uint8_t *ram, const GunInput *in, int voice_playing);     /* one call of $1208E; 1 while the stage runs, 0 when it ended */
int gun_cleanup_frame(Scene *sc, uint8_t *ram);                  /* SYS 3: one call of $13150; 1 when done */

#endif
