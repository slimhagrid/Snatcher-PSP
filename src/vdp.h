#ifndef VDP_H
#define VDP_H
#include <stdint.h>

/* The Mega Drive VDP memories the game draws with, and a software renderer for them (planes A / B; sprites come with the object data).
 * Mirrors tools/vdpview.py, which is the reference the on-device self-test is compared against. */
/* a stretch of scanlines with its own scroll state (the effect engine's horizontal interrupts: src/fx.c): valid from `line` to the next stretch */
typedef struct { int line; int vs[2]; int hs[2]; int disp; } VdpSeg;
#define VDP_MAX_SEG 16

typedef struct {
    uint8_t vram[0x10000];
    uint8_t cram[128];                   /* 64 big-endian words 0000BBB0GGG0RRR0 */
    uint8_t vsram[0x50];
    uint8_t reg[24];
    int nseg;                            /* raster stretches of the effect engine (0 = none): vertical scroll of both planes, horizontal scroll words (full-screen mode), display on / off */
    VdpSeg seg[VDP_MAX_SEG];
    int split_line;                      /* the H-int the dialogue window uses: from this scanline on (0 = off) the vertical scroll is split_vs[k] (-1 = unchanged) */
    int split_vs[2];
} Vdp;

#define VDP_A 1
#define VDP_B 2
#define VDP_S 4                           /* sprites */
#define VDP_STRIDE 512                   /* texels per output row */

void vdp_reset(Vdp *v);                  /* clears memories, sets the layout the converted scenes assume (A=$E000, B=$C000, 32x64, 256 wide) */
void vdp_solid_tile(Vdp *v);             /* tile $FF = solid colour 7 (black) */
void vdp_window_init(Vdp *v);            /* the part of the dialogue window set-up ($13D4E) the picture depends on: tile $FF solid */
void vdp_window_split(Vdp *v, int style);/* style 0: scanline 144, both planes scroll to row 50; 1: 160, plane A (camera mode $14); 2+: 168 (mode $16); -1 = no window */
void vdp_screen_size(const Vdp *v, int *w, int *h);
uint32_t vdp_rgba(const Vdp *v, int cram_index);                        /* ABGR as the GE wants it */
void vdp_render(const Vdp *v, uint32_t *out, int layers);               /* w x h picture into out (row stride VDP_STRIDE) */
void vdp_tile_sheet(const Vdp *v, uint32_t *out, int first_row, int line);   /* 32 tiles per row, 28 rows from first_row, palette line */

#endif
