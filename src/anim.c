/* Port of tools/animvm.py (itself checked against the original code running in the oracle: 0 differences over 1,219 object-frames of DATA_H15). */
#include "anim.h"
#include "snlz.h"
#include "fx.h"
#include <string.h>

#define SAT_BASE 0xFE00
#define HSCROLL_BASE 0xF800

/* the two payloads commands $A5 / $A6 start live in SUBCODE ($FC84 / $FCA2); embedded so they work without the sub program loaded:
 * $A5 type $25 (dissolve to colour 7 through tile 0), $A6 type $A4 { source 0, VRAM 0, offset 0, length $20 } (dissolve back) */
static const uint8_t EV_A5[2] = { 0x25, 0x00 };
static const uint8_t EV_A6[14] = { 0xA4, 0x00, 0, 0, 0, 0, 0, 0, 0, 0, 0x00, 0x20, 0xFF, 0xFF };

static unsigned u8(const Scene *s, uint32_t a)
{
    if (a >= 0xFC84 && a < 0xFC86) return EV_A5[a - 0xFC84];
    if (a >= 0xFCA2 && a < 0xFCB0) return EV_A6[a - 0xFCA2];
    if (a >= SGP_BASE) return a - SGP_BASE < s->ov_len ? s->ov[a - SGP_BASE] : 0;
    return (s->sys && a >= s->sys_base && a - s->sys_base < s->sys_len) ? s->sys[a - s->sys_base] : 0;
}

static unsigned u16(const Scene *s, uint32_t a)
{
    return (u8(s, a) << 8) | u8(s, a + 1);
}

static int s16(const Scene *s, uint32_t a)
{
    unsigned v = u16(s, a);
    return (int)(v & 0x8000 ? v - 0x10000 : v);
}

static int32_t add32(int32_t a, int32_t b) { return (int32_t)((uint32_t)a + (uint32_t)b); }

static unsigned u32(const Scene *s, uint32_t a) { return (u16(s, a) << 16) | u16(s, a + 2); }

static unsigned rnd(Scene *s, int n)
{
    s->rng = (s->rng * 1103515245u + 12345u) & 0x7FFFFFFFu;
    return n > 0 ? (((s->rng >> 8) & 0xFFFF) * (unsigned)n) >> 16 : 0;
}

/* ---- links -------------------------------------------------------------------------------------------------------------------- */
enum { OP_ADDX, OP_ADDY, OP_VEL_X, OP_VEL_Y, OP_FREEZE, OP_UNFREEZE };

static void child_op(Scene *s, AnimObj *c, int op, int32_t arg)
{
    switch (op) {
    case OP_ADDX: c->x = add32(c->x, arg); break;
    case OP_ADDY: c->y = add32(c->y, arg); break;
    case OP_VEL_X: c->v40 = add32(c->e, s->obj[c->parent].v40); break;
    case OP_VEL_Y: c->v44 = add32(c->r12, s->obj[c->parent].v44); break;
    case OP_FREEZE: c->f25 |= 1; break;
    case OP_UNFREEZE: c->f25 &= 2; break;
    }
}

static void propagate(Scene *s, const AnimObj *o, int op, int32_t arg)
{
    int k = o->child, guard = 0;
    while (k && guard++ < ANIM_OBJECTS) {
        AnimObj *c = &s->obj[k];
        child_op(s, c, op, arg);
        propagate(s, c, op, arg);
        k = c->sib;
    }
}

static void clear_obj(AnimObj *o)
{
    memset(o, 0, sizeof *o);
    o->i28 = 0xFFFF;
}

/* ---- palette / fade queue (SUBCODE $E41A add, $E4B4 consumer) ---------------------------------------------------------------- */
static unsigned pword(const Scene *s, unsigned o) { return o + 1 < 256 ? (unsigned)((s->buf[o] << 8) | s->buf[o + 1]) : 0; }

static void pput(Scene *s, unsigned o, unsigned v)
{
    if (o + 1 < 256) { s->buf[o] = (uint8_t)(v >> 8); s->buf[o + 1] = (uint8_t)v; }
}

static int pal_add(Scene *s, uint32_t payload)
{
    for (int k = 0; k < 12; k++) {
        if (s->pal[k].used) continue;
        PalSlot *sl = &s->pal[k];
        unsigned cid = u8(s, payload);
        sl->used = 1; sl->delay = 0; sl->dest = (int)u8(s, payload + 2); sl->cnt = (int)u8(s, payload + 3);
        sl->ptr = payload + 4; sl->start = payload; sl->step = 0;
        if (cid >= 0x80) {                       /* exclusive: stop the looping animations first */
            for (int j = 0; j < 12; j++) if (s->pal[j].used && s->pal[j].id == 6) s->pal[j].used = 0;
            cid &= 0x7F;
        }
        sl->id = (int)cid;
        return 1;
    }
    return 0;
}

static int pal_gate(Scene *s, PalSlot *sl)
{
    if (sl->delay) { sl->delay--; return 0; }
    sl->delay = (int)u8(s, sl->start + 1);
    return 1;
}

static void pal_done(PalSlot *sl)
{
    if (++sl->step >= 8) sl->used = 0;
}

static unsigned pal_toward(unsigned cur, unsigned tgt)
{
    static const unsigned mask[3] = { 0xF, 0xF0, 0xF00 }, step[3] = { 2, 0x20, 0x200 };
    unsigned out = 0;
    for (int i = 0; i < 3; i++) {
        unsigned c = cur & mask[i], t = tgt & mask[i];
        if (c > t) c -= step[i]; else if (c < t) c += step[i];
        out |= c;
    }
    return out;
}

static void pal_handler(Scene *s, PalSlot *sl)
{
    int cid = sl->id;
    unsigned cnt = (unsigned)sl->cnt + 1, dest = (unsigned)sl->dest;
    if (cid == 2 || cid == 4) {                  /* fill, then behave as id 9 in the same call */
        unsigned fill = cid == 2 ? 0 : 0x0EEE;
        for (unsigned i = 0; i < cnt; i++) pput(s, dest + 2 * i, fill);
        sl->id = cid = 9;
    }
    if (!pal_gate(s, sl)) return;
    if (cid == 1 || cid == 6) {
        uint32_t src = u32(s, sl->ptr);
        for (unsigned i = 0; i < cnt; i++) pput(s, dest + 2 * i, u16(s, src + 2 * i));
        sl->ptr += 4;
        if (u16(s, sl->ptr) == 0xFFFF) {
            if (cid == 1) sl->used = 0; else sl->ptr = sl->start + 4;
        }
    } else if (cid == 3) {
        for (unsigned i = 0; i < cnt; i++) {
            unsigned w = pword(s, dest + 2 * i), b = w >> 8, g = w & 0xF0, r = w & 0x0F;
            if (b) b -= 2;
            if (g) g -= 0x20;
            if (r) r -= 2;
            pput(s, dest + 2 * i, (b << 8) | g | r);
        }
        pal_done(sl);
    } else if (cid == 5) {
        for (unsigned i = 0; i < cnt; i++) {
            unsigned w = pword(s, dest + 2 * i), b = (w >> 8) & 0xF, g = w & 0xF0, r = w & 0x0F;
            if (b != 0xE) b += 2;
            if (g != 0xE0) g += 0x20;
            if (r != 0xE) r += 2;
            pput(s, dest + 2 * i, (b << 8) | g | r);
        }
        pal_done(sl);
    } else if (cid == 10) {
        for (unsigned i = 0; i < cnt; i++) pput(s, dest + 2 * i, 0);
        sl->used = 0;
    } else if (cid >= 7 && cid <= 9) {
        uint32_t src = u32(s, sl->ptr);
        for (unsigned i = 0; i < cnt; i++) {
            unsigned t;
            if (cid == 7) {
                t = u16(s, src);
            } else if (cid == 8) {
                unsigned w = u16(s, src + 2 * i), g = (((w & 0xF) + ((w & 0xF0) >> 4) + ((w & 0xF00) >> 8)) / 3) & 0xFFFE;
                t = g | (g << 4) | (g << 8);
            } else {
                t = u16(s, src + 2 * i);
            }
            pput(s, dest + 2 * i, pal_toward(pword(s, dest + 2 * i), t));
        }
        pal_done(sl);
    }
}

static void pal_run(Scene *s)
{
    for (int k = 0; k < 12; k++) if (s->pal[k].used) pal_handler(s, &s->pal[k]);
}

/* ---- spawning (F708) ---------------------------------------------------------------------------------------------------------- */
static void spawn(Scene *s, int slot, int flags, int x, int y, uint32_t base, uint32_t script)
{
    AnimObj *o = &s->obj[slot & 63];
    if (o->act & 0xFF00) return;
    clear_obj(o);
    o->act = 1;
    o->f25 = flags;
    o->x = (int32_t)((uint32_t)(x & 0xFFFF) << 16);
    o->y = (int32_t)((uint32_t)(y & 0xFFFF) << 16);
    o->base = base;
    o->script = script;
    o->i28 = 0xFFFF;
    uint32_t a = script;
    unsigned d0 = u8(s, a);
    for (;;) {                               /* the first frame is chosen by peeking at the script (A1 / A7 set the palette override) */
        if (d0 < 0x80) { o->frame = base + u16(s, base + 2 * d0); break; }
        if (d0 == 0xA1 || d0 == 0xA7) {
            o->p16 = (int)u8(s, a + 1);
            d0 = u8(s, a + 4);
            continue;
        }
        break;
    }
}

void scene_reset(Scene *s, int snd_bits)
{
    memset(s, 0, sizeof *s);
    s->rng = 1;
    s->snd_bits = snd_bits;
    s->cd_time = 0xFFFFFFFFu;
    s->reg16 = -1;
    for (int i = 0; i < ANIM_OBJECTS; i++) clear_obj(&s->obj[i]);
}

static void (*g_snd_hook)(int kind, int id);
void scene_set_sound_hook(void (*hook)(int kind, int id)) { g_snd_hook = hook; }

void scene_sound(int kind, int id) { if (g_snd_hook) g_snd_hook(kind, id); }
void scene_palette_clear(Scene *s) { memset(s->pal, 0, sizeof s->pal); }

/* $F3F8: the camera / scroll mode command (animation command $A8): $FF / $FC clear the camera block and GA $26-$2C, 1 = camera replaces once, 2 = accumulates,
 * 3-6 / $FD = main-side scroll mode B ($8F0B), 7 and up = scroll mode A ($8F0A) */
static void cam_command(Scene *s, unsigned d)
{
    fx_command((int)d);                                  /* the main program's scroll-effect engine takes the mode (3-6 / $FD parallax, 7+ raster effects, $FF / $FC clear) */
    if (d == 0xFF || d == 0xFC) {
        s->hs[0] = s->hs[1] = s->vs[0] = s->vs[1] = 0;
        s->cam_ax = s->cam_ay = s->cam_bx = s->cam_by = 0;
        s->cam_word = 0;
        memset(s->cam_jump, 0, sizeof s->cam_jump);
        memset(s->cam_acc, 0, sizeof s->cam_acc);
        memset(s->cam_vel, 0, sizeof s->cam_vel);
        return;
    }
    if (d == 0xFD || d < 7) {
        s->cam_mode_b = (int)d;
        s->cam_word = d == 1 ? 0x0101 : d == 2 ? 2 : 0;
        return;
    }
    s->cam_mode_a = (int)d;
}

/* $F560 / $F5E8: clear the object table (slot 0 and objects flagged by command $9B stay) and the palette queue; colours 16-63 and the upper half of the
 * palette buffer go black; command $88 is ignored until the first palette pass. */
void scene_change(Scene *s)
{
    fx_scene_change();
    memset(s->pal, 0, sizeof s->pal);
    for (int i = 1; i < ANIM_OBJECTS; i++)
        if (!(s->obj[i].f4e & 1) && s->obj[i].act) clear_obj(&s->obj[i]);
    s->clear_planes = !(s->flag788b & 2);
    if (!s->flag788b && !(s->f788a & 1)) {               /* $F560 (skipped when a kept object set $788B, or $A4 set bit 0) */
        int full = (s->f788a & 2) || s->f7866;
        memset(s->buf + (full ? 0 : 0x20), 0, full ? 0x80 : 0x60);
        memset(s->buf + 0xA0, 0, 0x60);
        s->f788a = (s->f788a | 1) & ~2;
    }
    if (s->f7866) {                                      /* $F5F6: the standard text colours */
        static const uint16_t STD[8] = { 0x000, 0xEEE, 0x0EE, 0x86E, 0xEE0, 0xE42, 0x4E0, 0x000 };
        for (int i = 0; i < 8; i++) { s->buf[2 * i] = STD[i] >> 8; s->buf[2 * i + 1] = STD[i] & 0xFF; }
        s->f7866 = 0;
    }
    s->flag788b = 0;
    s->f78ca = 1;
    s->uploading = 0;
    s->upl_i = 0;
    s->hs[0] = s->hs[1] = s->vs[0] = s->vs[1] = 0;      /* $F5E8 -> $F3F8 ($FC) -> $F3B0 clears the camera block and GA $26-$2C: scroll starts from zero in every scene */
    s->cam_ax = s->cam_ay = s->cam_bx = s->cam_by = 0;
    s->cam_word = 0;                                     /* $F3F8 with $FC: the camera block is cleared */
    for (int i = 0; i < 7; i++) s->ev[i].t = 0;          /* $E806: the event slots are cleared by the scene change */
    memset(s->cam_jump, 0, sizeof s->cam_jump);
    memset(s->cam_acc, 0, sizeof s->cam_acc);
    memset(s->cam_vel, 0, sizeof s->cam_vel);
}

void scene_camera(Scene *s, unsigned mode, unsigned jump_bx, unsigned jump_by)
{
    if (mode == 1 || mode == 2) {                        /* the recoil of the shooting stages: plane B jumps by the words the module left in $8F28 / $8F2C */
        s->cam_jump[2] = (jump_bx & 0xFFFF) << 16;
        s->cam_jump[3] = (jump_by & 0xFFFF) << 16;
    }
    cam_command(s, mode);
}

void scene_enter(Scene *s, const Sgp *p, int entry, int latency)
{
    if (p->base == SGP_BASE) {
        s->ov = sgp_overlay(p);
        s->ov_len = p->data_len;
    } else {                                     /* a pack of the sub program: addresses below the overlay */
        s->sys = sgp_overlay(p);
        s->sys_base = p->base;
        s->sys_len = p->data_len;
    }
    s->up_data = sgp_overlay(p);
    s->up_len = p->data_len;
    SgpEntry e;
    if (sgp_entry(p, entry, &e) != 0) return;
    if (e.reg16 >= 0) { s->reg16 = e.reg16; s->clear_all = 1; }   /* record type 8: the main CPU re-initialises the VDP memory ($FF15B0) */
    if (e.win_style >= 0) s->win_style = e.win_style;             /* records 5 / 6 / 7: $7893 */
    s->f788a &= ~1;                              /* $F6E8: the entry's upload record opens the next palette clear */
    for (int i = 0; i < e.npal; i++) {
        const uint8_t *q = e.pals + 4 * i;
        pal_add(s, q[0] | (q[1] << 8) | (q[2] << 16) | ((uint32_t)q[3] << 24));
    }
    s->ups = e.ups;
    s->nup = e.nup;
    s->upl_i = 0;
    s->upl_delay = latency;
    s->uploading = e.nup > 0;
    for (int i = 0; i < e.nobj; i++) {
        const uint8_t *q = e.objs + 14 * i;
        unsigned x = q[2] | (q[3] << 8), y = q[4] | (q[5] << 8);
        uint32_t base = q[6] | (q[7] << 8) | (q[8] << 16) | ((uint32_t)q[9] << 24);
        uint32_t script = q[10] | (q[11] << 8) | (q[12] << 16) | ((uint32_t)q[13] << 24);
        spawn(s, q[0], q[1], (int)x, (int)y, base, script);
    }
    for (int i = 0; i < e.nlinks; i++) {         /* parent, child: the child goes to the head of the parent's list */
        int par = e.links[2 * i] & 63, chd = e.links[2 * i + 1] & 63;
        s->obj[chd].sib = s->obj[par].child;
        s->obj[par].child = chd;
        s->obj[chd].parent = par;
    }
}

void scene_init(Scene *s, const Sgp *p, int entry, Vdp *v, int latency, int snd_bits)
{
    scene_reset(s, snd_bits);
    vdp_reset(v);
    SgpEntry e;
    if (sgp_entry(p, entry, &e) != 0) { s->ov = sgp_overlay(p); s->ov_len = p->data_len; return; }
    memcpy(s->buf, e.init_cram, 128);            /* the palette this entry starts from (what earlier entries left in CRAM) */
    scene_change(s);
    scene_enter(s, p, entry, latency);
    if (s->reg16 < 0 && e.reg16_inh >= 0) s->reg16 = e.reg16_inh;       /* the viewer starts entries on their own: the plane size the scene before left */
}

int scene_busy(const Scene *s) { return s->uploading; }

void scene_palette(Scene *s, uint32_t payload) { pal_add(s, payload); }

#define ITEM_POS 0x144C6u                        /* (x, y) word pairs in SUBCODE: where $1449A puts the item picture */

void scene_item(Scene *s, const Sgp *items, int entry, int pos)
{
    scene_enter(s, items, entry, 0);
    AnimObj *o = &s->obj[1];
    if (!o->act) return;
    o->x = (int32_t)((uint32_t)u16(s, ITEM_POS + 4u * (unsigned)pos) << 16);
    o->y = (int32_t)((uint32_t)u16(s, ITEM_POS + 4u * (unsigned)pos + 2) << 16);
}

static void obj_ctl_one(AnimObj *o, int sub)
{
    switch (sub) {
    case 0: o->f25 &= 2; break;
    case 1: o->f25 |= 1; break;
    case 2: o->f25 = 3; o->f4e = 0; break;
    case 4: o->f4e = 0xFF; break;
    case 5: o->f4e = 0; o->f25 = 0; o->i28 = 0xFFFF; o->t2a = 0xFFFF; break;
    }
}

void scene_obj_ctl(Scene *s, int sub, int slot)
{
    AnimObj *o = &s->obj[slot & 63];
    obj_ctl_one(o, sub);
    if (sub == 4) return;
    int k = o->child, guard = 0;                /* children follow (freeze / unfreeze / start / delete) */
    while (k && guard++ < ANIM_OBJECTS) {
        AnimObj *c = &s->obj[k];
        obj_ctl_one(c, sub);
        k = c->sib;
    }
}

int scene_obj_wait(Scene *s, int slot)
{
    AnimObj *o = &s->obj[slot & 63];
    if (!o->act) return 1;
    if (o->f4e & 2) { o->f4e &= ~2; return 1; }
    return 0;
}

/* ---- commands ----------------------------------------------------------------------------------------------------------------- */
enum { C_NEXT = 0, C_STOP = 1, C_AGAIN = 2 };

static uint32_t entry_addr(const AnimObj *o) { return o->script + 4u * (o->i28 & 0xFFFF); }

static void set_vel(Scene *s, AnimObj *o, int y)
{
    int32_t base = y ? o->r12 : o->e;
    if (o->parent) base = add32(base, y ? s->obj[o->parent].v44 : s->obj[o->parent].v40);
    if (y) o->v44 = base; else o->v40 = base;
    propagate(s, o, y ? OP_VEL_Y : OP_VEL_X, 0);
}

/* ---- the event engine ($E81A add, $E846 per frame, handlers $E8F2-$EA88); see tools/animvm.py for the description ----------------------------------- */
static int ev_start(Scene *s, uint32_t a1)
{
    for (int i = 0; i < 7; i++) {
        if (!s->ev[i].t) { s->ev[i].t = (uint8_t)u8(s, a1); s->ev[i].step = 0; s->ev[i].ptr = a1 + 2; return 1; }
    }
    return !(s->ev[6].t & 0x80);                 /* retry when the last slot's type byte is negative */
}

static void ev_decode(Scene *s, uint32_t src, uint8_t *buf)
{
    uint32_t off = (src & 0xFFFFFF) - SGP_BASE;
    if (src < SGP_BASE || off + 3 > s->ov_len) return;
    static uint8_t tmp[0x10000];
    int n = snlz_decode(s->ov + off + 2, s->ov_len - off - 2, tmp, sizeof tmp);
    if (n > 0) memcpy(buf, tmp, (size_t)n > 0x2000 ? 0x2000 : (size_t)n);
}

static void ev_queue(Vdp *v, const uint8_t *buf, int off, unsigned dst, unsigned len)
{
    if (off < 0 || off + len > 0x2000) return;
    if (dst + len > 0x10000) len = 0x10000 - dst;
    memcpy(v->vram + dst, buf + off, len);
}

static const uint8_t EV_MASKS[16] = { 0x02, 0xF0, 0x03, 0x0F, 0x01, 0xF0, 0x03, 0xF0, 0x00, 0xF0, 0x02, 0x0F, 0x00, 0x0F, 0x01, 0x0F };

static void ev_cell(unsigned step, int *cell, uint8_t *mask)
{
    unsigned d1 = step & 7, d0 = ((((step >> 3) * 5) & 7) + d1) & 7;
    *cell = (int)(4 * d1 + EV_MASKS[2 * d0]);
    *mask = EV_MASKS[2 * d0 + 1];
}

static void event_step(Scene *s, Vdp *v)
{
    for (int i = 0; i < 7; i++) {
        unsigned t = s->ev[i].t;
        if (!t) continue;
        uint8_t *buf = s->wbuf[(t & 0x30) >> 4];
        unsigned h = t & 15;
        uint32_t ptr = s->ev[i].ptr;
        uint32_t src = u32(s, ptr);
        unsigned dst = u16(s, ptr + 4), len = u16(s, ptr + 8);
        int off = s16(s, ptr + 6);
        switch (h) {
        case 1:
            if (!(t & 0x80)) ev_decode(s, src, buf);
            ev_queue(v, buf, off, dst, len);
            s->ev[i].ptr += 10;
            if (u16(s, s->ev[i].ptr) == 0xFFFF) s->ev[i].t = 0;
            break;
        case 2:
            if (off >= 0 && off + len <= 0x2000) for (unsigned k = 0; k < len; k++) buf[off + k] = (uint8_t)u8(s, (src & 0xFFFFFF) + k);
            ev_queue(v, buf, off, dst, len);
            s->ev[i].ptr += 10;
            if (u16(s, s->ev[i].ptr) == 0xFFFF) s->ev[i].t = 0;
            break;
        case 3: {
            if (!(t & 0x80)) ev_decode(s, src, buf);
            uint32_t cur = ptr;
            for (;;) {
                ev_queue(v, buf, s16(s, cur + 6), u16(s, cur + 4), u16(s, cur + 8));
                cur += 10;
                if (u16(s, cur) == 0xFFFF) { s->ev[i].t = 0; break; }
                cur -= 4;
            }
            s->ev[i].ptr = cur;
            break;
        }
        case 4: {
            if (!(t & 0x80)) { ev_decode(s, src, buf); s->ev[i].t |= 0x80; }
            int cell;
            uint8_t mask;
            ev_cell(s->ev[i].step, &cell, &mask);
            unsigned tiles = len >> 5 ? len >> 5 : 1;
            for (unsigned k = 0; k < tiles; k++) if (off + cell + 32 * k < 0x2000 && off >= 0) buf[off + cell + 32 * k] &= mask;
            ev_queue(v, buf, off, dst, len);
            if (++s->ev[i].step == 0x41) s->ev[i].t = 0;
            break;
        }
        case 5: {
            if (s->ev[i].step == 0) memset(buf, 0, 32);
            int cell;
            uint8_t mask;
            ev_cell(s->ev[i].step, &cell, &mask);
            buf[cell] |= (uint8_t)((mask ^ 0xFF) & 0x77);
            ev_queue(v, buf, 0, 0, 0x20);
            if (++s->ev[i].step == 0x41) s->ev[i].t = 0;
            break;
        }
        default: break;
        }
    }
}

static int command(Scene *s, AnimObj *o, uint32_t a, unsigned c)
{
    unsigned b1 = u8(s, a + 1), b2 = u8(s, a + 2), b3 = u8(s, a + 3), w = u16(s, a + 2);
    switch (c) {
    case 0x80: clear_obj(o); return C_STOP;
    case 0x81: o->i28 = b1; return C_AGAIN;
    case 0x82:
    case 0x83: {
        if (c == 0x83 && o->f27 == 0) o->f27 = 2 + (int)rnd(s, (int)(b2 > b1 ? b2 - b1 : 1));
        unsigned limit = c == 0x82 ? b1 : b2;
        if (limit == (unsigned)o->f27) { o->f27 = 0; return C_NEXT; }
        o->f27 = (o->f27 + 1) & 0xFF;
        o->i28 = b3;
        return C_AGAIN;
    }
    case 0x84:
    case 0x85: {
        int cur = (c == 0x84 ? o->x : o->y) >> 16;
        int32_t delta = (int32_t)((uint32_t)(s16(s, a + 2) - cur) << 16);
        if (c == 0x84) o->x = add32(o->x, delta); else o->y = add32(o->y, delta);
        o->t2a = 0xFF00 | (o->t2a & 0xFF);
        propagate(s, o, c == 0x84 ? OP_ADDX : OP_ADDY, delta);
        return C_NEXT;
    }
    case 0x86:
    case 0x87: {
        int32_t val = (int32_t)(((uint32_t)w << 16) | (b1 << 8));
        if (c == 0x86) { o->e = val; set_vel(s, o, 0); } else { o->r12 = val; set_vel(s, o, 1); }
        return C_NEXT;
    }
    case 0x8C: case 0x8D: case 0x8E: case 0x8F: {          /* camera: absolute x / y (replace once), x / y speed (accumulate); see camera_update */
        int axis = ((c == 0x8C || c == 0x8E) ? 0 : 1) + (b1 ? 2 : 0);
        if (c <= 0x8D) { s->cam_word = 0x101; s->cam_jump[axis] = (uint32_t)(w & 0xFFFF) << 16; }
        else { s->cam_word = 2; s->cam_vel[axis] = (int16_t)w; }
        return C_NEXT;
    }
    case 0x90: case 0x91: case 0x92: case 0x93:
        o->f25 |= 1;
        propagate(s, o, OP_FREEZE, 0);
        return C_NEXT;
    case 0x94: {
        AnimObj *t = &s->obj[b1 & 63];
        t->f25 &= 2;
        propagate(s, t, OP_UNFREEZE, 0);
        return C_NEXT;
    }
    case 0x95: clear_obj(&s->obj[b1 & 63]); return C_NEXT;
    case 0x96: s->obj[b1 & 63].f25 = 3; return C_NEXT;
    case 0x97:                               /* wait n frames, object hidden */
        o->f25 |= 2;
        o->t2a = b1 == 0 ? (int)w : (int)(b2 + rnd(s, (int)b3 - (int)b2));
        return C_STOP;
    case 0x99: case 0x9A: o->cdwait = (b1 << 24) | (b2 << 16) | (b3 << 8); o->f25 |= 4; return C_NEXT;
    case 0xA0: case 0xA1: o->w4 = (int)w; return C_NEXT;
    case 0xAC: o->f26 = 1; return C_NEXT;
    case 0xA7: o->p16 = (int)b1; return C_NEXT;                          /* palette override of the object's sprites */
    case 0xA8: cam_command(s, b1); return C_NEXT;
    case 0xA2:                               /* wait until the upload list is done ($7886) */
        o->f4f = 0;
        if (s->uploading) { o->f4f = 1; return C_STOP; }
        return C_NEXT;
    case 0x9D: if (g_snd_hook) g_snd_hook(1, (int)b1); return C_NEXT;    /* effect on the second channel ($3D stops) */
    case 0x9F: if (g_snd_hook) g_snd_hook(2, (int)b1); return C_NEXT;    /* PCM sound */
    case 0xAD: if (g_snd_hook) g_snd_hook(0, (int)b1); return C_NEXT;    /* music ($FF stops) */
    case 0x9E: case 0xAA: case 0xAB: return C_NEXT;                      /* no visible effect (AB forces CRAM refreshes, AA times a script) */
    case 0xA3: s->f7866 = 1; return C_NEXT;
    case 0xA4: s->f788a |= 1; return C_NEXT;
    case 0xAE: s->f788a |= 2; return C_NEXT;
    case 0xA9:                               /* wait until the sound driver reports bit 1 (a sound has started) */
        o->f4f = 0;
        if (!(s->snd_bits & 2)) { o->f4f = 1; return C_STOP; }
        return C_NEXT;
    case 0x8A: return ev_start(s, (uint32_t)((int32_t)o->script + s16(s, a + 2)) & 0xFFFFFF) ? C_NEXT : C_STOP;
    case 0xA5: return ev_start(s, 0xFC84) ? C_NEXT : C_STOP;
    case 0xA6: return ev_start(s, 0xFCA2) ? C_NEXT : C_STOP;
    case 0x88: if (!s->f78ca) pal_add(s, (uint32_t)((int32_t)o->script + s16(s, a + 2))); return C_NEXT;
    case 0x89: memset(s->pal, 0, sizeof s->pal); return C_NEXT;
    case 0xAF: o->f1c = (int)b1; return C_NEXT;
    case 0x98: o->f4e |= 2; return C_NEXT;                   /* "finished": what OBJ_WAIT waits for */
    case 0x9B: o->f4e |= 1; s->flag788b = (int)b1; return C_NEXT;
    case 0x9C: o->f4e |= 0x80; s->flag788b = o->f4e; return C_NEXT;
    default: return C_NEXT;                  /* palette queue, sound, flags, scroll speeds: not needed to show the picture */
    }
}

static void tick(Scene *s, AnimObj *o)
{
    o->t2a = (o->t2a - 1) & 0xFFFF;
    if (o->t2a != 0 && !(o->t2a & 0x8000)) {
        if (u8(s, entry_addr(o)) != 0x97) o->f25 &= ~2;
        return;
    }
    if (!o->f4f) o->i28 = (o->i28 + 1) & 0xFFFF;
    o->f25 &= ~2;
    for (int guard = 0; guard < 1000; guard++) {
        uint32_t a = entry_addr(o);
        unsigned d0 = u8(s, a);
        if (d0 < 0x80) {
            if (u8(s, a + 1) == 0) {
                o->t2a = (int)u16(s, a + 2);
            } else {
                unsigned lo = u8(s, a + 2), hi = u8(s, a + 3);
                o->t2a = (int)(lo + rnd(s, (int)hi - (int)lo));
            }
            return;
        }
        int res = command(s, o, a, d0);
        if (res == C_STOP) return;
        if (res == C_AGAIN) { o->f25 &= ~2; continue; }
        o->i28 = (o->i28 + 1) & 0xFFFF;
        o->f25 &= ~2;
    }
}

static void objects_step(Scene *s)
{
    int budget = 1;                          /* $7868 = $78B2 (GA $18 ticks since the last update, 1 per frame): shared by all objects, $AC run-ahead objects use what is left */
    for (int i = 0; i < ANIM_OBJECTS; i++) {
        AnimObj *o = &s->obj[i];
        if (o->act != 1) continue;
        if (o->f25 & 4) {                    /* waits for a CD time ($FD52): the clock must have reached it */
            if (s->cd_time < o->cdwait) continue;
            o->f25 &= ~4;
        }
        if (o->f25 & 1) continue;
        for (;;) {
            tick(s, o);
            budget--;
            if (o->act != 1 || budget <= 0 || !o->f26) break;
        }
    }
    for (int i = 0; i < ANIM_OBJECTS; i++) {
        AnimObj *o = &s->obj[i];
        if (o->act != 1) continue;
        uint32_t a = o->script + 4u * (o->i28 == 0xFFFF ? 0 : o->i28);
        unsigned d0 = u8(s, a);
        if (d0 < 0x80) o->frame = o->base + u16(s, o->base + 2 * d0);
        if (!(o->f25 & 1)) {
            o->x = add32(o->x, o->v40);
            o->y = add32(o->y, o->v44);
        }
    }
}

/* $F470, once a frame after the objects: the accumulators become GA $26-$2C, i.e. the plane scrolls (hscroll = +x, vscroll = -y) and the camera-bound sprite offsets */
static void camera_update(Scene *s)
{
    if (!s->cam_word) return;
    uint32_t d[4];
    for (int i = 0; i < 4; i++) { d[i] = s->cam_jump[i]; s->cam_jump[i] = 0; }
    if (s->cam_word >> 8 == 1) s->cam_word &= 0xFF;
    else for (int i = 0; i < 4; i++) d[i] += s->cam_acc[i];
    for (int i = 0; i < 4; i++) { d[i] += (uint32_t)((int32_t)s->cam_vel[i] * 256); s->cam_acc[i] = d[i]; }
    s->cam_ax = (int16_t)(d[0] >> 16); s->cam_ay = (int16_t)(d[1] >> 16);
    s->cam_bx = (int16_t)(d[2] >> 16); s->cam_by = (int16_t)(d[3] >> 16);
    s->hs[0] = s->cam_ax; s->hs[1] = s->cam_bx;
    s->vs[0] = -s->cam_ay; s->vs[1] = -s->cam_by;
}

static void upload_step(Scene *s, Vdp *v)
{
    if (!s->uploading) return;
    if (s->upl_delay) { s->upl_delay--; return; }
    if (s->upl_i < s->nup) {
        const uint8_t *u = s->ups + 8 * s->upl_i;
        unsigned dst = u[0] | (u[1] << 8), delay = u[2] | (u[3] << 8), off = u[4] | (u[5] << 8) | (u[6] << 16) | ((unsigned)u[7] << 24);
        static uint8_t tmp[0x10000];
        if (off + 3 <= s->up_len) {
            unsigned raw = (s->up_data[off] << 8) | s->up_data[off + 1];
            int n = raw <= sizeof tmp ? snlz_decode(s->up_data + off + 2, s->up_len - off - 2, tmp, sizeof tmp) : -1;
            if (n >= 0 && (unsigned)n == raw) {
                unsigned room = 0x10000 - dst;
                memcpy(v->vram + dst, tmp, (unsigned)n < room ? (unsigned)n : room);
            } else {
                s->bad_uploads++;
            }
        } else {
            s->bad_uploads++;
        }
        s->upl_delay = (int)delay;
        s->upl_i++;
    } else {
        s->uploading = 0;
    }
}

void scene_step(Scene *s, Vdp *v)
{
    if (s->clear_all) {                          /* $FF15B0: tiles $0000-$BFFF, both name tables, the sprite table */
        memset(v->vram, 0, 0xC000);
        vdp_solid_tile(v);                       /* tile $FF stays solid black: scenes blank the border of the picture with it (plane A $80FF) */
        memset(v->vram + 0xC000, 0, 0x1000);
        memset(v->vram + 0xE000, 0, 0x1000);
        memset(v->vram + 0xF800, 0, 0x200);
        s->clear_all = 0;
        s->clear_planes = 0;
    }
    if (s->clear_planes) {                       /* $E34E / $FF16BC / $FF16C8: plane A and B name tables go to zero before the first upload */
        memset(v->vram + 0xC000, 0, 0x1000);
        memset(v->vram + 0xE000, 0, 0x1000);
        s->clear_planes = 0;
    }
    if (!s->uploading) {
        objects_step(s);
        s->f78ca = 0;
        pal_run(s);
        event_step(s, v);
    }
    camera_update(s);                            /* $F446 falls through into $F470 every frame, uploads or not */
    upload_step(s, v);
    fx_step();
    if (fx_active()) {                           /* the main CPU's V-int for the scroll effects: set-up, uploader, engine; the H-ints of the frame */
        FxCamera cam = { s->cam_ax, s->cam_ay, s->cam_bx, s->cam_by };
        fx_frame(v, &cam);
        s->fx_on = 1;
    } else if (s->fx_on) {
        s->fx_on = 0;
        v->nseg = 0;
    }
    memcpy(s->cram_shown, s->cram_cur, 128);     /* CRAM is one frame behind the buffer: the main CPU copies it afterwards */
    memcpy(s->cram_cur, s->buf, 128);
    s->frame_no++;
}

/* ---- sprite builder (EDA0) ---------------------------------------------------------------------------------------------------- */
int scene_apply(const Scene *s, Vdp *v)
{
    memset(v->vram + SAT_BASE, 0, 512);
    int n_out = 0;
    uint16_t sat[ANIM_MAX_SPRITES][4];
    for (int i = 0; i < ANIM_OBJECTS && n_out < ANIM_MAX_SPRITES; i++) {
        const AnimObj *o = &s->obj[i];
        if (o->act != 1 || !o->frame || (o->f25 & 2)) continue;
        uint32_t fp = o->frame;
        int n = (int)u16(s, fp) + 1;
        int d3 = o->w4 & 0xFF;
        int64_t xs = (int64_t)o->x + 0x800000, ys = (int64_t)o->y + 0x800000;
        if (d3 & 4) { xs += (int64_t)s->cam_ax * 65536; ys += (int64_t)s->cam_ay * 65536; }
        if (d3 & 8) { xs += (int64_t)s->cam_bx * 65536; ys += (int64_t)s->cam_by * 65536; }
        unsigned q = (unsigned)o->p18 & 0xFC;
        unsigned pal = ((q >> 3) | (q << 13)) & 0xFFFF;
        unsigned flip = (unsigned)(d3 & 3) << 11;
        for (int k = 0; k < n; k++) {
            uint32_t p = fp + 2 + 8u * (unsigned)k;
            int yo = s16(s, p), xo = s16(s, p + 6);
            unsigned sz = u16(s, p + 2), at = u16(s, p + 4);
            if (d3 & 2) yo = -yo - (int)(((sz >> 5) & 0x18) + 8);
            if (d3 & 1) xo = -xo - (int)(((sz >> 7) & 0x18) + 8);
            at = ((at | pal) ^ flip) & 0xFFFF;
            if (o->p16 & 0x80) at = (at & 0x9FFF) | (((unsigned)o->p16 & 3) << 13);
            sat[n_out][0] = (uint16_t)(yo + (int)(ys >> 16));
            sat[n_out][1] = (uint16_t)sz;
            sat[n_out][2] = (uint16_t)at;
            sat[n_out][3] = (uint16_t)(xo + (int)(xs >> 16));
            if (++n_out >= ANIM_MAX_SPRITES) break;
        }
    }
    for (int i = 0; i < n_out; i++) {
        unsigned link = i + 1 < n_out ? (unsigned)i + 1 : 0;
        uint8_t *d = v->vram + SAT_BASE + 8 * i;
        unsigned y = sat[i][0] & 0x3FF, w1 = (sat[i][1] & 0xFF00) | link, x = sat[i][3] & 0x1FF;
        d[0] = (uint8_t)(y >> 8); d[1] = (uint8_t)y;
        d[2] = (uint8_t)(w1 >> 8); d[3] = (uint8_t)w1;
        d[4] = (uint8_t)(sat[i][2] >> 8); d[5] = (uint8_t)sat[i][2];
        d[6] = (uint8_t)(x >> 8); d[7] = (uint8_t)x;
    }
    v->reg[16] = s->reg16 >= 0 ? (uint8_t)s->reg16 : 0x10;                 /* plane size: type 8 scene records (Y15) pick 64 x 32 */
    memcpy(v->cram, s->cram_shown, 128);
    for (int k = 0; k < 2 && !s->fx_on; k++) {
        unsigned h = (unsigned)s->hs[k] & 0x3FF, vsv = (unsigned)s->vs[k] & 0x3FF;
        v->vram[HSCROLL_BASE + 2 * k] = (uint8_t)(h >> 8);
        v->vram[HSCROLL_BASE + 2 * k + 1] = (uint8_t)h;
        v->vsram[2 * k] = (uint8_t)(vsv >> 8);
        v->vsram[2 * k + 1] = (uint8_t)vsv;
    }
    return n_out;
}

void scene_event(Scene *s, uint32_t payload) { (void)ev_start(s, payload); }
