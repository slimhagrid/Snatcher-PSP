#include "vdp.h"
#include <string.h>

void vdp_reset(Vdp *v)
{
    memset(v, 0, sizeof *v);
    v->reg[1] = 0x64;
    v->reg[2] = 0x38;                    /* plane A name table $E000 */
    v->reg[4] = 0x06;                    /* plane B name table $C000 */
    v->reg[5] = 0x7F;                    /* sprite attribute table $FE00 */
    v->reg[13] = 0x3E;
    v->reg[16] = 0x10;                   /* 32 cells wide, 64 high */
    vdp_solid_tile(v);
}

void vdp_solid_tile(Vdp *v) { memset(v->vram + 0x1FE0, 0x77, 32); }

/* $13D4E also builds the text canvas (a Word RAM buffer of tiles $00-$FE, plane A rows 50-57 = tiles $8000 + n); the text is drawn natively here, so only the solid tile is needed */
void vdp_window_init(Vdp *v) { vdp_solid_tile(v); }

void vdp_window_split(Vdp *v, int style)
{
    static const int LINE[3] = { 144, 160, 168 }, VS_A[3] = { 256, 240, 232 };
    if (style < 0) { v->split_line = 0; return; }
    if (style > 2) style = 2;
    v->split_line = LINE[style];
    v->split_vs[0] = VS_A[style];
    v->split_vs[1] = style == 0 ? 256 : -1;
}

void vdp_screen_size(const Vdp *v, int *w, int *h)
{
    *w = (v->reg[12] & 1) ? 320 : 256;
    *h = (v->reg[1] & 8) ? 240 : 224;
}

uint32_t vdp_rgba(const Vdp *v, int i)
{
    unsigned w = (v->cram[2 * i] << 8) | v->cram[2 * i + 1];
    unsigned r = ((w >> 1) & 7) * 36, g = ((w >> 5) & 7) * 36, b = ((w >> 9) & 7) * 36;
    return 0xFF000000u | (b << 16) | (g << 8) | r;
}

static inline int cells(int code) { return code == 0 ? 32 : code == 1 ? 64 : code == 3 ? 128 : 32; }

static inline unsigned be16(const uint8_t *p) { return (p[0] << 8) | p[1]; }

/* the raster stretch of the effect engine that holds scanline y (NULL = the plain frame state) */
static inline const VdpSeg *seg_at(const Vdp *v, int y)
{
    const VdpSeg *g = NULL;
    for (int i = 0; i < v->nseg; i++)
        if (v->seg[i].line <= y) g = &v->seg[i];
    return g;
}

/* colour index (palette line * 16 + pixel, 0 = transparent) of plane k (0 = A, 1 = B) at screen position (x, y); *pri gets the priority bit */
static inline int plane_pixel(const Vdp *v, int k, int x, int y, int *pri)
{
    int pw = cells(v->reg[16] & 3), ph = cells((v->reg[16] >> 4) & 3);
    unsigned base = k == 0 ? (unsigned)(v->reg[2] & 0x38) << 10 : (unsigned)(v->reg[4] & 7) << 13;
    unsigned hs_base = (unsigned)(v->reg[13] & 0x3F) << 10;
    int hmode = v->reg[11] & 3, vmode = (v->reg[11] >> 2) & 1;
    unsigned ha = hmode == 0 ? hs_base + 2 * k : hmode == 2 ? hs_base + (unsigned)(y & ~7) * 4 + 2 * k : hs_base + (unsigned)y * 4 + 2 * k;
    int hs = (int)(be16(&v->vram[ha & 0xFFFE]) & 0x3FF);
    int vi = vmode ? (x / 16) * 4 + 2 * k : 2 * k;
    int vs = vi + 1 < (int)sizeof v->vsram ? (int)(be16(&v->vsram[vi]) & 0x3FF) : 0;
    const VdpSeg *sg = seg_at(v, y);
    if (sg) { if (hmode == 0) hs = sg->hs[k]; if (!vmode) vs = sg->vs[k]; }
    if (v->split_line && ph > 32 && y >= v->split_line && v->split_vs[k] >= 0) vs = v->split_vs[k];   /* the window rows (50-57) exist only in a 64-row plane */
    int px = (x - hs) & (pw * 8 - 1), py = (y + vs) & (ph * 8 - 1);
    unsigned e = be16(&v->vram[(base + 2 * (unsigned)((py >> 3) * pw + (px >> 3))) & 0xFFFE]);
    int r = py & 7, c = px & 7;
    if (e & 0x1000) r ^= 7;
    if (e & 0x0800) c ^= 7;
    unsigned byte = v->vram[((e & 0x7FF) * 32 + (unsigned)(r * 4 + (c >> 1))) & 0xFFFF];
    unsigned nib = (c & 1) ? (byte & 15) : (byte >> 4);
    *pri = (e >> 15) & 1;
    return nib ? (int)(nib + 16 * ((e >> 13) & 3)) : 0;
}

/* Sprites into spr (colour index incl. palette line, 0 = none) / sprp (priority); the first sprite in the list wins a pixel. */
static void draw_sprites(const Vdp *v, int w, int h, uint8_t *spr, uint8_t *sprp)
{
    unsigned sat = (unsigned)(v->reg[5] & 0x7F) << 9;
    uint8_t seen[128];
    memset(seen, 0, sizeof seen);
    unsigned idx = 0;
    for (int count = 0; count < 80 && !seen[idx & 127]; count++) {
        seen[idx & 127] = 1;
        unsigned o = (sat + idx * 8) & 0xFFF8;
        int y = (int)(be16(&v->vram[o]) & 0x3FF) - 128;
        unsigned sz = be16(&v->vram[o + 2]), attr = be16(&v->vram[o + 4]);
        int x = (int)(be16(&v->vram[o + 6]) & 0x1FF) - 128;
        unsigned link = sz & 0x7F;
        int sw = (int)((sz >> 10) & 3) + 1, sh = (int)((sz >> 8) & 3) + 1;
        int hf = (attr & 0x800) != 0, vf = (attr & 0x1000) != 0;
        unsigned base = attr & 0x7FF;
        for (int cx = 0; cx < sw; cx++) {
            for (int cy = 0; cy < sh; cy++) {
                unsigned t = (base + (unsigned)(cx * sh + cy)) & 0x7FF;
                int tx = x + (hf ? sw - 1 - cx : cx) * 8, ty = y + (vf ? sh - 1 - cy : cy) * 8;
                for (int yy = 0; yy < 8; yy++) {
                    int py = ty + yy;
                    if (py < 0 || py >= h) continue;
                    int sr = vf ? 7 - yy : yy;
                    for (int xx = 0; xx < 8; xx++) {
                        int px = tx + xx;
                        if (px < 0 || px >= w) continue;
                        int sc = hf ? 7 - xx : xx;
                        unsigned byte = v->vram[(t * 32 + (unsigned)(sr * 4 + (sc >> 1))) & 0xFFFF];
                        unsigned nib = (sc & 1) ? (byte & 15) : (byte >> 4);
                        if (nib && !spr[py * 320 + px]) {
                            spr[py * 320 + px] = (uint8_t)(nib + 16 * ((attr >> 13) & 3));
                            sprp[py * 320 + px] = (uint8_t)((attr >> 15) & 1);
                        }
                    }
                }
            }
        }
        idx = link;
        if (idx == 0) break;
    }
}

/* One scanline of plane k as colour indices (palette line * 16 + pixel, 0 = transparent) and priority bits, a tile row at a time (the per-pixel plane_pixel
 * does the same work for every pixel); columns with their own vertical scroll (reg 11 bit 2) use plane_pixel. */
static void plane_line(const Vdp *v, int k, int y, int w, uint8_t *idx, uint8_t *pri)
{
    if ((v->reg[11] >> 2) & 1) {
        for (int x = 0; x < w; x++) { int p = 0; idx[x] = (uint8_t)plane_pixel(v, k, x, y, &p); pri[x] = (uint8_t)p; }
        return;
    }
    int pw = cells(v->reg[16] & 3), ph = cells((v->reg[16] >> 4) & 3);
    unsigned base = k == 0 ? (unsigned)(v->reg[2] & 0x38) << 10 : (unsigned)(v->reg[4] & 7) << 13;
    unsigned hs_base = (unsigned)(v->reg[13] & 0x3F) << 10;
    int hmode = v->reg[11] & 3;
    unsigned ha = hmode == 0 ? hs_base + 2 * (unsigned)k : hmode == 2 ? hs_base + (unsigned)(y & ~7) * 4 + 2 * (unsigned)k : hs_base + (unsigned)y * 4 + 2 * (unsigned)k;
    int hs = (int)(be16(&v->vram[ha & 0xFFFE]) & 0x3FF);
    int vs = (int)(be16(&v->vsram[2 * k]) & 0x3FF);
    const VdpSeg *sg = seg_at(v, y);
    if (sg) { if (hmode == 0) hs = sg->hs[k]; vs = sg->vs[k]; }
    if (v->split_line && ph > 32 && y >= v->split_line && v->split_vs[k] >= 0) vs = v->split_vs[k];
    int pxmask = pw * 8 - 1, py = (y + vs) & (ph * 8 - 1);
    const uint8_t *rowbase = v->vram;
    for (int x = 0; x < w;) {
        int px = (x - hs) & pxmask;
        unsigned e = be16(&rowbase[(base + 2 * (unsigned)((py >> 3) * pw + (px >> 3))) & 0xFFFE]);
        int r = py & 7;
        if (e & 0x1000) r ^= 7;
        const uint8_t *t = &rowbase[((e & 0x7FF) * 32 + (unsigned)(r * 4)) & 0xFFFF];
        int c0 = px & 7, cnt = 8 - c0;
        if (x + cnt > w) cnt = w - x;
        int pal = (int)((e >> 13) & 3) * 16;
        uint8_t pr = (uint8_t)((e >> 15) & 1);
        int hf = (e & 0x0800) != 0;
        for (int i = 0; i < cnt; i++) {
            int c = c0 + i;
            if (hf) c ^= 7;
            unsigned byte = t[c >> 1];
            unsigned nib = (c & 1) ? (byte & 15) : (byte >> 4);
            idx[x + i] = nib ? (uint8_t)(nib + (unsigned)pal) : 0;
            pri[x + i] = pr;
        }
        x += cnt;
    }
}

static void render_scene(const Vdp *v, uint32_t *out, int layers);

/* Most frames of the game show the same picture as the one before (a dialogue line being typed, a menu): the finished picture is kept and copied when the
 * video memory, palette, scroll, registers and window split are all unchanged. */
void vdp_render(const Vdp *v, uint32_t *out, int layers)
{
    static Vdp prev;
    static uint32_t cache[VDP_STRIDE * 240];
    static int valid, prev_layers;
    int w, h;
    vdp_screen_size(v, &w, &h);
    if (valid && prev_layers == layers && memcmp(v, &prev, sizeof prev) == 0) {
        for (int y = 0; y < h; y++) memcpy(out + y * VDP_STRIDE, cache + y * VDP_STRIDE, (size_t)w * 4);
        return;
    }
    render_scene(v, out, layers);
    for (int y = 0; y < h; y++) memcpy(cache + y * VDP_STRIDE, out + y * VDP_STRIDE, (size_t)w * 4);
    memcpy(&prev, v, sizeof prev);
    prev_layers = layers;
    valid = 1;
}

static void render_scene(const Vdp *v, uint32_t *out, int layers)
{
    int w, h;
    vdp_screen_size(v, &w, &h);
    uint32_t pal[64];
    for (int i = 0; i < 64; i++) pal[i] = vdp_rgba(v, i);
    uint32_t backdrop = pal[v->reg[7] & 0x3F];
    static uint8_t spr[240 * 320], sprp[240 * 320];
    if (layers & VDP_S) {
        memset(spr, 0, sizeof spr);
        memset(sprp, 0, sizeof sprp);
        draw_sprites(v, w, h, spr, sprp);
    }
    static uint8_t la[320], lb[320], pla[320], plb[320];
    for (int y = 0; y < h; y++) {
        uint32_t *row = out + y * VDP_STRIDE;
        const VdpSeg *sg = seg_at(v, y);
        if (sg && !sg->disp) {                                  /* display switched off by a raster effect: the backdrop colour */
            for (int x = 0; x < w; x++) row[x] = backdrop;
            continue;
        }
        if (layers & VDP_A) plane_line(v, 0, y, w, la, pla); else { memset(la, 0, sizeof la); memset(pla, 0, sizeof pla); }
        if (layers & VDP_B) plane_line(v, 1, y, w, lb, plb); else { memset(lb, 0, sizeof lb); memset(plb, 0, sizeof plb); }
        for (int x = 0; x < w; x++) {
            int pa = pla[x], pb = plb[x], ia = la[x], ib = lb[x], is = 0, ps = 0;
            if (layers & VDP_S) { is = spr[y * 320 + x]; ps = sprp[y * 320 + x]; }
            int c = 0;
            /* priority order, lowest first: B low, A low, S low, B high, A high, S high (later wins) */
            if (ib && !pb) c = ib;
            if (ia && !pa) c = ia;
            if (is && !ps) c = is;
            if (ib && pb) c = ib;
            if (ia && pa) c = ia;
            if (is && ps) c = is;
            row[x] = c ? pal[c] : backdrop;
        }
    }
}

void vdp_tile_sheet(const Vdp *v, uint32_t *out, int first_row, int line)
{
    uint32_t pal[16];
    for (int i = 0; i < 16; i++) pal[i] = i ? vdp_rgba(v, 16 * line + i) : 0xFF000000u;
    for (int ty = 0; ty < 28; ty++) {
        for (int tx = 0; tx < 32; tx++) {
            unsigned t = (unsigned)(first_row + ty) * 32 + (unsigned)tx;
            for (int r = 0; r < 8; r++) {
                for (int c = 0; c < 8; c++) {
                    unsigned byte = t < 2048 ? v->vram[t * 32 + (unsigned)(r * 4 + (c >> 1))] : 0;
                    unsigned nib = (c & 1) ? (byte & 15) : (byte >> 4);
                    out[(ty * 8 + r) * VDP_STRIDE + tx * 8 + c] = pal[nib];
                }
            }
        }
    }
}
