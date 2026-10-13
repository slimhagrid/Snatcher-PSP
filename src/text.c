#include <stdio.h>
#include <string.h>
#include "text.h"

static struct { uint8_t bits[0x60][8]; uint8_t adv[0x60]; int first, count, ok; } font;

int font_load(const char *path)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    uint8_t hdr[8];
    if (fread(hdr, 1, 8, f) != 8 || memcmp(hdr, "SFN1", 4) != 0) { fclose(f); return -1; }
    font.first = (hdr[4] << 8) | hdr[5];
    font.count = (hdr[6] << 8) | hdr[7];
    if (font.count > 0x60) font.count = 0x60;
    int ok = fread(font.bits, 8, (size_t)font.count, f) == (size_t)font.count && fread(font.adv, 1, (size_t)font.count, f) == (size_t)font.count;
    fclose(f);
    font.ok = ok;
    return ok ? 0 : -1;
}

int font_glyph_width(int code)
{
    int k = code - font.first;
    if (!font.ok || k < 0 || k >= font.count) return 6;
    return font.adv[k];
}

int font_text_width(const uint8_t *s, int n)
{
    int w = 0;
    for (int i = 0; i < n; i++) w += font_glyph_width(s[i]);
    return w;
}

int font_draw_glyph(uint32_t *tex, int stride, int x, int y, int code, uint32_t color)
{
    int k = code - font.first;
    if (!font.ok || k < 0 || k >= font.count) return 6;
    for (int row = 0; row < 8; row++) {
        unsigned b = font.bits[k][row];
        int yy = y + row;
        if (yy < 0 || yy >= 224) continue;
        for (int col = 0; col < 8; col++) {
            int xx = x + col;
            if ((b & (0x80u >> col)) && xx >= 0 && xx < 256) tex[yy * stride + xx] = color;
        }
    }
    return font.adv[k];
}

void rect_fill(uint32_t *tex, int stride, int x, int y, int w, int h, uint32_t color)
{
    for (int j = 0; j < h; j++) {
        int yy = y + j;
        if (yy < 0 || yy >= 224) continue;
        for (int i = 0; i < w; i++) {
            int xx = x + i;
            if (xx >= 0 && xx < 256) tex[yy * stride + xx] = color;
        }
    }
}

void rect_frame(uint32_t *tex, int stride, int x, int y, int w, int h, uint32_t color)
{
    rect_fill(tex, stride, x, y, w, 1, color);
    rect_fill(tex, stride, x, y + h - 1, w, 1, color);
    rect_fill(tex, stride, x, y, 1, h, color);
    rect_fill(tex, stride, x + w - 1, y, 1, h, color);
}
