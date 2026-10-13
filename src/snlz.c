#include "snlz.h"

int snlz_decode(const uint8_t *src, size_t srclen, uint8_t *dst, size_t cap)
{
    size_t pos = 0, out = 0;
    unsigned flags = 0;
    int nbits = 0;
    while (pos < srclen) {
        if (nbits == 0) {
            flags = src[pos++];
            nbits = 8;
            if (pos >= srclen) return -1;
        }
        unsigned bit = flags & 1;
        flags >>= 1;
        nbits--;
        if (!bit) {
            if (out >= cap) return -1;
            dst[out++] = src[pos++];
            continue;
        }
        unsigned b0 = src[pos++];
        size_t length, dist;
        if (b0 < 0x80) {
            if (b0 == 0x1F) return (int)out;
            if (pos >= srclen) return -1;
            dist = (((b0 >> 5) & 3) << 8) | src[pos++];
            length = (b0 & 0x1F) + 3;
        } else if (b0 < 0xC0) {
            dist = b0 & 0x0F;
            length = (b0 >> 4) - 7 + 1;
        } else {
            length = b0 - 0xB8;
            if (pos + length > srclen || out + length > cap) return -1;
            for (size_t i = 0; i < length; i++) dst[out++] = src[pos++];
            continue;
        }
        if (dist == 0 || dist > out || out + length > cap) return -1;
        for (size_t i = 0; i < length; i++, out++) dst[out] = dst[out - dist];
    }
    return -1;
}
