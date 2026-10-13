#ifndef TEXT_H
#define TEXT_H
#include <stdint.h>

/* The game's dialogue font (tools/fontpack.py): proportional text from an 8x8 one-bit font, drawn into the 256x224 software texture. */
int font_load(const char *path);                 /* 0 on success */
int font_glyph_width(int code);                  /* advance in pixels */
int font_text_width(const uint8_t *s, int n);
/* Draw one glyph with its top left corner at (x, y); returns the advance. */
int font_draw_glyph(uint32_t *tex, int stride, int x, int y, int code, uint32_t color);
void rect_fill(uint32_t *tex, int stride, int x, int y, int w, int h, uint32_t color);
void rect_frame(uint32_t *tex, int stride, int x, int y, int w, int h, uint32_t color);

#endif
