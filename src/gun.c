#include <string.h>
#include "gun.h"

typedef struct { uint32_t d[8], a[8], pc; unsigned x, n, z, v, c; } Cpu;

/* ---- the memory the translated code sees --------------------------------------------------------------------------------------------------- */
static struct {
    Scene *sc;
    uint8_t *ram;                       /* low RAM $0000-$FFFF as the scripts and the module share it (big endian) */
    const uint8_t *sys;                 /* SUBCODE at $D400 */
    uint32_t sys_len;
    uint8_t ga[0x100];
    uint8_t snd[0x20];                  /* $15110-$1512F: the sound driver's status words ($1511E bit 3 = a PCM sound plays) */
} E;

#define SENTINEL 0x00FFFF00u
#define OBJ_FIRST 0x7A00u
#define OBJ_END 0x8E00u

/* object bytes: the fields anim.c models are read / written through the AnimObj, everything else lives in raw[] */
static const struct { uint8_t off, size; } FLD[] = {
    { 0x00, 2 }, { 0x04, 2 }, { 0x06, 2 }, { 0x08, 2 }, { 0x0A, 2 }, { 0x0C, 2 }, { 0x16, 1 }, { 0x18, 2 }, { 0x1C, 1 }, { 0x20, 4 }, { 0x25, 1 },
    { 0x26, 1 }, { 0x27, 1 }, { 0x28, 2 }, { 0x2A, 2 }, { 0x2E, 4 }, { 0x32, 4 }, { 0x36, 4 }, { 0x40, 4 }, { 0x44, 4 }, { 0x48, 2 }, { 0x4A, 2 },
    { 0x4C, 2 }, { 0x4E, 1 }, { 0x4F, 1 },
};

static uint32_t fld_get(const AnimObj *o, int off)
{
    switch (off) {
    case 0x00: return (uint32_t)o->act & 0xFFFF;
    case 0x04: return (uint32_t)o->w4 & 0xFFFF;
    case 0x06: return ((uint32_t)o->x >> 16) & 0xFFFF;
    case 0x08: return (uint32_t)o->x & 0xFFFF;
    case 0x0A: return ((uint32_t)o->y >> 16) & 0xFFFF;
    case 0x0C: return (uint32_t)o->y & 0xFFFF;
    case 0x16: return (uint32_t)o->p16 & 0xFF;
    case 0x18: return (uint32_t)o->p18 & 0xFFFF;
    case 0x1C: return (uint32_t)o->f1c & 0xFF;
    case 0x20: return o->cdwait;
    case 0x25: return (uint32_t)o->f25 & 0xFF;
    case 0x26: return (uint32_t)o->f26 & 0xFF;
    case 0x27: return (uint32_t)o->f27 & 0xFF;
    case 0x28: return o->i28 & 0xFFFF;
    case 0x2A: return (uint32_t)o->t2a & 0xFFFF;
    case 0x2E: return o->base;
    case 0x32: return o->script;
    case 0x36: return o->frame;
    case 0x40: return (uint32_t)o->v40;
    case 0x44: return (uint32_t)o->v44;
    case 0x48: return (uint32_t)o->parent & 0xFFFF;
    case 0x4A: return (uint32_t)o->child & 0xFFFF;
    case 0x4C: return (uint32_t)o->sib & 0xFFFF;
    case 0x4E: return (uint32_t)o->f4e & 0xFF;
    case 0x4F: return (uint32_t)o->f4f & 0xFF;
    }
    return 0;
}

static void fld_set(AnimObj *o, int off, uint32_t v)
{
    switch (off) {
    case 0x00: o->act = (int)(v & 0xFFFF); break;
    case 0x04: o->w4 = (int)(v & 0xFFFF); break;
    case 0x06: o->x = (int32_t)(((uint32_t)o->x & 0xFFFFu) | (v << 16)); break;
    case 0x08: o->x = (int32_t)(((uint32_t)o->x & 0xFFFF0000u) | (v & 0xFFFF)); break;
    case 0x0A: o->y = (int32_t)(((uint32_t)o->y & 0xFFFFu) | (v << 16)); break;
    case 0x0C: o->y = (int32_t)(((uint32_t)o->y & 0xFFFF0000u) | (v & 0xFFFF)); break;
    case 0x16: o->p16 = (int)(v & 0xFF); break;
    case 0x18: o->p18 = (int)(v & 0xFFFF); break;
    case 0x1C: o->f1c = (int)(v & 0xFF); break;
    case 0x20: o->cdwait = v; break;
    case 0x25: o->f25 = (int)(v & 0xFF); break;
    case 0x26: o->f26 = (int)(v & 0xFF); break;
    case 0x27: o->f27 = (int)(v & 0xFF); break;
    case 0x28: o->i28 = v & 0xFFFF; break;
    case 0x2A: o->t2a = (int)(v & 0xFFFF); break;
    case 0x2E: o->base = v; break;
    case 0x32: o->script = v; break;
    case 0x36: o->frame = v; break;
    case 0x40: o->v40 = (int32_t)v; break;
    case 0x44: o->v44 = (int32_t)v; break;
    case 0x48: o->parent = (int)(v & 0xFFFF); break;
    case 0x4A: o->child = (int)(v & 0xFFFF); break;
    case 0x4C: o->sib = (int)(v & 0xFFFF); break;
    case 0x4E: o->f4e = (int)(v & 0xFF); break;
    case 0x4F: o->f4f = (int)(v & 0xFF); break;
    }
}

static int fld_find(int off)
{
    for (unsigned i = 0; i < sizeof FLD / sizeof *FLD; i++)
        if (off >= FLD[i].off && off < FLD[i].off + FLD[i].size) return (int)i;
    return -1;
}

static uint32_t obj_rd8(unsigned a)
{
    unsigned rel = a - OBJ_FIRST, slot = rel / 0x50, off = rel % 0x50;
    AnimObj *o = &E.sc->obj[slot];
    int f = fld_find((int)off);
    if (f < 0) return o->raw[off];
    int shift = 8 * (FLD[f].off + FLD[f].size - 1 - (int)off);
    return (fld_get(o, FLD[f].off) >> shift) & 0xFF;
}

static void obj_wr8(unsigned a, uint32_t v)
{
    unsigned rel = a - OBJ_FIRST, slot = rel / 0x50, off = rel % 0x50;
    AnimObj *o = &E.sc->obj[slot];
    int f = fld_find((int)off);
    if (f < 0) { o->raw[off] = (uint8_t)v; return; }
    int shift = 8 * (FLD[f].off + FLD[f].size - 1 - (int)off);
    uint32_t cur = fld_get(o, FLD[f].off);
    cur = (cur & ~(0xFFu << shift)) | ((v & 0xFFu) << shift);
    fld_set(o, FLD[f].off, cur);
}

static uint32_t R8(uint32_t a)
{
    a &= 0xFFFFFF;
    if (a >= OBJ_FIRST && a < OBJ_END) return obj_rd8(a);
    if (a < 0x10000) return E.ram[a];
    if (a >= 0xFF8000 && a < 0xFF8100) return E.ga[a - 0xFF8000];
    if (a >= 0x15110 && a < 0x15130) return E.snd[a - 0x15110];
    if (a >= 0xD400 && a - 0xD400 < E.sys_len) return E.sys[a - 0xD400];
    if (a >= SGP_BASE && E.sc->ov && a - SGP_BASE < E.sc->ov_len) return E.sc->ov[a - SGP_BASE];
    return 0;
}

static void W8(uint32_t a, uint32_t v)
{
    a &= 0xFFFFFF;
    if (a >= OBJ_FIRST && a < OBJ_END) { obj_wr8(a, v); return; }
    if (a < 0x10000) { E.ram[a] = (uint8_t)v; return; }
    if (a >= 0xFF8000 && a < 0xFF8100) { E.ga[a - 0xFF8000] = (uint8_t)v; return; }
    if (a >= 0x15110 && a < 0x15130) { E.snd[a - 0x15110] = (uint8_t)v; return; }
}

static uint32_t R16(uint32_t a) { return (R8(a) << 8) | R8(a + 1); }
static uint32_t R32(uint32_t a) { return (R16(a) << 16) | R16(a + 2); }
static void W16(uint32_t a, uint32_t v) { W8(a, v >> 8); W8(a + 1, v); }
static void W32(uint32_t a, uint32_t v) { W16(a, v >> 16); W16(a + 2, v); }
#define DIV0() do { } while (0)
#define GTRACE(a) ((void)0)

/* ---- the routines of the rest of the sub program the module calls ---------------------------------------------------------------------------- */
static int HLE(Cpu *c, uint32_t pc)
{
    if (pc == SENTINEL) return 0;
    switch (pc) {
    case 0x150EE: scene_sound(2, (int)(c->d[0] & 0xFF)); break;                      /* PCM sound d0 */
    case 0x150FA: scene_sound((c->d[1] & 0xFF) ? 0 : 1, (int)(c->d[0] & 0xFF)); break;     /* d1 = 0 effect, 1 music */
    case 0xE41A: scene_palette(E.sc, c->a[1]); break;                                /* palette / fade payload at a1 */
    case 0xE4A0: scene_palette_clear(E.sc); break;
    case 0xE81A: scene_event(E.sc, c->a[1]); break;                                  /* event payload at a1 */
    case 0xF3F8: scene_camera(E.sc, c->d[0] & 0xFF, R16(0x8F28), R16(0x8F2C)); break;
    case 0xD4AC: break;                                                             /* wait for the next frame: the caller already is one */
    default: break;                                                                 /* text window helpers ($13xxx): not needed by the stages */
    }
    c->pc = R32(c->a[7]);
    c->a[7] += 4;
    return 1;
}

#include "gun_gen.c"

/* ---- driving it ------------------------------------------------------------------------------------------------------------------------------ */
static void bind(Scene *sc, uint8_t *ram)
{
    E.sc = sc;
    E.ram = ram;
}

static void run_at(uint32_t entry)
{
    Cpu c;
    memset(&c, 0, sizeof c);
    c.a[7] = 0x6800u - 4;               /* scratch stack in the low RAM below the variables ($7000-$9FFF) */
    {
        uint32_t sp = c.a[7];
        E.ram[sp & 0xFFFF] = (uint8_t)(SENTINEL >> 24);
        E.ram[(sp + 1) & 0xFFFF] = (uint8_t)(SENTINEL >> 16);
        E.ram[(sp + 2) & 0xFFFF] = (uint8_t)(SENTINEL >> 8);
        E.ram[(sp + 3) & 0xFFFF] = (uint8_t)SENTINEL;
    }
    c.pc = entry;
    gun_translated(&c);
}

void gun_set_subcode(const uint8_t *image, uint32_t len)
{
    E.sys = image;
    E.sys_len = len;
}

static void put16(uint8_t *ram, unsigned a, unsigned v) { ram[a] = (uint8_t)(v >> 8); ram[a + 1] = (uint8_t)v; }
static unsigned get16(const uint8_t *ram, unsigned a) { return (ram[a] << 8) | ram[a + 1]; }

void gun_begin(Scene *sc, uint8_t *ram, int mode)
{
    bind(sc, ram);
    put16(ram, 0x78E0, (unsigned)mode);
    put16(ram, 0x78E8, 0); put16(ram, 0x78EA, 0); put16(ram, 0x78E4, 0); put16(ram, 0x78E6, 0);
    ram[0x78AF] = 0xFF;
}

int gun_frame(Scene *sc, uint8_t *ram, const GunInput *in, int voice_playing)
{
    bind(sc, ram);
    ram[0x7990] = in->held;
    ram[0x7991] = in->press;
    ram[0x7985] = in->press;
    ram[0x798A] = (uint8_t)in->gun_x;
    ram[0x798B] = (uint8_t)in->gun_y;
    memset(E.snd, 0, sizeof E.snd);
    E.snd[0x0E] = (uint8_t)(3 | (voice_playing ? 8 : 0));              /* $1511E: a sound is playing (bits 0-1), a PCM clip plays (bit 3) */
    E.ga[0x0E] = (uint8_t)((E.ga[0x0E] & ~0x20) | (E.ga[0x0F] & 0x20));   /* the main CPU answers the sub CPU's request flag (bit 5) at once */
    E.ga[0x2A] = (uint8_t)((unsigned)sc->cam_bx >> 8); E.ga[0x2B] = (uint8_t)sc->cam_bx;
    E.ga[0x2C] = (uint8_t)((unsigned)sc->cam_by >> 8); E.ga[0x2D] = (uint8_t)sc->cam_by;
    run_at(0x1208E);
    return ram[0x78AF] != 0;
}

int gun_cleanup_frame(Scene *sc, uint8_t *ram)
{
    bind(sc, ram);
    Cpu c;
    memset(&c, 0, sizeof c);
    c.a[7] = 0x6800u - 4;
    ram[(c.a[7]) & 0xFFFF] = 0; ram[(c.a[7] + 1) & 0xFFFF] = 0xFF; ram[(c.a[7] + 2) & 0xFFFF] = 0xFF; ram[(c.a[7] + 3) & 0xFFFF] = 0;
    c.pc = 0x13150;
    gun_translated(&c);
    return (int)(c.d[0] & 0xFFFF) != 0;
}

unsigned gun_peek16(const uint8_t *ram, unsigned a) { return get16(ram, a); }
