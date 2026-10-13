#include <pspkernel.h>
#include <pspctrl.h>
#include <pspdisplay.h>
#include <pspgu.h>
#include <pspge.h>
#include <pspiofilemgr.h>
#include <string.h>
#include "gfx.h"

static unsigned int __attribute__((aligned(16))) list[65536];
uint32_t __attribute__((aligned(16))) texbuf[VDP_STRIDE * 256];
unsigned draw_off = 0;

void gu_setup(void)
{
    void *fbp0 = (void *)0;
    void *fbp1 = (void *)FB_BYTES;
    void *zbp = (void *)(FB_BYTES * 2);
    sceGuInit();
    sceGuStart(GU_DIRECT, list);
    sceGuDrawBuffer(GU_PSM_8888, fbp0, BUF_W);
    sceGuDispBuffer(SCR_W, SCR_H, fbp1, BUF_W);
    sceGuDepthBuffer(zbp, BUF_W);
    sceGuOffset(2048 - SCR_W / 2, 2048 - SCR_H / 2);
    sceGuViewport(2048, 2048, SCR_W, SCR_H);
    sceGuDepthRange(65535, 0);
    sceGuScissor(0, 0, SCR_W, SCR_H);
    sceGuEnable(GU_SCISSOR_TEST);
    sceGuFinish();
    sceGuSync(0, 0);
    sceDisplayWaitVblankStart();
    sceGuDisplay(GU_TRUE);
    draw_off = 0;
}

void swap(void)
{
    sceGuSwapBuffers();
    draw_off ^= FB_BYTES;
}

typedef struct { float u, v, x, y, z; } SpriteVert;

/* Draw the (w x h) texel window of texbuf into the screen rectangle (dx, dy, dw, dh). */
void draw_tex(int w, int h, int dx, int dy, int dw, int dh, int linear)
{
    sceGuStart(GU_DIRECT, list);
    sceGuClearColor(0xff101010);
    sceGuClear(GU_COLOR_BUFFER_BIT);
    sceKernelDcacheWritebackRange(texbuf, (unsigned)(h * VDP_STRIDE * 4));       /* only the rows the picture covers */
    sceGuEnable(GU_TEXTURE_2D);
    sceGuTexMode(GU_PSM_8888, 0, 0, 0);
    sceGuTexImage(0, VDP_STRIDE, 256, VDP_STRIDE, texbuf);
    sceGuTexFunc(GU_TFX_REPLACE, GU_TCC_RGBA);
    sceGuTexFilter(linear ? GU_LINEAR : GU_NEAREST, linear ? GU_LINEAR : GU_NEAREST);
    sceGuTexWrap(GU_CLAMP, GU_CLAMP);
    sceGuDisable(GU_BLEND);
    SpriteVert *v = (SpriteVert *)sceGuGetMemory(2 * sizeof(SpriteVert));
    v[0] = (SpriteVert){ 0.0f, 0.0f, (float)dx, (float)dy, 0.0f };
    v[1] = (SpriteVert){ (float)w, (float)h, (float)(dx + dw), (float)(dy + dh), 0.0f };
    sceGuDrawArray(GU_SPRITES, GU_TEXTURE_32BITF | GU_VERTEX_32BITF | GU_TRANSFORM_2D, 2, 0, v);
    sceGuDisable(GU_TEXTURE_2D);
    sceGuFinish();
    sceGuSync(0, 0);
}

void dest_rect(int mode, int w, int h, int *dx, int *dy, int *dw, int *dh)
{
    switch (mode) {
    case 0: *dw = SCR_H * 4 / 3; *dh = SCR_H; break;                    /* the TV shape: 256x224 shown at 4:3 */
    case 1: *dw = w * SCR_H / h; *dh = SCR_H; break;                    /* square pixels, as tall as the screen */
    case 2: *dw = w; *dh = h; break;                                    /* 1:1 */
    default: *dw = SCR_W; *dh = SCR_H; break;                           /* stretch */
    }
    *dx = (SCR_W - *dw) / 2;
    *dy = (SCR_H - *dh) / 2;
}

const char *const SCALE_NAME[4] = { "4:3", "pixel aspect", "1:1", "stretch" };

void dump_view(const char *file, int rw, int rh)
{
    const unsigned *fb = (const unsigned *)(((unsigned)sceGeEdramGetAddr() | 0x40000000u) + draw_off);   /* uncached view of VRAM */
    SceUID fd = sceIoOpen(file, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
    if (fd < 0) return;
    static unsigned char row[SCR_W * 3];
    for (int y = 0; y < rh; y++) {
        for (int x = 0; x < rw; x++) {
            unsigned p = fb[y * BUF_W + x];
            row[x * 3 + 0] = p & 0xff;
            row[x * 3 + 1] = (p >> 8) & 0xff;
            row[x * 3 + 2] = (p >> 16) & 0xff;
        }
        sceIoWrite(fd, row, (unsigned)(rw * 3));
    }
    sceIoClose(fd);
}

void note(const char *file, const char *text)
{
    SceUID fd = sceIoOpen(file, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
    if (fd >= 0) { sceIoWrite(fd, text, strlen(text)); sceIoClose(fd); }
}

