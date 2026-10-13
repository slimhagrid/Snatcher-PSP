#include "sgp.h"
#include "snlz.h"
#include <pspiofilemgr.h>
#include <stdlib.h>
#include <string.h>

static unsigned rd32(const uint8_t *p) { return p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned)p[3] << 24); }
static unsigned rd16(const uint8_t *p) { return p[0] | (p[1] << 8); }

int sgp_load(Sgp *p, const char *path)
{
    memset(p, 0, sizeof *p);
    SceUID fd = sceIoOpen(path, PSP_O_RDONLY, 0);
    if (fd < 0) return -1;
    SceOff len = sceIoLseek(fd, 0, PSP_SEEK_END);
    sceIoLseek(fd, 0, PSP_SEEK_SET);
    if (len < 20) { sceIoClose(fd); return -2; }
    p->data = (uint8_t *)malloc((size_t)len);
    if (!p->data) { sceIoClose(fd); return -3; }
    size_t got = 0;
    while (got < (size_t)len) {
        size_t want = (size_t)len - got;
        int n = sceIoRead(fd, p->data + got, want > 65536 ? 65536u : (unsigned)want);
        if (n <= 0) break;
        got += (size_t)n;
    }
    sceIoClose(fd);
    p->size = got;
    if (got != (size_t)len || memcmp(p->data, "SGP3", 4) != 0) { sgp_free(p); return -4; }
    p->nentries = rd32(p->data + 4);
    p->entry_offs = rd32(p->data + 8);
    p->data_off = rd32(p->data + 12);
    p->data_len = rd32(p->data + 16);
    p->base = p->entry_offs >= 24 ? rd32(p->data + 20) : SGP_BASE;
    if (p->entry_offs + 4ull * p->nentries > got || (unsigned long long)p->data_off + p->data_len > got) { sgp_free(p); return -5; }
    return 0;
}

void sgp_free(Sgp *p)
{
    free(p->data);
    memset(p, 0, sizeof *p);
}

const uint8_t *sgp_overlay(const Sgp *p) { return p->data + p->data_off; }

int sgp_entry(const Sgp *p, int index, SgpEntry *e)
{
    if (index < 0 || (unsigned)index >= p->nentries) return -1;
    unsigned off = rd32(p->data + p->entry_offs + 4 * (unsigned)index);
    if (off + 4ull + 256 > p->data_off) return -1;
    const uint8_t *q = p->data + off;
    e->nup = (int)rd16(q);
    e->has_pal = q[2];
    e->has_map = q[3];
    e->cram = q + 4;
    e->init_cram = q + 4 + 128;
    e->ups = q + 4 + 256;
    const uint8_t *r = e->ups + 8 * e->nup;
    if ((size_t)(r + 8 - p->data) > p->data_off) return -1;
    e->nobj = (int)rd16(r);
    e->nlinks = (int)rd16(r + 2);
    e->npal = (int)rd16(r + 4);
    e->reg16 = (rd16(r + 6) & 0x100) ? (int)(rd16(r + 6) & 0xFF) : -1;
    e->reg16_inh = (rd16(r + 6) & 0x200) ? (int)(rd16(r + 6) & 0xFF) : -1;
    e->win_style = (rd16(r + 6) & 0x400) ? (int)((rd16(r + 6) >> 12) & 3) : -1;
    e->objs = r + 8;
    e->links = e->objs + 14 * e->nobj;
    size_t used = (size_t)(e->links + 2 * e->nlinks - q);
    used = (used + 3) & ~(size_t)3;                        /* the entry is padded to 4 bytes before the palette payload list */
    e->pals = q + used;
    return (size_t)(e->pals + 4 * e->npal - p->data) <= p->data_off ? 0 : -1;
}

int sgp_build(const Sgp *p, int index, Vdp *v)
{
    SgpEntry e;
    vdp_reset(v);
    if (sgp_entry(p, index, &e) != 0) return -1;
    memcpy(v->cram, e.cram, 128);                         /* a still picture shows the entry's final palette */
    static uint8_t tmp[0x10000];
    const uint8_t *ov = sgp_overlay(p);
    int bad = 0;
    for (int i = 0; i < e.nup; i++) {
        unsigned dst = rd16(e.ups + 8 * i), off = rd32(e.ups + 8 * i + 4);
        if (off + 3 > p->data_len) { bad++; continue; }
        unsigned raw = (ov[off] << 8) | ov[off + 1];          /* the size word is big endian (68000 data) */
        if (raw > sizeof tmp) { bad++; continue; }
        int n = snlz_decode(ov + off + 2, p->data_len - off - 2, tmp, sizeof tmp);
        if (n < 0 || (unsigned)n != raw) { bad++; continue; }
        unsigned room = 0x10000 - dst;
        memcpy(v->vram + dst, tmp, (unsigned)n < room ? (unsigned)n : room);
    }
    return bad;
}
