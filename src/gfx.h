#ifndef GFX_H
#define GFX_H
#include <stdint.h>
#include "vdp.h"

/* PSP display plumbing shared by the viewer and the game: a 256x224 software texture drawn scaled by the GE. */
#define BUF_W 512
#define SCR_W 480
#define SCR_H 272
#define FB_BYTES (BUF_W * SCR_H * 4)

extern uint32_t texbuf[VDP_STRIDE * 256];
extern unsigned draw_off;                        /* VRAM offset of the buffer the GE is drawing into */
extern const char *const SCALE_NAME[4];

void gu_setup(void);
void swap(void);
void draw_tex(int w, int h, int dx, int dy, int dw, int dh, int linear);
void dest_rect(int mode, int w, int h, int *dx, int *dy, int *dw, int *dh);
void dump_view(const char *file, int rw, int rh);
void note(const char *file, const char *text);

#endif
