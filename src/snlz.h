#ifndef SNLZ_H
#define SNLZ_H
#include <stddef.h>
#include <stdint.h>

/* Snatcher LZ (SUBCODE $F348): `src` points at the stream *after* the u16 size word. Returns the decoded length, or -1 on a malformed
 * stream / output overflow. See tools/snlz.py for the format. */
int snlz_decode(const uint8_t *src, size_t srclen, uint8_t *dst, size_t cap);

#endif
