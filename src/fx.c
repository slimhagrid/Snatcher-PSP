#include <string.h>
#include "fx.h"

/* See fx.h. The translated main-program code (fx_gen.c) runs on a 64 KB image of the main CPU's work RAM / code space ($FF0000-$FFFFFF); the gate array registers
 * it reads ($A12026-$A1202D: the camera) and the VDP ports ($C00000 / $C00004) are modelled here. */

typedef struct { uint32_t d[8], a[8], pc; unsigned x, n, z, v, c; } Cpu;

static struct {
    uint8_t mram[0x10000];
    Vdp *vdp;
    uint32_t first;                  /* VDP control port: first word of a two-word command */
    int pending;
    uint32_t code, addr;
    uint16_t ga26, ga28, ga2a, ga2c;
    uint16_t hint_vec;               /* $A12006: the H-int vector (low 16 bits) */
    int req_a, mode_b, clear_req;    /* the sub CPU's $8F0A / $8F0B / $8F0C: scroll mode A request, mode B, clear request ($FF / $FC) */
    unsigned mbx_a, mbx_b;           /* what the sub CPU's last frame left in the mailbox ($B6408 / $B640C) for the main CPU's next V-int */
    int keep;                        /* frames to go on after the engine went idle: the uploader writes the registers the last tick restored */
    int fc_pending, age;             /* an idle engine skipped the clear request of a scene change; frames since that scene change */
    int inited;
} X;

#define SENTINEL 0xFFFF00u

static unsigned ram16(unsigned a) { return (X.mram[(a - 0xFF0000) & 0xFFFF] << 8) | X.mram[(a - 0xFF0000 + 1) & 0xFFFF]; }
static void set16(unsigned a, unsigned v) { X.mram[(a - 0xFF0000) & 0xFFFF] = (uint8_t)(v >> 8); X.mram[(a - 0xFF0000 + 1) & 0xFFFF] = (uint8_t)v; }

/* ---- the VDP ports ---------------------------------------------------------------------------------------------------------------------------- */
static void vdp_ctrl(uint32_t w)
{
    Vdp *v = X.vdp;
    if (X.pending) {
        X.pending = 0;
        X.addr = (X.first & 0x3FFF) | ((w & 3) << 14);
        X.code = ((X.first >> 14) & 3) | ((w >> 2) & 0x3C);
        return;
    }
    if ((w & 0xC000) == 0x8000) {
        unsigned r = (w >> 8) & 0x1F;
        if (r < 24) v->reg[r] = (uint8_t)w;
        return;
    }
    X.first = w;
    X.pending = 1;
}

static void vdp_data(uint32_t w)
{
    Vdp *v = X.vdp;
    unsigned c = X.code & 0xF, a;
    if (c == 1) {
        a = X.addr & 0xFFFF;
        if (a & 1) { v->vram[a - 1] = (uint8_t)w; v->vram[a] = (uint8_t)(w >> 8); }
        else { v->vram[a] = (uint8_t)(w >> 8); v->vram[a + 1] = (uint8_t)w; }
    } else if (c == 3) {
        a = X.addr & 0x7E;
        v->cram[a] = (uint8_t)(w >> 8); v->cram[a + 1] = (uint8_t)w;
    } else if (c == 5) {
        a = X.addr & 0x7E;
        if (a < 0x50) { v->vsram[a] = (uint8_t)(w >> 8); v->vsram[a + 1] = (uint8_t)w; }
    }
    X.addr = (X.addr + v->reg[15]) & 0xFFFF;
}

/* ---- memory seen by the translated code -------------------------------------------------------------------------------------------------------- */
static uint32_t R8(uint32_t a)
{
    a &= 0xFFFFFF;
    if (a >= 0xFF0000) return X.mram[a & 0xFFFF];
    return 0;
}

static uint32_t R16(uint32_t a)
{
    a &= 0xFFFFFF;
    if (a >= 0xFF0000) return (X.mram[a & 0xFFFF] << 8) | X.mram[(a + 1) & 0xFFFF];
    switch (a) {
    case 0xA12026: return X.ga26;
    case 0xA12028: return X.ga28;
    case 0xA1202A: return X.ga2a;
    case 0xA1202C: return X.ga2c;
    case 0xC00004: return 0x0200;
    default: return 0;
    }
}

static uint32_t R32(uint32_t a) { return (R16(a) << 16) | R16(a + 2); }

static void W8(uint32_t a, uint32_t v)
{
    a &= 0xFFFFFF;
    if (a >= 0xFF0000) X.mram[a & 0xFFFF] = (uint8_t)v;
}

static void W16(uint32_t a, uint32_t v)
{
    a &= 0xFFFFFF;
    if (a >= 0xFF0000) { X.mram[a & 0xFFFF] = (uint8_t)(v >> 8); X.mram[(a + 1) & 0xFFFF] = (uint8_t)v; return; }
    if (a == 0xC00004) { vdp_ctrl(v & 0xFFFF); return; }
    if (a == 0xC00000) { vdp_data(v & 0xFFFF); return; }
    if (a == 0xA12006) { X.hint_vec = (uint16_t)v; return; }
}

static void W32(uint32_t a, uint32_t v)
{
    a &= 0xFFFFFF;
    if (a >= 0xFF0000) { W16(a, v >> 16); W16(a + 2, v); return; }
    if (a == 0xC00004) { vdp_ctrl(v >> 16); vdp_ctrl(v & 0xFFFF); return; }
    if (a == 0xC00000) { vdp_data(v >> 16); vdp_data(v & 0xFFFF); return; }
}

#define DIV0() do { } while (0)
#ifdef FX_HOSTTRACE
static int g_trace;
#define GTRACE(a) do { if (g_trace) printf("%X ", (a)); } while (0)
#else
#define GTRACE(a) ((void)0)
#endif

static int HLE(Cpu *c, uint32_t pc)
{
    (void)c;
    (void)pc;
    return 0;                                   /* the sentinel return address, or code outside the translated region: stop */
}

#include "fx_gen.c"

/* run the routine at `entry` until it returns; `rte` = the routine ends with rte (an interrupt handler: a status register word below the return address) */
static void run_at(uint32_t entry, int rte)
{
    Cpu c;
    memset(&c, 0, sizeof c);
    c.a[7] = 0xFFFF80u;
    c.a[7] -= 4; W32(c.a[7], SENTINEL);
    if (rte) { c.a[7] -= 2; W16(c.a[7], 0); }
    c.pc = entry;
    fx_translated(&c);
}

/* ---- public ------------------------------------------------------------------------------------------------------------------------------------ */
void fx_init(void)
{
    memset(&X, 0, sizeof X);
    memcpy(X.mram + (FX_IMAGE_BASE - 0xFF0000), fx_image, sizeof fx_image);
    set16(0xFFEF00, 0x8004);                    /* the VDP register shadows the engine writes back ($FF1584) */
    set16(0xFFEF02, 0x8164);
    set16(0xFFEF04, 0x9011);
    set16(0xFFEF06, 0x8B00);
    set16(0xFFEF08, 0x8C00);
    X.hint_vec = 0x0C4A;
    X.inited = 1;
}

static int engine_busy(void)
{
    return ram16(0xFFE060) || ram16(0xFFE070) || ram16(0xFFE078) || ram16(0xFFE06C) || X.mbx_a || X.mbx_b;
}

/* scene change ($F5E8 sends $F3F8 with $FC): when an effect is still running, the engine is told to clear; an idle engine needs nothing, but the sub CPU's clear
 * request still takes the first mailbox slot, so a mode requested in the first frame of the scene arrives one frame later (fc_pending) */
void fx_scene_change(void)
{
    if (!X.inited) fx_init();
    X.req_a = 0;
    X.mode_b = 0;
    X.clear_req = engine_busy() ? 0xFC : 0;
    X.fc_pending = !X.clear_req;
    X.age = 0;
}

void fx_step(void)
{
    if (X.age < 1000) X.age++;
}

void fx_command(int d)
{
    if (!X.inited) fx_init();
    d &= 0xFF;
    if (d == 1 || d == 2) return;                    /* camera modes: the scene code (anim.c) models them */
    if (d == 0xFF || d == 0xFC) { X.req_a = 0; X.mode_b = 0; X.clear_req = engine_busy() ? d : 0; return; }
    if (X.fc_pending && X.age == 0) X.clear_req = 0xFC;
    X.fc_pending = 0;
    if (d == 0xFD || d < 7) { X.mode_b = d; return; }
    X.req_a = d;
}

int fx_active(void)
{
    if (!X.inited) return 0;
    return X.req_a || X.mode_b || X.clear_req || engine_busy() || X.keep > 0;
}

typedef struct { int vs[2], hs[2], disp, r11; } Snap;

static Snap snap(const Vdp *v)
{
    Snap s;
    unsigned hb = (unsigned)(v->reg[13] & 0x3F) << 10;
    s.vs[0] = ((v->vsram[0] << 8) | v->vsram[1]) & 0x3FF;
    s.vs[1] = ((v->vsram[2] << 8) | v->vsram[3]) & 0x3FF;
    s.hs[0] = ((v->vram[hb] << 8) | v->vram[hb + 1]) & 0x3FF;
    s.hs[1] = ((v->vram[hb + 2] << 8) | v->vram[hb + 3]) & 0x3FF;
    s.disp = (v->reg[1] & 0x40) != 0;
    s.r11 = v->reg[11];
    return s;
}

static int snap_eq(const Snap *a, const Snap *b) { return !memcmp(a, b, sizeof *a); }

static void add_seg(Vdp *v, int line, const Snap *s)
{
    if (v->nseg >= VDP_MAX_SEG) return;
    VdpSeg *g = &v->seg[v->nseg++];
    g->line = line;
    g->vs[0] = s->vs[0]; g->vs[1] = s->vs[1];
    g->hs[0] = s->hs[0]; g->hs[1] = s->hs[1];
    g->disp = s->disp;
}

void fx_frame(Vdp *v, const FxCamera *cam)
{
    if (!X.inited) fx_init();
    X.vdp = v;
    X.ga26 = (uint16_t)cam->ax; X.ga28 = (uint16_t)cam->ay; X.ga2a = (uint16_t)cam->bx; X.ga2c = (uint16_t)cam->by;
    /* the main CPU's V-int, in its order: frame counter, the E06C set-up ($FF08E4 / $FF0AD4), the scroll uploader ($FF3CAA), the mailbox ($FF320A), the engine ($FF332C) */
    set16(0xFFE020, ram16(0xFFE020) + 1);
    vdp_ctrl(ram16(0xFFEF00));
    if (ram16(0xFFE06C) || ram16(0xFFE036)) run_at(0xFF0AD4, 0);
    run_at(0xFF3CAA, 0);
    if (X.mbx_a) X.mram[0xE060] = (uint8_t)X.mbx_a;
    if (X.mbx_b) X.mram[0xE070] = (uint8_t)X.mbx_b;
    X.mbx_a = X.mbx_b = 0;
    run_at(0xFF332C, 0);
    /* the horizontal interrupts of the frame (as tools/hintview.py plays them): a stretch begins after every H-int that changed what the picture depends on */
    v->nseg = 0;
    Snap cur = snap(v);
    add_seg(v, 0, &cur);
    if (v->reg[0] & 0x10) {
        int counter = v->reg[10];
        uint32_t vec = 0xFF0000u | X.hint_vec;
        for (int line = 0; line < 224; line++) {
            if (--counter < 0) {
                counter = v->reg[10];
                if (!(v->reg[0] & 0x10)) continue;
                run_at(vec, 1);
                Snap s = snap(v);
                if (!snap_eq(&s, &cur)) {
                    cur = s;
                    if (line + 1 < 224) add_seg(v, line + 1, &cur);
                }
            }
        }
    }
    if (engine_busy()) X.keep = 2;
    else if (X.keep > 0) X.keep--;
    /* the sub CPU's frame ($F446 -> $B6408 / $B640C) follows the main CPU's V-int: a clear request replaces everything, else the mode requests go once */
    if (X.clear_req) { X.mbx_b = (unsigned)X.clear_req; X.clear_req = 0; }      /* $F3D6: the clear request goes alone, the mode requests follow in the next frame */
    else {
        if (X.req_a) { X.mbx_a = (unsigned)X.req_a; X.req_a = 0; }
        if (X.mode_b) { X.mbx_b = (unsigned)X.mode_b; X.mode_b = 0; }          /* $F470 area: clr.w $8F0A clears both request bytes: one delivery per command */
    }
}

/* test hooks (work/fx_test.c) */
uint8_t *fx_test_ram(void) { return X.mram; }
